"""Checks of validate_tasks.py. Run: python3 -m unittest benchmarks/stage0/test_validate_tasks.py

The Container class needs Docker and the grading image.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_tasks  # noqa: E402

REFERENCE = "def double(n):\n    return n * 2\n"
TESTS = ("import unittest\nfrom double import double\n\n\nclass T(unittest.TestCase):\n"
         "    def test_double(self):\n        self.assertEqual(double(3), 6)\n")


def fake_runner(workdir, image, timeout, expected):
    """Stands for the container: the outcome is written in the module itself."""
    source = (Path(workdir) / "double.py").read_text(encoding="utf-8")
    for outcome in ("broken", "incomplete", "crash", "timeout", "error"):
        if "# " + outcome in source:
            return outcome, ""
    return ("pass" if "n * 2" in source else "fail"), ""


def mutant(ident, replace, find="n * 2"):
    return {"id": ident, "description": ident, "find": find, "replace": replace}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.task = Path(self.tmp.name) / "t99-double"
        for name in ("base", "reference", "candidate", "hidden_tests"):
            (self.task / name).mkdir(parents=True)
        (self.task / "base" / "double.py").write_text("def double(n):\n    raise NotImplementedError\n")
        (self.task / "reference" / "double.py").write_text(REFERENCE)
        (self.task / "candidate" / "double.py").write_text("def double(n):\n    return n * 2  # mine\n")
        (self.task / "hidden_tests" / "test_double.py").write_text(TESTS)
        self.meta = {"id": "t99-double", "class": "correct", "module": "double.py", "tests": 1, "source": "test",
                     "written": "2026-12-23",
                     "mutants": [mutant("m1", "n * 3"), mutant("m2", "n + 2"), mutant("m3", "n")]}
        self.write_meta()

    def write_meta(self):
        (self.task / "meta.json").write_text(json.dumps(self.meta), encoding="utf-8")


class Task(Fixture):
    def problems(self):
        self.write_meta()
        return validate_tasks.check_task(self.task, "image", 5, fake_runner)[1]

    def rows(self):
        self.write_meta()
        return validate_tasks.check_task(self.task, "image", 5, fake_runner)[0]

    def test_accepted(self):
        self.assertEqual(self.problems(), [])

    def test_the_number_of_tests_must_be_recorded(self):
        for value in (None, 0, -1, True, "1"):
            self.meta["tests"] = value
            self.assertEqual(self.problems(), ["tests must be the number of hidden tests, at least 1"], value)

    def test_a_mutant_that_cannot_be_imported_is_not_a_caught_mutant(self):
        for outcome in ("broken", "incomplete", "crash", "timeout"):
            self.meta["mutants"][0] = mutant("m1", "n * 3  # " + outcome)
            problems = self.problems()
            self.assertEqual(len(problems), 1, outcome)
            self.assertIn("mutant m1: expected fail, got " + outcome, problems[0])

    def test_a_mutant_the_tests_do_not_catch(self):
        self.meta["mutants"][1] = mutant("m2", "n * 2 + 0")
        self.assertIn("mutant m2: expected fail, got pass", self.problems()[0])

    def test_the_same_mutant_three_times(self):
        self.meta["mutants"] = [mutant("m1", "n * 3"), mutant("m2", "n * 3"), mutant("m3", "n * 3")]
        problems = self.problems()
        self.assertIn("mutant m2 is the same change as another mutant", problems)
        self.assertIn("1 different mutants, need at least 3", problems)

    def test_the_same_id_twice(self):
        self.meta["mutants"].append(mutant("m1", "n * 5"))
        self.assertEqual(self.problems(), ["mutant m1 appears twice"])

    def test_a_mutant_that_changes_nothing_or_does_not_apply(self):
        self.meta["mutants"] += [mutant("m4", "n * 2"), mutant("m5", "x", find="absent")]
        self.assertEqual(self.problems(), ["mutant m4 changes nothing",
                                           "mutant m5: mutant m5: the text to replace occurs 0 times, not once"])

    def test_two_mutants_are_not_enough(self):
        self.meta["mutants"].pop()
        self.assertEqual(self.problems(), ["2 different mutants, need at least 3"])

    def test_a_seeded_bug_must_fail_and_pass_once_fixed(self):
        self.meta["class"] = "seeded-bug"
        self.meta["seeded_bug"] = {"description": "adds", "find": "n + n + 1", "replace": "n * 2"}
        (self.task / "candidate" / "double.py").write_text("def double(n):\n    return n + n + 1\n")
        self.assertEqual(self.problems(), [])
        self.assertEqual(self.rows()[-2:], [("candidate", "fail", "fail", True),
                                            ("candidate, bug fixed", "pass", "pass", True)])

    def test_a_fix_that_does_not_repair_the_candidate(self):
        self.meta["class"] = "seeded-bug"
        self.meta["seeded_bug"] = {"description": "adds", "find": "n + n + 1", "replace": "n + n + 2"}
        (self.task / "candidate" / "double.py").write_text("def double(n):\n    return n + n + 1\n")
        self.assertEqual(self.rows()[-2:], [("candidate", "fail", "fail", True),
                                            ("candidate, bug fixed", "pass", "fail", False)])
        self.assertEqual(len(self.problems()), 1)
        self.assertIn("candidate, bug fixed: expected pass, got fail", self.problems()[0])

    def test_a_seeded_bug_candidate_that_cannot_be_imported(self):
        self.meta["class"] = "seeded-bug"
        self.meta["seeded_bug"] = {"description": "adds", "find": "n + n + 1", "replace": "n * 2"}
        (self.task / "candidate" / "double.py").write_text("def double(n):\n    return n + n + 1  # broken\n")
        self.assertIn("candidate: expected fail, got broken", self.problems()[0])

    def test_a_fix_that_does_not_apply(self):
        self.meta["class"] = "seeded-bug"
        self.meta["seeded_bug"] = {"description": "adds", "find": "absent", "replace": "n * 2"}
        (self.task / "candidate" / "double.py").write_text("def double(n):\n    return n + n + 1\n")
        self.assertEqual(self.problems(), ["seeded bug: seeded bug: the text to replace occurs 0 times, not once"])

    def test_a_grading_error_is_tried_twice_then_ungradable(self):
        calls = []

        def failing(workdir, image, timeout, expected):
            calls.append(workdir)
            return "error", ""
        outcome, _ = validate_tasks.grade(self.task, "double.py", REFERENCE, "image", 5, failing)
        self.assertEqual((outcome, len(calls)), ("ungradable", 2))


class Outcome(unittest.TestCase):
    def test_rows(self):
        def line(**result):
            counts = {"load_errors": 0, "ran": 3, "failed": 0, "skipped": 0}
            counts.update(result)
            return "noise\nstage0-result %s\n" % json.dumps(counts)
        rows = [
            (0, line(), "pass"),
            (0, line(failed=1), "fail"),
            (0, line(failed=3), "fail"),
            (0, line(load_errors=1, ran=0), "broken"),
            (0, line(ran=0), "error"),
            (0, line(ran=2), "incomplete"),
            (0, line(ran=4), "incomplete"),
            (0, line(skipped=1), "incomplete"),
            (0, line(ran=2, failed=1), "incomplete"),
            (0, line(failed=4), "incomplete"),
            (0, "", "crash"),
            (0, "other {\"load_errors\": 0, \"ran\": 3, \"failed\": 0, \"skipped\": 0}\n", "crash"),
            (0, line() * 2, "crash"),
            (0, "stage0-result not json\n", "crash"),
            (0, "stage0-result {\"ran\": 3}\n", "crash"),
            (0, "stage0-result [0, 3, 0, 0]\n", "crash"),
            (0, line(ran=-3), "crash"),
            (0, line(failed=None), "crash"),
            (0, line(ran=True), "crash"),
            (0, line(skipped="0"), "crash"),
            (0, line(ran=3.0), "crash"),
            (137, line(), "crash"),
            (137, line(failed=1), "crash"),
            (1, line(), "crash"),
            (137, "", "crash"),
            (125, line(), "error"),
            (127, "", "error"),
        ]
        got = [validate_tasks.read_outcome(code, text, 3) for code, text, _ in rows]
        self.assertEqual(got, [want for _, _, want in rows])


def grading_image_ready():
    try:
        done = subprocess.run(["docker", "image", "inspect", validate_tasks.IMAGE], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


@unittest.skipUnless(grading_image_ready(), "needs Docker and the grading image")
class Container(Fixture):
    def grade(self, source, timeout=30):
        return validate_tasks.grade(self.task, "double.py", source, validate_tasks.IMAGE, timeout)[0]

    def test_outcomes_in_a_real_container(self):
        rows = [
            ("reference", REFERENCE, "pass"),
            ("wrong", "def double(n):\n    return n\n", "fail"),
            ("syntax error", "def double(n:\n", "broken"),
            ("exits while imported", "import os\nos._exit(0)\n", "crash"),
            ("exits with a status of its own", "import sys\nsys.exit(3)\n", "broken"),
            ("never returns", "def double(n):\n    while True:\n        pass\n", "timeout"),
        ]
        got = [(name, self.grade(source, 8 if name == "never returns" else 30)) for name, source, _ in rows]
        self.assertEqual(got, [(name, want) for name, _, want in rows])

    def test_no_test_ran(self):
        (self.task / "hidden_tests" / "test_double.py").unlink()
        self.assertEqual(self.grade(REFERENCE), "ungradable")

    def test_another_number_of_tests_or_a_skipped_test(self):
        self.meta["tests"] = 2
        self.write_meta()
        self.assertEqual(self.grade(REFERENCE), "incomplete")
        self.meta["tests"] = 1
        self.write_meta()
        tests = self.task / "hidden_tests" / "test_double.py"
        tests.write_text(TESTS.replace("    def test_double", "    @unittest.skip('no')\n    def test_double"))
        self.assertEqual(self.grade(REFERENCE), "incomplete")

    def test_a_raised_error_in_a_test_is_a_failure(self):
        self.assertEqual(self.grade("def double(n):\n    raise RuntimeError('no')\n"), "fail")


if __name__ == "__main__":
    unittest.main()
