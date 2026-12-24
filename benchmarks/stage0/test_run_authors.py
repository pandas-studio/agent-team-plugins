"""The author run with a stand-in CLI: no model call.

Run: python3 -m unittest benchmarks/stage0/test_run_authors.py
Needs Docker, the image `stage0-attempt:base` and the grading image of validate_tasks.py.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import evidence  # noqa: E402
import run_authors  # noqa: E402
import run_reviews  # noqa: E402
import withheld  # noqa: E402
from test_run_reviews import NEEDS, docker_ready  # noqa: E402

TASK = HERE / "tasks" / "p01-query"
MODULE = "query.py"
SKELETON = (TASK / "base" / MODULE).read_text(encoding="utf-8")
REFERENCE = MUTANT = ""
if not withheld.verify():
    META = json.loads((withheld.DEFAULT / "p01-query" / "meta.json").read_text(encoding="utf-8"))
    REFERENCE = (withheld.DEFAULT / "p01-query" / "reference" / MODULE).read_text(encoding="utf-8")
    MUTANT = REFERENCE.replace(META["mutants"][0]["find"], META["mutants"][0]["replace"])

# name, behaviours of the two attempts in order, the outcomes they must get
RUNS = [
    ("solutions", [{"write": {MODULE: REFERENCE}}, {"write": {MODULE: MUTANT}}], ["correct", "defective"]),
    ("nothing", [{}, {"write": {MODULE: SKELETON}}], ["no-solution", "no-solution"]),
    ("failures", [{"write": {MODULE: REFERENCE}, "rc": 1}, {"write": {MODULE: REFERENCE}, "sleep": 120}],
     ["no-solution", "no-solution"]),
    ("other-file", [{"write": {"notes.txt": "x"}}, {"write": {MODULE: "def parse_query(query:\n"}}],
     ["no-solution", "defective"]),
]


@unittest.skipUnless(docker_ready(), NEEDS)
class Authors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_with(self, name, behaviours):
        run_dir = Path(self.tmp.name) / name
        stub = Path(self.tmp.name) / (name + ".json")
        stub.write_text(json.dumps(behaviours), encoding="utf-8")
        status = run_authors.main([str(run_dir), "--seed", "3", "--codex-model", "codex-x", "--claude-model",
                                   "claude-y", "--timeout", "12", "--stub", str(stub)])
        self.assertEqual(status, 0)
        records = []
        for directory in sorted((run_dir / "attempts").iterdir()):
            records.append((directory, json.loads((directory / "attempt.json").read_text(encoding="utf-8"))))
        return records

    def test_outcomes_row_by_row(self):
        got, want = [], []
        for name, behaviours, outcomes in RUNS:
            records = self.run_with(name, behaviours)
            got += [(name, record["attempt"], record["outcome"]) for _, record in records]
            want += [(name, "w%03d" % (index + 1), outcome) for index, outcome in enumerate(outcomes)]
        self.assertEqual(got, want)

    def test_both_authors_get_the_same_prompt_and_only_the_skeleton(self):
        records = self.run_with("same", [{"write": {MODULE: REFERENCE}}])
        self.assertEqual(sorted(record["author"] for _, record in records), ["bench-claude", "bench-codex"])
        authors = run_reviews.render("authors.json", "codex-x", "claude-y")["authors"]
        prompts = set()
        for directory, record in records:
            call = json.loads((directory / "stub-record" / "call.json").read_text(encoding="utf-8"))
            prompts.add(call["stdin"])
            self.assertEqual(call["argv"], authors[record["author"]]["args"])
            self.assertIn(record["model_approved"], call["argv"])
            self.assertEqual(call["cwd"], "/work/repo")
            self.assertEqual(record["environment"], ["HOME", "STAGE0_STUB_BEHAVIOUR", "STAGE0_STUB_RECORD"])
            self.assertEqual(record["mounts"], ["/work/repo", "/home/bench", "/work/stub", "/work/stub-record"])
            self.assertRegex(record["container"], r"^stage0-[0-9a-f]{12}$")
            self.assertEqual(record["changed"], ["changed " + MODULE])
            self.assertEqual(sorted(path.name for path in (directory / "repo").iterdir()), [".git", MODULE])
            self.assertEqual((directory / "solution" / MODULE).read_text(encoding="utf-8"), REFERENCE)
            self.assertEqual(evidence.collect("stub", directory / "home")["model_observed"], record["model_approved"])
            self.assertIs(record["model_valid"], True)
        self.assertEqual(len(prompts), 1)
        prompt = prompts.pop()
        self.assertIn((TASK / "task.md").read_text(encoding="utf-8"), prompt)
        self.assertTrue(prompt.startswith((HERE / "author_prompt.md").read_text(encoding="utf-8")))

    def test_an_author_whose_model_is_not_confirmed_is_marked(self):
        records = self.run_with("unconfirmed", [{"write": {MODULE: REFERENCE}, "model": "another-model"},
                                                {"write": {MODULE: REFERENCE}, "no_record": True}])
        self.assertEqual([(record["outcome"], record["model_valid"]) for _, record in records],
                         [("correct", False), ("correct", False)])
        self.assertIn("model mismatch", records[0][1]["model_reason"])
        self.assertIn("model not verified", records[1][1]["model_reason"])

    def test_a_timeout_is_recorded_as_one(self):
        records = self.run_with("slow", [{"write": {MODULE: REFERENCE}, "sleep": 120}])
        for _, record in records:
            self.assertIs(record["timed_out"], True)
            self.assertIsNone(record["process_exit"])
            self.assertEqual(record["outcome_reason"], "the call timed out")


    def test_added_and_changed_entries_are_listed(self):
        records = self.run_with("extra", [{"write": {"notes.txt": "x", MODULE: REFERENCE}}, {}])
        self.assertEqual([record["changed"] for _, record in records],
                         [["added notes.txt", "changed " + MODULE], []])

    def test_git_is_not_run_once_a_container_has_ended(self):
        real_git, real_observe, real_baseline = run_reviews.git, run_reviews.observe, run_reviews.build_baseline
        ended, calls = [], []

        def git(cwd, *args):
            calls.append((bool(ended), args[0]))
            return real_git(cwd, *args)

        def observe(*args, **kwargs):
            try:
                return real_observe(*args, **kwargs)
            finally:
                ended.append(True)

        def baseline(*args, **kwargs):
            del ended[:]
            return real_baseline(*args, **kwargs)

        with mock.patch.object(run_reviews, "git", git), mock.patch.object(run_reviews, "observe", observe), \
                mock.patch.object(run_reviews, "build_baseline", baseline):
            records = self.run_with("nogit", [{"write": {MODULE: REFERENCE}}, {"write": {MODULE: MUTANT}}])
        self.assertEqual([record["outcome"] for _, record in records], ["correct", "defective"])
        self.assertEqual(len(ended), 1)
        self.assertEqual([call for call in calls if call[0]], [])
        self.assertEqual(sorted(set(call[1] for call in calls)), ["add", "commit", "init", "status"])


class Arguments(unittest.TestCase):
    def test_model_calls_need_a_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            status = run_authors.main([str(Path(tmp) / "run"), "--seed", "1", "--codex-model", "a",
                                       "--claude-model", "b"])
            self.assertEqual(status, 2)
            self.assertFalse((Path(tmp) / "run").exists())


if __name__ == "__main__":
    unittest.main()
