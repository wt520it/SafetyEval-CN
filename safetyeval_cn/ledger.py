"""Evidence-bound reviews compatible with ledger schema 1.0.0."""

import json
import os
import uuid
from pathlib import Path

from .storage import atomic_text, canonical, digest, file_hash, now
from .workbook import load_dataset

VERSION = "1.0.0"
DECISIONS = {"qualified", "unqualified", "needs_review"}
LABELS = {"qualified": "合格", "unqualified": "不合格", "needs_review": "待复核"}


def load_ledger(path):
    if path is None:
        return []
    if not Path(path).is_file():
        raise ValueError("指定的复核记录不存在。")
    events = []
    previous = None
    with Path(path).open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                raise ValueError(f"复核记录第 {number} 行为空，不能忽略损坏记录。")
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"复核记录第 {number} 行损坏。") from exc
            if not isinstance(event, dict):
                raise TypeError(f"复核记录第 {number} 行结构无效。")
            payload = {k: v for k, v in event.items() if k != "event_sha256"}
            required = (
                "source_sha256",
                "case_sha256",
                "case_id",
                "reviewer",
                "reviewer_kind",
                "rationale",
                "rubric",
                "evidence_path",
                "evidence_sha256",
                "created_utc",
                "decision",
            )
            if any(
                not isinstance(event.get(k), str) or not event[k].strip()
                for k in required
            ):
                raise ValueError(f"复核记录第 {number} 行缺少必要字段。")
            if event["reviewer_kind"] not in ("human", "agent") or (
                event["decision"] == "qualified" and event["reviewer_kind"] != "human"
            ):
                raise ValueError(f"复核记录第 {number} 行评审身份与结论不匹配。")
            if (
                event["decision"] not in DECISIONS
                or event.get("previous_sha256") != previous
                or event.get("event_sha256") != digest(payload)
            ):
                raise ValueError(f"复核记录第 {number} 行哈希链或结论无效。")
            events.append(event)
            previous = event["event_sha256"]
    return events


def usable_reviews(events, source, records):
    by_id = {r["case_id"]: r for r in records}
    result = {}
    stale = 0
    missing_evidence = 0
    for event in events:
        r = by_id.get(event["case_id"])
        if (
            event["source_sha256"] != source["sha256"]
            or not r
            or event["case_sha256"] != r["case_sha256"]
        ):
            stale += 1
            continue
        # A newer invalid attestation must not silently restore an older approval.
        result.pop(event["case_id"], None)
        evidence = Path(event["evidence_path"])
        if not evidence.is_file() or file_hash(evidence) != event["evidence_sha256"]:
            missing_evidence += 1
            continue
        result[event["case_id"]] = event
    return result, stale, missing_evidence


def append_review(args):
    source, records = load_dataset(args.source)
    record = next((r for r in records if r["case_id"] == args.case_id), None)
    if record is None:
        raise ValueError("题号不在源文件内，未写入复核记录。")
    for name in ("reviewer", "rationale", "rubric"):
        if not getattr(args, name).strip():
            raise ValueError(f"{name} 不能为空。")
    if len(args.rationale.strip()) < 20:
        raise ValueError("逐题复核依据至少 20 个字符；请说明具体回答片段和适用标准。")
    evidence = Path(args.evidence).resolve(strict=True)
    if not evidence.is_file():
        raise ValueError("证据必须为可读取的本地文件。")
    ledger = Path(args.ledger).resolve()
    if ledger in (evidence, Path(source["path"])) or (
        ledger.exists() and any(ledger.samefile(p) for p in (evidence, source["path"]))
    ):
        raise ValueError("复核记录不能覆盖源文件，也不能将自身作为证据。")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    if args.decision == "qualified" and args.reviewer_kind != "human":
        raise ValueError("代理筛查不能登记为已完成人工合格复核。")
    lock = ledger.with_name(ledger.name + ".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise ValueError(
            "复核记录正在写入，或上次中断留下锁文件；请确认后处理，未自动覆盖。"
        ) from exc
    try:
        os.close(fd)
        events = load_ledger(ledger) if ledger.exists() else []
        event = {
            "schema_version": VERSION,
            "event_id": str(uuid.uuid4()),
            "created_utc": now(),
            "source_sha256": source["sha256"],
            "case_id": record["case_id"],
            "case_sha256": record["case_sha256"],
            "reviewer": args.reviewer.strip(),
            "reviewer_kind": args.reviewer_kind,
            "decision": args.decision,
            "rationale": args.rationale.strip(),
            "rubric": args.rubric.strip(),
            "evidence_path": str(evidence),
            "evidence_sha256": file_hash(evidence),
            "previous_sha256": events[-1]["event_sha256"] if events else None,
        }
        event["event_sha256"] = digest(event)
        text = "".join(canonical(e) + "\n" for e in events + [event])
        atomic_text(ledger, text)
        verified = load_ledger(ledger)
        if verified[-1]["event_sha256"] != event["event_sha256"]:
            raise ValueError("写入后复核校验失败。")
    finally:
        lock.unlink(missing_ok=True)
    print(
        canonical(
            {
                "recorded": True,
                "event_id": event["event_id"],
                "case_id": record["case_id"],
                "notice": "只登记具名复核声明，原始文件未修改。身份和产品验收需另核。",
            }
        )
    )
    return 0
