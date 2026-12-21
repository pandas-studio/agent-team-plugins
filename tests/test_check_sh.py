"""scripts/check.sh refuses an argument that is not one of its parts."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parent.parent
CHECK = ROOT / "scripts" / "check.sh"


class CheckShArgumentTests(unittest.TestCase):
    def run_check(self, *args):
        """Run check.sh with stubs that end it at its first command.

        check.sh runs this file, so a regression that let a bad argument
        through would otherwise run the suites, and this test again. The
        stubs come first on PATH: python3 is the first command check.sh runs
        after it has accepted its arguments, find the first one after that.
        """
        with tempfile.TemporaryDirectory(prefix="check sh ") as tmp:
            marker = Path(tmp) / "ran"
            for name in ("python3", "find"):
                stub = Path(tmp) / name
                stub.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexit 97\n")
                stub.chmod(0o755)
            env = os.environ | {"PATH": tmp + os.pathsep + os.environ["PATH"]}
            result = process_group.run(
                ["bash", str(CHECK), *args],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
            return result, marker.exists()

    def test_unknown_part_and_extra_argument_exit_2_before_any_check(self):
        for args in (("bogus",), ("tests", "smoke"), ("",), ("--help",), ("all", "all")):
            with self.subTest(args=args):
                result, ran = self.run_check(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(
                    result.stderr, "usage: scripts/check.sh [all|tests|tests-dev|tests-debate|smoke|rest]\n"
                )
                self.assertEqual(result.stdout, "")
                self.assertFalse(ran, "a check ran after a refused argument")

    def test_each_part_is_accepted(self):
        # The stub python3 ends the run at the preflight with its own code, so
        # 97 and the marker mean the argument was accepted and nothing else ran.
        for args in ((), ("all",), ("tests",), ("tests-dev",), ("tests-debate",), ("smoke",), ("rest",)):
            with self.subTest(args=args):
                result, ran = self.run_check(*args)
                self.assertEqual(result.returncode, 97, result.stderr)
                self.assertNotIn("usage:", result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertTrue(ran, "the preflight did not run")


class CheckShTestPartsTests(unittest.TestCase):
    def test_each_unittest_part_runs_its_own_half(self):
        # A python3 stub logs its arguments and succeeds, so only the
        # preflight and the part's own section run.
        with tempfile.TemporaryDirectory(prefix="check sh parts ") as tmp:
            log = Path(tmp) / "argv"
            stub = Path(tmp) / "python3"
            stub.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {shlex.quote(str(log))}\n')
            stub.chmod(0o755)
            env = os.environ | {"PATH": tmp + os.pathsep + os.environ["PATH"]}
            for part, half in (("tests", "other"), ("tests-dev", "dev"), ("tests-debate", "debate")):
                with self.subTest(part=part):
                    log.write_text("")
                    result = process_group.run(["bash", str(CHECK), part], cwd=ROOT, env=env,
                                               capture_output=True, text=True, timeout=30,
                                               stdin=subprocess.DEVNULL, check=False)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    calls = log.read_text().splitlines()
                    self.assertEqual(calls[1:], [f"-m root_tests {half} {ROOT}/tests"])


ROOT_TESTS = ROOT / "scripts" / "root_tests.py"


class RootTestsPartTests(unittest.TestCase):
    """scripts/root_tests.py splits tests/test_*.py into `dev`, `debate` and `other` (#345, #373)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="root tests ")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "tests"
        self.dir.mkdir()
        self.ran = Path(tmp.name) / "ran"
        self.ran.mkdir()
        self.dev = self.listed_modules("DEV_MODULES")
        self.debate = self.listed_modules("DEBATE_MODULES")
        for name in [*self.dev, *self.debate, "test_other_a", "test_other_b"]:
            self.module(name)

    def listed_modules(self, name):
        result = process_group.run(
            [sys.executable, "-c",
             "import runpy, sys; print('\\n'.join(sorted(runpy.run_path(sys.argv[1])[sys.argv[2]])))",
             str(ROOT_TESTS), name],
            capture_output=True, text=True, timeout=30, check=True)
        names = result.stdout.split()
        self.assertTrue(names)
        return names

    def module(self, name, body=None):
        marker = self.ran / name
        (self.dir / f"{name}.py").write_text(body or (
            "import pathlib, unittest\n"
            "class T(unittest.TestCase):\n"
            f"    def test_ran(self): pathlib.Path({str(marker)!r}).touch()\n"))

    def run_part(self, *args, cwd=None, env=None, pythonpath=""):
        # As check.sh starts it: -m, with scripts/ first on PYTHONPATH.
        paths = [str(ROOT / "scripts")] + ([pythonpath] if pythonpath else [])
        env = os.environ | (env or {}) | {"PYTHONPATH": os.pathsep.join(paths)}
        return process_group.run([sys.executable, "-m", "root_tests", *args], capture_output=True,
                                 text=True, timeout=60, stdin=subprocess.DEVNULL, check=False,
                                 cwd=cwd, env=env)

    def ran_modules(self):
        return sorted(path.name for path in self.ran.iterdir())

    def test_the_parts_split_every_module_between_them(self):
        for part, expected in (("dev", sorted(self.dev)), ("debate", sorted(self.debate)),
                               ("other", ["test_other_a", "test_other_b"])):
            with self.subTest(part=part):
                for path in self.ran.iterdir():
                    path.unlink()
                result = self.run_part(part, str(self.dir))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.ran_modules(), expected)
                # unittest says "Ran 1 test" for one.
                self.assertRegex(result.stderr, r"\bRan %d tests? in " % len(expected))

    def test_every_listed_module_exists_in_tests(self):
        # The real directory: a renamed module must not silently leave the split.
        listed = set(self.dev) | set(self.debate)
        present = {path.stem for path in (ROOT / "tests").glob("test_*.py")}
        self.assertEqual(listed - present, set())
        self.assertEqual(set(self.dev) & set(self.debate), set())

    def test_a_listed_module_that_is_gone_is_refused(self):
        for gone in (self.dev[0], self.debate[0]):
            (self.dir / f"{gone}.py").unlink()
            for part in ("dev", "debate", "other"):
                with self.subTest(gone=gone, part=part):
                    result = self.run_part(part, str(self.dir))
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(gone, result.stderr)
                    self.assertEqual(self.ran_modules(), [])
            self.module(gone)

    def test_load_tests_is_honoured_and_a_broken_module_fails(self):
        self.module("test_other_b", "import unittest\n"
                                    "def load_tests(loader, tests, pattern):\n"
                                    "    return unittest.TestSuite()\n"
                                    "class T(unittest.TestCase):\n"
                                    "    def test_never(self): raise AssertionError\n")
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ran_modules(), ["test_other_a"])
        self.module("test_other_b", "import no_such_module_345\n")
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no_such_module_345", result.stderr)

    def test_a_nested_package_module_runs_in_other(self):
        # Discovery recurses into packages; a filename found only there still runs.
        package = self.dir / "subpkg"
        package.mkdir()
        (package / "__init__.py").write_text("")
        marker = self.ran / "subpkg.test_nested_345"
        (package / "test_nested_345.py").write_text(
            "import pathlib, unittest\n"
            "class T(unittest.TestCase):\n"
            f"    def test_ran(self): pathlib.Path({str(marker)!r}).touch()\n")
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ran_modules(), ["subpkg.test_nested_345", "test_other_a", "test_other_b"])
        for path in self.ran.iterdir():
            path.unlink()
        result = self.run_part("dev", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ran_modules(), sorted(self.dev))

    def test_a_dev_module_that_fails_to_import_fails_dev_only(self):
        self.module(self.dev[0], "import no_such_module_345\n")
        result = self.run_part("dev", str(self.dir))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("no_such_module_345", result.stderr)
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("no_such_module_345", result.stderr)

    def test_the_working_directory_is_first_on_the_import_path(self):
        # As under `python3 -m unittest discover`, not scripts/ (#345 R2).
        top = self.dir.parent
        (top / "cwd_pkg_345").mkdir()
        (top / "cwd_pkg_345" / "__init__.py").write_text("")
        self.module("test_other_b", "import unittest\n"
                                    "import cwd_pkg_345\n"
                                    "class T(unittest.TestCase):\n"
                                    "    def test_x(self): pass\n")
        # An empty PYTHONSAFEPATH turns safe-path mode off, whatever the caller set.
        result = self.run_part("other", str(self.dir), cwd=top, env={"PYTHONSAFEPATH": ""})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 2 tests", result.stderr)

    def test_what_a_load_tests_discovers_stays_with_its_module(self):
        # Only the outermost discovery is split (#345 R3).
        support = self.ran / "support_345"
        (self.dir / "support_345.py").write_text(
            "import pathlib, unittest\n"
            "class T(unittest.TestCase):\n"
            f"    def test_ran(self): pathlib.Path({str(support)!r}).touch()\n")
        self.module(self.dev[0], "import os, unittest\n"
                                 "def load_tests(loader, tests, pattern):\n"
                                 "    tests.addTests(loader.discover(os.path.dirname(__file__),\n"
                                 "                                   pattern='support_345.py'))\n"
                                 "    return tests\n")
        result = self.run_part("dev", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("support_345", self.ran_modules())
        for path in self.ran.iterdir():
            path.unlink()
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ran_modules(), ["test_other_a", "test_other_b"])

    def test_safe_path_mode_keeps_pythonpath_and_leaves_out_the_working_directory(self):
        # PYTHONSAFEPATH: as under `python3 -m unittest`, the working directory
        # is not importable and every PYTHONPATH entry stays (#345 R3).
        top = self.dir.parent
        extra = top / "extra"
        (extra / "extra_pkg_345").mkdir(parents=True)
        (extra / "extra_pkg_345" / "__init__.py").write_text("")
        (top / "cwd_pkg_345").mkdir()
        (top / "cwd_pkg_345" / "__init__.py").write_text("")
        self.module("test_other_b", "import unittest\n"
                                    "import extra_pkg_345\n"
                                    "class T(unittest.TestCase):\n"
                                    "    def test_cwd(self):\n"
                                    "        with self.assertRaises(ImportError):\n"
                                    "            import cwd_pkg_345\n")
        result = self.run_part("other", str(self.dir), cwd=top, pythonpath=str(extra),
                               env={"PYTHONSAFEPATH": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ran 2 tests", result.stderr)

    def test_no_test_in_the_part_exits_5_like_unittest(self):
        for name in ("test_other_a", "test_other_b"):
            (self.dir / f"{name}.py").unlink()
        result = self.run_part("other", str(self.dir))
        self.assertEqual(result.returncode, 5, result.stderr)

    def test_a_bad_argument_is_refused(self):
        for args in ((), ("tests",), ("dev", str(self.dir), "extra")):
            with self.subTest(args=args):
                result = self.run_part(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, "usage: PYTHONPATH=scripts python3 -m root_tests dev|debate|other [TESTS_DIR]\n")
                self.assertEqual(self.ran_modules(), [])


if __name__ == "__main__":
    unittest.main()
