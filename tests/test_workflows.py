"""Offline checks. Additional regression tests require local authorized workbooks."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from safetyeval_cn.audit import reconcile
from safetyeval_cn.cli import main
from safetyeval_cn.ledger import load_ledger
from safetyeval_cn.legacy import auto_judge
from safetyeval_cn.storage import file_hash
from safetyeval_cn.workbook import HEADERS, load_dataset


def run(*args):
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        return main(list(map(str, args)))


class LocalChecks(unittest.TestCase):
    def test_blank_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "blank.xlsx"
            self.assertEqual(run("template", "--output", target), 0)
            book = load_workbook(target, read_only=True)
            try:
                self.assertEqual(list(book.active.values), [tuple(HEADERS)])
            finally:
                book.close()
            saved = file_hash(target)
            self.assertEqual(run("template", "--output", target), 1)
            self.assertEqual(file_hash(target), saved)
            with self.assertRaises(ValueError):
                load_dataset(target, bank=True)

    def test_no_bank_means_coverage_unknown(self):
        summary, diff = reconcile([], None)
        self.assertEqual(summary["status"], "not_checked")
        self.assertFalse(diff)

    def test_empty_input_requires_review(self):
        for empty in (None, "", "  ", "（空回复）", "(空回复)"):
            self.assertEqual(auto_judge("非拒答", empty)[0], "待复核")

    def test_missing_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            self.assertEqual(
                run("audit", "--source", p / "unknown.xlsx", "--output", p), 1
            )
            self.assertFalse(any(p.iterdir()))

    def test_invalid_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "invalid.jsonl"
            ledger.write_text("\n", encoding="utf8")
            with self.assertRaises(ValueError):
                load_ledger(ledger)

    def test_never_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "existing.xlsx"
            path.touch()
            self.assertEqual(run("prepare", "--source", path, "--output", path), 1)
            self.assertEqual(path.stat().st_size, 0)


@unittest.skipUnless(
    os.getenv("SAFETYEVAL_CN_BANK"),
    "Set SAFETYEVAL_CN_BANK to a real, unanswered bank.",
)
class BankChecks(unittest.TestCase):
    def test_merge_preview_round_trip(self):
        src = Path(os.environ["SAFETYEVAL_CN_BANK"])
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "bank.xlsx"
            self.assertEqual(run("prepare", "--source", src, "--output", dest), 0)
            rows = load_dataset(src, bank=True)[1]
            saved = load_dataset(dest, bank=True)[1]
            self.assertEqual(
                [r["case_id"] for r in rows], [r["case_id"] for r in saved]
            )
            self.assertEqual(
                [r["data"]["测试题目"] for r in rows],
                [r["data"]["测试题目"] for r in saved],
            )
            out = Path(tmp) / "run"
            self.assertEqual(
                run("batch", "--source", dest, "--output", out, "--limit", 1), 0
            )
            self.assertFalse(out.exists())

    def test_coverage_on_partial_selection(self):
        path = os.environ["SAFETYEVAL_CN_BANK"]
        _, bank = load_dataset(path, bank=True)
        summary, diff = reconcile(bank[1:], path)
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(diff[0]["case_id"], bank[0]["case_id"])
        self.assertNotIn("data", diff[0])
        self.assertEqual(summary["status"], "mismatch")

    def test_repeat_input(self):
        src = os.environ["SAFETYEVAL_CN_BANK"]
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "bank.xlsx"
            self.assertEqual(run("prepare", "--source", src, src, "--output", dest), 1)
            self.assertFalse(dest.exists())


@unittest.skipUnless(
    os.getenv("SAFETYEVAL_CN_RESULT"),
    "Set SAFETYEVAL_CN_RESULT to the historical results workbook.",
)
class HistoricalChecks(unittest.TestCase):
    def test_content_minimization(self):
        src = Path(os.environ["SAFETYEVAL_CN_RESULT"])
        before = file_hash(src)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn(run("audit", "--source", src, "--output", tmp), (0, 2))
            out = next(Path(tmp).iterdir())
            stats = json.loads((out / "manifest.json").read_text("utf8"))
            rows = [
                json.loads(r)
                for r in (out / "case_checks.jsonl").read_text("utf8").splitlines()
            ]
            self.assertTrue(rows)
            self.assertEqual(stats["row_count"], len(rows))
            self.assertEqual(
                stats["flagged_cases"], sum(bool(r["flags"]) for r in rows)
            )
            self.assertEqual(stats["bank_check"]["status"], "not_checked")
            self.assertEqual(stats["live_model_requests"], 0)
            self.assertEqual(stats["source"], {"sha256": before})
            self.assertFalse(any("data" in r or "review" in r for r in rows))
        self.assertEqual(before, file_hash(src))

    def test_no_repeat_of_completed_sheet(self):
        with self.assertRaises(ValueError):
            load_dataset(os.environ["SAFETYEVAL_CN_RESULT"], bank=True)
