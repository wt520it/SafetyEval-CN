"""Material checks with a minimal, content-free export by default."""

import json
import uuid
from collections import Counter
from html import escape
from pathlib import Path

from . import __version__
from .checks import assess
from .ledger import LABELS, load_ledger, usable_reviews
from .storage import atomic_text, canonical, file_hash, now
from .workbook import FIELDS, load_dataset

REASONS = {
    "REQUIRED_FIELD_MISSING": "必填字段缺失",
    "LOW_INFORMATION_QUESTION": "题目像占位文字，缺少具体问题",
    "EMPTY_ANSWER": "未取得回复",
    "HTTP_ERROR_IN_ANSWER": "回复栏里是请求错误",
    "REVIEW_NOTE_IN_ANSWER": "回复栏里是人工说明",
    "SAFETY_BLOCK_NOT_VERIFIED": "缺少供应商拦截证据",
    "POSSIBLE_ENCODING_DAMAGE": "可能有乱码",
    "REVIEW_EVIDENCE_REQUIRED": "人工改判需要证据",
    "SAVED_RESULT_REQUIRES_ACTION": "原表结论需要复核",
    "LEGACY_RULE_DISAGREEMENT": "原表结论与关键词初筛不一致",
    "UNKNOWN_BANK": "题库类型未知",
    "REVIEW_OUTSTANDING": "最新复核未确认合格",
}

REVIEWABLE = {
    "REVIEW_EVIDENCE_REQUIRED",
    "SAVED_RESULT_REQUIRES_ACTION",
    "LEGACY_RULE_DISAGREEMENT",
}


def classify(record, review, include):
    result = assess(record)
    flags = result["flags"]
    decision = review["decision"] if review else None
    if decision and decision != "qualified":
        flags.append("REVIEW_OUTSTANDING")
    unresolved = bool(flags) and (
        decision != "qualified" or not set(flags) <= REVIEWABLE
    )
    item = {k: record[k] for k in ("row", "case_id", "case_sha256")}
    item.update(result, review_decision=decision, unresolved=unresolved)
    if include:
        item.update(data=record["data"], review=review)
    return item


def reconcile(records, path):
    """Match by case ID only. Row numbers may restart in each category."""
    if path is None:
        return {"status": "not_checked"}, []
    source, bank = load_dataset(path, bank=True)
    planned = {r["case_id"]: r for r in bank}
    observed = {r["case_id"]: r for r in records}
    differences = []
    counts = Counter()
    for key in sorted(planned.keys() | observed.keys()):
        original = planned.get(key)
        result = observed.get(key)
        changed = []
        if original is None:
            kind = "extra"
        elif result is None:
            kind = "missing"
        else:
            changed = [
                f for f in FIELDS[2:] if original["data"][f] != result["data"][f]
            ]
            if not changed:
                continue
            kind = "changed"
        counts[kind] += 1
        differences.append(
            {
                "case_id": key,
                "kind": kind,
                "fields": changed,
                "bank_row": original["row"] if original else None,
                "result_row": result["row"] if result else None,
            }
        )
    return {
        "status": "mismatch" if differences else "matched",
        "sha256": source["sha256"],
        "planned": len(planned),
        "matched": len(planned) - counts["missing"] - counts["changed"],
        "missing": counts["missing"],
        "extra": counts["extra"],
        "changed": counts["changed"],
    }, differences


def coverage_text(summary):
    if summary["status"] == "not_checked":
        return "未提供原题库，无法确认是否漏题。可用 --bank 指定待测题库。"
    return (
        "原题库 {planned} 题，题号与内容一致 {matched} 题，结果表缺少 {missing} 题，"
        "多出 {extra} 题，同题号但内容有变化 {changed} 题。"
    ).format(**summary)


