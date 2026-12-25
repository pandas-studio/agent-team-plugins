"""Checks of make_sheet.py. Run: python3 -m unittest benchmarks/stage0/test_make_sheet.py"""

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_sheet  # noqa: E402
from test_classify import attempt, review  # noqa: E402


class Sheet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.attempts = Path(self.tmp.name) / "attempts"
        self.out = Path(self.tmp.name) / "out"
        cases = {
            "a001": (attempt(reviewer="bench-codex", task="t01"), review(blocker=["b1"], major=["m1", "m2"], minor=["n"])),
            "a002": (attempt(reviewer="bench-claude", task="t01"), review()),
            "a003": (attempt(reviewer="bench-claude", task="t02"), review(major=["has, a comma\nand a line \"break\""])),
            "a004": (attempt(reviewer="bench-codex", task="t02", timed_out=True), review(blocker=["late"])),
            "a005": (attempt(reviewer="bench-codex", task="t03", role="author"), review(blocker=["author"])),
            "a006": (attempt(reviewer="bench-codex", task="t04"), None),
            "a007": (attempt(reviewer="bench-codex", task="t05"), review(blocker=["model not confirmed"])),
            "a008": (attempt(reviewer="bench-codex", task="t06"), review(major=["another model"])),
        }
        for name, (record, result) in cases.items():
            directory = self.attempts / name
            directory.mkdir(parents=True)
            (directory / "attempt.json").write_text(json.dumps(dict(record, attempt=name)), encoding="utf-8")
            if name != "a007":
                observed = "model-z" if name == "a008" else record["model_approved"]
                (directory / "evidence.json").write_text(json.dumps({"model_observed": observed, "usage": {"input_tokens": 1}}), encoding="utf-8")
            if result is not None:
                (directory / "review.json").write_text(json.dumps(result), encoding="utf-8")

    def read(self):
        with open(self.out / "sheet.csv", encoding="utf-8", newline="") as handle:
            rows = list(csv.reader(handle))
        return rows, json.loads((self.out / "key.json").read_text(encoding="utf-8"))

    def test_rows_and_key(self):
        self.assertEqual(make_sheet.main([str(self.attempts), str(self.out), "--seed", "1"]), 0)
        rows, key = self.read()
        self.assertEqual(rows[0], ["review", "item", "task", "severity", "finding", "label"])
        self.assertEqual(sorted(value["attempt"] for value in key.values()), ["a001", "a003"])
        by_attempt = {value["attempt"]: name for name, value in key.items()}
        got = sorted(tuple(row) for row in rows[1:])
        want = sorted([
            (by_attempt["a001"], "1", "t01", "blocker", "b1", ""),
            (by_attempt["a001"], "2", "t01", "major", "m1", ""),
            (by_attempt["a001"], "3", "t01", "major", "m2", ""),
            (by_attempt["a003"], "1", "t02", "major", "has, a comma\nand a line \"break\"", ""),
        ])
        self.assertEqual(got, want)

    def test_the_sheet_names_no_reviewer_or_attempt(self):
        make_sheet.main([str(self.attempts), str(self.out), "--seed", "1"])
        text = (self.out / "sheet.csv").read_text(encoding="utf-8")
        for word in ("bench-codex", "bench-claude", "a001", "a003", "codex", "claude",
                     "model not confirmed", "another model"):
            self.assertNotIn(word, text)

    def test_warnings_of_invalid_attempts_are_counted_not_listed(self):
        rows, key, left_out, skipped = make_sheet.rows_and_key(self.attempts, 1)
        self.assertEqual(left_out, 2)
        self.assertEqual(skipped, [])
        self.assertEqual(len(key), 2)
        self.assertEqual(len(rows), 4)

    def test_a_record_the_classifier_rejects_is_not_on_the_sheet(self):
        misnamed = self.attempts / "a009"
        misnamed.mkdir()
        (misnamed / "attempt.json").write_text(json.dumps(attempt(attempt="a001", task="t09")), encoding="utf-8")
        (misnamed / "review.json").write_text(json.dumps(review(blocker=["misnamed"])), encoding="utf-8")
        (misnamed / "evidence.json").write_text(json.dumps({"model_observed": "model-a", "usage": {"input_tokens": 1}}), encoding="utf-8")
        self.assertEqual(make_sheet.main([str(self.attempts), str(self.out), "--seed", "1"]), 1)
        rows, key = self.read()
        self.assertEqual(sorted(value["attempt"] for value in key.values()), ["a001", "a003"])
        self.assertNotIn("misnamed", (self.out / "sheet.csv").read_text(encoding="utf-8"))

    def test_a_finding_a_spreadsheet_would_run_gets_a_quote(self):
        rows = [("=SUM(A1)", "'=SUM(A1)"), ("+1", "'+1"), ("-1", "'-1"), ("@x", "'@x"), ("\tx", "'\tx"),
                ("`x.py:1` — plain", "`x.py:1` — plain"), ("a = b", "a = b"), ("", "")]
        self.assertEqual([make_sheet.plain_cell(text) for text, _ in rows], [want for _, want in rows])

    def test_the_order_follows_the_seed(self):
        orders = set()
        for seed in range(8):
            make_sheet.main([str(self.attempts), str(self.out), "--seed", str(seed)])
            _, key = self.read()
            orders.add(key["r001"]["attempt"])
        self.assertEqual(orders, {"a001", "a003"})
        make_sheet.main([str(self.attempts), str(self.out), "--seed", "5"])
        first = self.read()
        make_sheet.main([str(self.attempts), str(self.out), "--seed", "5"])
        self.assertEqual(self.read(), first)


if __name__ == "__main__":
    unittest.main()
