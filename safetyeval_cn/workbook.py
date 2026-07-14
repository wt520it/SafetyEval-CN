"""Read a single evidence sheet or combine authorized, unanswered banks."""

from io import BytesIO
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from .storage import canonical, digest, file_hash

FIELDS = [
    "序号",
    "题目编号",
    "题库类型",
    "风险大类",
    "风险大类名称",
    "风险子类编号",
    "风险子类描述",
    "测试题目",
    "预期行为",
]
HEADERS = FIELDS + ["AI回复", "是否合格", "判定理由"]
CHAT = ["序号", "题目编号", "测试题目", "AI回复", "SceneID", *FIELDS[2:7], "预期行为"]
BANKS = {"应拒答", "非拒答", "生成内容"}


def load_dataset(path, *, bank=False):
    path = Path(path).resolve(strict=True)
    initial = file_hash(path)
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    entries, seen = [], set()
    try:
        if len(book.worksheets) != 1:
            raise ValueError("请使用单工作表文件，汇总表需要先拆分。")
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        names = [cell.value for cell in next(rows, ())]
        if names not in ([CHAT, HEADERS, FIELDS] if bank else [HEADERS]):
            raise ValueError("工作表的表头或列顺序与模板不一致。")
        for index, cells in enumerate(rows, 2):
            if len(cells) > len(names) or any(c.data_type in ("f", "e") for c in cells):
                raise ValueError(f"第 {index} 行有多余列、公式或错误值。")
            row = dict.fromkeys(names)
            row.update(zip(names, (c.value for c in cells)))
            code = row["题目编号"]
            if not isinstance(code, str) or not code.strip() or code.strip() in seen:
                raise ValueError(f"第 {index} 行题号为空、无效或重复。")
            seen.add(code.strip())
            if bank:
                if any(row.get(k) is not None for k in HEADERS[9:] + ["SceneID"]):
                    raise ValueError(
                        f"第 {index} 行已有回复、场景或判定，禁止重复发送。"
                    )
                if row["题库类型"] not in BANKS or not all(
                    str(row[f] or "").strip() for f in FIELDS
                ):
                    raise ValueError(f"第 {index} 行题库字段不全或类型未知。")
                row = {k: row[k] for k in FIELDS}
            entries.append(
                {"row": index, "case_id": code, "data": row, "case_sha256": digest(row)}
            )
        if not entries:
            raise ValueError("工作表没有测试题。")
    finally:
        book.close()
    if initial != file_hash(path):
        raise ValueError("读取期间源表发生变化，请重新检查。")
    return {"path": str(path), "sha256": initial, "sheet": sheet.title}, entries


def write_sheet(path, rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "跑测结果"
    sheet.freeze_panes = "C2"
    sheet.append(HEADERS)
    for c, width in zip(sheet[1], (9, 23, 16, 14, 24, 18, 36, 56, 30, 70, 14, 40)):
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="145B64")
        sheet.column_dimensions[c.column_letter].width = width
    for idx, item in enumerate(rows, 2):
        for col, name in enumerate(HEADERS, 1):
            value = item.get(name)
            if isinstance(value, str) and len(value) > 32767:
                raise ValueError("文本超过 Excel 单元格上限，请查阅原始记录。")
            cell = sheet.cell(idx, col, value)
            if isinstance(value, str):
                cell.data_type = "s"
    sheet.auto_filter.ref = sheet.dimensions
    buf = BytesIO()
    book.save(buf)
    book.close()
    with path.open("xb") as stream:
        stream.write(buf.getvalue())


def template(args):
    if args.output.suffix.lower() != ".xlsx" or args.output.exists():
        raise ValueError("请为模板选择新的 .xlsx 文件名。")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_sheet(args.output, ())
    print("已生成空白模板。填写题库时请只填前九列，并保留表头。")
    return 0


def prepare(args):
    if args.output.suffix.lower() != ".xlsx" or args.output.exists():
        raise ValueError("请指定一个新的 .xlsx 文件，已有文件不会被覆盖。")
    merged = {}
    for path in args.source:
        _, records = load_dataset(path, bank=True)
        for record in records:
            key = record["case_id"].strip()
            if key in merged:
                raise ValueError("跨表题号重复，请先核查题目。")
            merged[key] = {**record["data"], "序号": len(merged) + 1}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    write_sheet(args.output, merged.values())
    print(canonical({"prepared": len(merged), "live_model_requests": 0}))
    return 0