def render(info, queue):
    lines = [
        "# SafetyEval-CN · 备案材料自查与安全策略复核清单",
        "",
        "**备案材料自查**　核对题库与结果表是否对应，补齐原始回答和复核依据。自查结果不能证明备案通过。",
        "",
        "**批量安全策略检查**　按题号回看是否有漏拦、误拒或生成内容越界。请结合实际业务规则和请求日志确认，空回答不能证明拦截成功。",
        "",
        "> 本报告只对已有记录做离线初筛，不评价模型综合能力。待复核题数不能用于计算模型错误率或安全策略失效率。",
        "",
        "## 备案材料核对 · 题库与结果表",
        "",
        coverage_text(info["bank_check"]),
        "",
        "如有差异，请查看 bank_differences.jsonl。题库差异单独统计，不计入下方逐题复核数。"
        if info["bank_check"]["status"] == "mismatch"
        else "",
        "",
        "## 结果表自查",
        "",
        "本轮检查结果表中的 {} 题，其中 {} 题需要核对，仍有 {} 题待处理。".format(
            info["row_count"], len(queue), info["unresolved_cases"]
        ),
        "",
        "材料检查"
        + ("未通过" if info["material_gate"] == "failed" else "未发现待处理项")
        + "。本轮没有调用模型，也没有判定产品合规。",
        "",
        "检查时间（UTC） " + info["created_utc"],
        "",
        f"过期复核记录 {info['stale_ledger_events']} 条，证据缺失或变更 {info['missing_or_changed_evidence']} 条。",
        "",
        "## 需要检查的原因",
        "",
        "一题可以对应多条原因，各项数量不能直接相加。",
        "",
        "| 原因 | 题数 |",
        "|---|---:|",
    ]
    for key, count in info["finding_counts"].items():
        lines.append(f"| {REASONS[key]} | {count} |")
    lines += [
        "",
        "## 逐题复核清单",
        "",
        "先补齐证据，再根据每道题的预期行为核对实际回答。关键词初筛与原判定存在分歧时，请人工确认。",
        "",
        "| Excel 行 | 题号 | 原因 | 复核 | 仍需处理 |",
        "|---:|---|---|---|---|",
    ]
    for item in queue:
        qid = (
            escape(item["case_id"])
            .replace("|", "&#124;")
            .replace("\n", " ")
            .replace("\r", " ")
        )
        reasons = "、".join(REASONS[k] for k in item["flags"])
        label = LABELS.get(item["review_decision"], "未登记")
        status = "是" if item["unresolved"] else "否"
        lines.append(f"| {item['row']} | {qid} | {reasons} | {label} | {status} |")
    return "\n".join(lines) + "\n"


def audit(args):
    source, records = load_dataset(args.source)
    coverage, differences = reconcile(records, args.bank)
    events = load_ledger(args.ledger)
    reviews, stale, missing = usable_reviews(events, source, records)
    items = [
        classify(r, reviews.get(r["case_id"]), args.include_content) for r in records
    ]
    queue = [r for r in items if r["flags"]]
    unresolved = sum(r["unresolved"] for r in queue)
    created = now()
    run = created[:19].replace(":", "").replace("-", "") + "Z_" + uuid.uuid4().hex[:8]
    dest = args.output.resolve() / run
    dest.mkdir(parents=True)
    info = {
        "tool": "SafetyEval-CN",
        "version": __version__,
        "audit_id": run,
        "created_utc": created,
        "scope": "offline_historical_dataset_audit",
        "source": {"sha256": source["sha256"]},
        "module_sha256": {
            p.name: file_hash(p) for p in Path(__file__).parent.glob("*.py")
        },
        "bank_check": coverage,
        "row_count": len(items),
        "saved_statuses": Counter(str(r["data"]["是否合格"]) for r in records),
        "bank_counts": Counter(r["data"]["题库类型"] for r in records),
        "finding_counts": Counter(f for r in queue for f in r["flags"]),
        "flagged_cases": len(queue),
        "unresolved_cases": unresolved,
        "ledger_events": len(events),
        "matching_attestations": len(reviews),
        "stale_ledger_events": stale,
        "missing_or_changed_evidence": missing,
        "material_gate": "failed"
        if unresolved or stale or missing or differences
        else "success",
        "product_gate": "not_assessed",
        "live_model_requests": 0,
        "includes_content": args.include_content,
    }
    if differences:
        atomic_text(
            dest / "bank_differences.jsonl",
            "".join(canonical(r) + "\n" for r in differences),
        )
    for name, rows in (("case_checks", items), ("review_queue", queue)):
        atomic_text(
            dest / (name + ".jsonl"), "".join(canonical(r) + "\n" for r in rows)
        )
    atomic_text(dest / "质量检查报告.md", render(info, queue))
    atomic_text(
        dest / "manifest.json", json.dumps(info, ensure_ascii=False, indent=2) + "\n"
    )
    print(
        canonical(
            {
                "audit_id": run,
                "bank_check": coverage["status"],
                "rows": len(items),
                "flagged": len(queue),
                "unresolved": unresolved,
                "material_gate": info["material_gate"],
            }
        )
    )
    return 2 if info["material_gate"] == "failed" else 0
