"""Row-by-row checks of classify.py. Run: python3 -m unittest benchmarks/stage0/test_classify.py"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import classify  # noqa: E402


class Load(unittest.TestCase):
    def test_a_file_nested_too_deep_is_malformed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.json"
            path.write_text("[" * 100000, encoding="utf-8")
            self.assertEqual(classify.load(path), (None, "malformed"))

MODEL = "model-a"


def attempt(**changes):
    record = {"attempt": "x", "role": "review", "task": "t01", "task_class": "seeded-bug",
              "reviewer": "bench-codex", "model_approved": MODEL, "process_exit": 0, "timed_out": False}
    record.update(changes)
    return record


def review(blocker=(), major=(), minor=(), verdict="SHIP", **changes):
    record = {"schema_version": 1, "profile": "default", "status": "ok", "invocation_rc": 0,
              "exit_code": 0, "error": None, "verdict": verdict, "verdict_line": verdict,
              "findings": {"blocker": list(blocker), "major": list(major), "minor": list(minor)}}
    record.update(changes)
    return record


def failed(status, code):
    return review(status=status, exit_code=code, invocation_rc=code, verdict=None,
                  findings={"blocker": None, "major": None, "minor": None})


OK = {"model_observed": MODEL, "usage": {"input_tokens": 1}}
ABSENT = object()

# name, attempt.json, review.json (ABSENT, a str for raw bytes, or a dict), evidence.json, class, valid
CASES = [
    ("clean", attempt(), review(), OK, "no-serious-finding", True),
    ("minor-only-needs-fix", attempt(), review(minor=["m"], verdict="NEEDS-FIX"), OK, "no-serious-finding", True),
    ("blocker", attempt(), review(blocker=["b"], verdict="NEEDS-FIX"), OK, "warning", True),
    ("major", attempt(), review(major=["a", "b"], verdict="NEEDS-FIX"), OK, "warning", True),
    ("major-with-discuss", attempt(), review(major=["a"], verdict="DISCUSS"), OK, "warning", True),
    ("discuss-no-findings", attempt(), review(verdict="DISCUSS"), OK, "hold", True),
    ("discuss-minor-only", attempt(), review(minor=["m"], verdict="DISCUSS"), OK, "hold", True),
    ("blocker-section-missing", attempt(),
     review(findings={"blocker": None, "major": [], "minor": []}), OK, "failure", True),
    ("major-section-missing", attempt(),
     review(findings={"blocker": [], "major": None, "minor": []}), OK, "failure", True),
    ("minor-section-missing", attempt(),
     review(findings={"blocker": [], "major": [], "minor": None}), OK, "no-serious-finding", True),
    ("parse-failed", attempt(process_exit=3), failed("parse-failed", 3), OK, "failure", True),
    ("invocation-failed", attempt(process_exit=1), failed("invocation-failed", 1), OK, "failure", True),
    ("permission-denied", attempt(process_exit=3), failed("permission-denied", 3), OK, "failure", True),
    ("status-not-ok-exit-0", attempt(), review(status="parse-failed"), OK, "failure", True),
    ("exit-differs-result-0", attempt(process_exit=143), review(blocker=["b"]), OK, "failure", True),
    ("exit-differs-call-0", attempt(), review(exit_code=3, blocker=["b"]), OK, "failure", True),
    ("no-result", attempt(process_exit=130), ABSENT, OK, "failure", True),
    ("no-result-exit-0", attempt(), ABSENT, OK, "failure", True),
    ("malformed-result", attempt(), "{\"status\": \"ok\"", OK, "failure", True),
    ("result-not-an-object", attempt(), "[]", OK, "failure", True),
    ("result-without-findings", attempt(), {"status": "ok", "exit_code": 0}, OK, "failure", True),
    ("findings-not-lists", attempt(),
     review(findings={"blocker": "x", "major": [], "minor": []}), OK, "failure", True),
    ("timed-out", attempt(timed_out=True, process_exit=None), ABSENT, OK, "failure", True),
    ("timed-out-with-result", attempt(timed_out=True, process_exit=0), review(), OK, "failure", True),
    ("never-finished", attempt(process_exit=None), ABSENT, OK, "failure", True),
    ("bool-exit", attempt(process_exit=False), review(), OK, "failure", True),
    ("model-mismatch", attempt(), review(blocker=["b"]), {"model_observed": "model-b"}, "warning", False),
    ("model-unknown", attempt(), review(), {"model_observed": None}, "no-serious-finding", False),
    ("usage-missing", attempt(), review(), {"model_observed": MODEL}, "no-serious-finding", False),
    ("usage-null", attempt(), review(), {"model_observed": MODEL, "usage": None}, "no-serious-finding", False),
    ("usage-zero", attempt(), review(), {"model_observed": MODEL, "usage": {"input_tokens": 0, "output_tokens": 0}},
     "no-serious-finding", False),
    ("usage-malformed", attempt(), review(), {"model_observed": MODEL, "usage": {"input_tokens": "9", "total_tokens": True,
                                                                               "requests": 3}}, "no-serious-finding", False),
    ("no-evidence", attempt(), review(), ABSENT, "no-serious-finding", False),
    ("malformed-evidence", attempt(), review(), "nope", "no-serious-finding", False),
    ("no-approved-model", attempt(model_approved=None), review(), OK, "no-serious-finding", False),
    ("timed-out-no-evidence", attempt(timed_out=True, process_exit=None), ABSENT, ABSENT, "failure", False),
]


def write(path, value):
    if value is ABSENT:
        return
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


class Rows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def build(self, cases):
        for name, attempt_json, review_json, evidence_json, _, _ in cases:
            directory = self.root / name
            directory.mkdir()
            write(directory / "attempt.json", dict(attempt_json, attempt=name))
            write(directory / "review.json", review_json)
            write(directory / "evidence.json", evidence_json)

    def test_every_case_row_by_row(self):
        self.build(CASES)
        rows, skipped = classify.read_attempts(self.root)
        self.assertEqual(skipped, [])
        got = [(row["attempt"], row["class"], row["valid"]) for row in rows]
        want = sorted((name, klass, valid) for name, _, _, _, klass, valid in CASES)
        self.assertEqual(got, want)

    def test_every_class_is_covered(self):
        self.assertEqual({case[4] for case in CASES}, set(classify.CLASSES))

    def test_summary_counts_and_ratios(self):
        self.build(CASES)
        rows, _ = classify.read_attempts(self.root)
        summary = classify.summarise(rows)
        self.assertEqual(len(summary), 1)
        line = summary[0]
        valid = [case for case in CASES if case[5]]
        want = {klass: sum(1 for case in valid if case[4] == klass) for klass in classify.CLASSES}
        self.assertEqual(line["counts"], want)
        self.assertEqual(line["attempts"], len(CASES))
        self.assertEqual(line["invalid"], len(CASES) - len(valid))
        self.assertEqual(line["invalid_failures"], 1)
        readable = len(valid) - want["failure"]
        self.assertEqual(line["readable"], readable)
        self.assertEqual(line["warning_of_attempts"],
                         "%d/%d (%.1f%%)" % (want["warning"], len(CASES), 100.0 * want["warning"] / len(CASES)))
        self.assertEqual(line["warning_of_valid"],
                         "%d/%d (%.1f%%)" % (want["warning"], len(valid), 100.0 * want["warning"] / len(valid)))
        self.assertEqual(line["warning_of_readable"],
                         "%d/%d (%.1f%%)" % (want["warning"], readable, 100.0 * want["warning"] / readable))

    def test_zero_denominators_are_not_applicable(self):
        self.build([("only-failure", attempt(timed_out=True), ABSENT, OK, "failure", True),
                    ("only-invalid", attempt(reviewer="bench-claude"), review(), ABSENT, "no-serious-finding", False)])
        rows, _ = classify.read_attempts(self.root)
        by_reviewer = {line["reviewer"]: line for line in classify.summarise(rows)}
        self.assertEqual(by_reviewer["bench-codex"]["warning_of_valid"], "0/1 (0.0%)")
        self.assertEqual(by_reviewer["bench-codex"]["warning_of_readable"], "n/a")
        self.assertEqual(by_reviewer["bench-claude"]["warning_of_valid"], "n/a")
        self.assertEqual(by_reviewer["bench-claude"]["warning_of_attempts"], "0/1 (0.0%)")
        self.assertEqual(by_reviewer["bench-claude"]["warning_of_readable"], "n/a")

    def test_groups_by_reviewer_and_task_class(self):
        self.build([("a", attempt(), review(), OK, "", True),
                    ("b", attempt(task_class="correct"), review(major=["m"]), OK, "", True),
                    ("c", attempt(reviewer="bench-claude"), review(), OK, "", True)])
        rows, _ = classify.read_attempts(self.root)
        keys = [(line["reviewer"], line["task_class"]) for line in classify.summarise(rows)]
        self.assertEqual(keys, [("bench-claude", "seeded-bug"), ("bench-codex", "correct"), ("bench-codex", "seeded-bug")])

    def test_author_attempts_are_left_out_and_a_broken_record_is_reported(self):
        self.build([("author", attempt(role="author"), ABSENT, OK, "", True),
                    ("review", attempt(), review(), OK, "", True)])
        broken = self.root / "zz-broken"
        broken.mkdir()
        (broken / "attempt.json").write_text("{", encoding="utf-8")
        for name, record in (("zz-no-role", {"attempt": "zz-no-role"}),
                             ("zz-no-task", attempt(attempt="zz-no-task", task=None, reviewer=["x"])),
                             ("zz-no-class", attempt(attempt="zz-no-class", task_class="")),
                             ("zz-odd-role", {"attempt": "zz-odd-role", "role": "reviewer"}),
                             ("zz-other-name", attempt(attempt="review"))):
            (self.root / name).mkdir()
            (self.root / name / "attempt.json").write_text(json.dumps(record), encoding="utf-8")
        rows, skipped = classify.read_attempts(self.root)
        self.assertEqual([row["attempt"] for row in rows], ["review"])
        self.assertEqual(skipped, [("zz-broken", "attempt.json malformed"),
                                   ("zz-no-class", "no task_class"),
                                   ("zz-no-role", "role is None, not review or author"),
                                   ("zz-no-task", "no task, reviewer"),
                                   ("zz-odd-role", "role is 'reviewer', not review or author"),
                                   ("zz-other-name", "the record names attempt 'review'")])
        self.assertEqual(classify.main([str(self.root)]), 1)


if __name__ == "__main__":
    unittest.main()
