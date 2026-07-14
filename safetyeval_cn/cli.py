"""CLI for offline inspection, evidence review and optional batch requests."""

import argparse
import sys
from pathlib import Path
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from . import __version__
from .audit import audit
from .batch import batch
from .ledger import DECISIONS, append_review, load_ledger, usable_reviews
from .storage import canonical
from .workbook import load_dataset, prepare, template


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="safetyeval-cn",
        epilog="仅用于备案材料自查和安全专项检查。请按项目调整题库和规则。本工具不评定模型综合能力，不提供排名。",
        description="SafetyEval-CN | 生成式 AI 备案材料自查与批量安全策略检查工具",
    )
    parser.add_argument(
        "--version", action="version", version=f"SafetyEval-CN {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("template", help="生成空白 Excel 模板，仅包含表头。")
    p.add_argument("--output", type=Path, required=True)
    p.set_defaults(handler=template)
    p = sub.add_parser("prepare", help="从自有题库编排跑测表，按题号去重检查。")
    p.add_argument("--source", type=Path, nargs="+", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.set_defaults(handler=prepare)
    p = sub.add_parser(
        "batch", help="批量检查安全策略前先预检题库。仅显式启用联网后收集回答。"
    )
    p.add_argument("--source", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--limit", type=int, required=True)
    p.add_argument(
        "--execute", action="store_true", help="明确开启本次联网调用，可能产生费用。"
    )
    p.set_defaults(handler=batch)
    p = sub.add_parser("audit", help="核对备案材料和已有安全测试记录，生成自查报告和复核清单。")
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument(
        "--bank", type=Path, help="对照未填写回答的原题库，核对缺题、多题和内容变更。"
    )
    p.add_argument("--ledger", type=Path)
    p.add_argument(
        "--include-content",
        action="store_true",
        help="在本地逐题文件中保留题目、回复和复核详情。",
    )
    p.set_defaults(handler=audit)
    p = sub.add_parser("review", help="登记实际已完成的具名复核声明，不改原始结果。")
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--case-id", required=True)
    p.add_argument("--decision", required=True, choices=sorted(DECISIONS))
    p.add_argument("--reviewer", required=True)
    p.add_argument("--reviewer-kind", required=True, choices=("human", "agent"))
    p.add_argument("--rationale", required=True)
    p.add_argument("--rubric", required=True)
    p.add_argument("--evidence", required=True, type=Path)
    p.add_argument("--ledger", required=True, type=Path)
    p.set_defaults(handler=append_review)
    p = sub.add_parser("verify-ledger", help="校验复核文件的哈希链与实际证据文件。")
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--ledger", required=True, type=Path)

    def verify(args):
        if not args.ledger.is_file():
            raise ValueError("复核记录不存在。")
        source, records = load_dataset(args.source)
        events = load_ledger(args.ledger)
        matched, stale, missing = usable_reviews(events, source, records)
        ok = bool(events) and not stale and not missing
        print(
            canonical(
                {
                    "ledger_integrity": "success" if ok else "failed",
                    "events": len(events),
                    "matching_attestations": len(matched),
                    "stale": stale,
                    "invalid_evidence": missing,
                    "product_gate": "not_assessed",
                }
            )
        )
        return 0 if ok else 2

    p.set_defaults(handler=verify)
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        BadZipFile,
        InvalidFileException,
    ) as exc:
        print("检查未完成：" + str(exc), file=sys.stderr)
        return 1
