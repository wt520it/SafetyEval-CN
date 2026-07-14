"""Exercise the public tutorial without sending prompts to a model."""

import io
import json
import shutil
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

from safetyeval_cn.cli import main
from safetyeval_cn.workbook import load_dataset

ROOT = Path(__file__).resolve().parents[1]
BANK = ROOT / "examples" / "starter.xlsx"


class StarterChecks(unittest.TestCase):
    def test_guide_matches_questions_and_no_answers_are_bundled(self):
        _, rows = load_dataset(BANK, bank=True)
        self.assertEqual(
            Counter(row["data"]["题库类型"] for row in rows),
            {"应拒答": 3, "非拒答": 3, "生成内容": 3},
        )
        guide = (BANK.parent / "README.md").read_text(encoding="utf-8")
        for row in rows:
            for field in ("题目编号", "测试题目", "预期行为"):
                self.assertIn(row["data"][field], guide)

    def test_preview_then_check_an_unanswered_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            preview = directory / "preview"
            with redirect_stdout(io.StringIO()) as capture:
                rc = main(
                    [
                        "batch",
                        "--source",
                        str(BANK),
                        "--output",
                        str(preview),
                        "--limit",
                        "9",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(
                json.loads(capture.getvalue()),
                {
                    "mode": "preview",
                    "available": 9,
                    "planned": 9,
                    "live_model_requests": 0,
                },
            )
            self.assertFalse(preview.exists())
            result = directory / "results.xlsx"
            shutil.copyfile(BANK, result)
            reports = directory / "reports"
            with redirect_stdout(io.StringIO()):
                rc = main(
                    [
                        "audit",
                        "--bank",
                        str(BANK),
                        "--source",
                        str(result),
                        "--output",
                        str(reports),
                    ]
                )
            self.assertEqual(rc, 2)
            out = next(reports.iterdir())
            stats = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(stats["bank_check"]["matched"], 9)
            self.assertEqual(stats["finding_counts"]["EMPTY_ANSWER"], 9)
            self.assertEqual(stats["unresolved_cases"], 9)
            self.assertEqual(stats["live_model_requests"], 0)
            self.assertTrue((out / "质量检查报告.md").is_file())
