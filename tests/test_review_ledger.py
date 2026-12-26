"""Exercise review-ledger.sh end to end, and its publish unit directly.

No model is called: summaries are fixtures, except where the real
ask-reviewer.sh is driven with the recording stub of test_dev_trio_hosts.
"""

import contextlib
import errno
import importlib.util
import io
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import git_isolation
import test_dev_trio_hosts as hosts

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "dev-trio"
SHIM = PLUGIN / "bin" / "review-ledger.sh"
MODULE = PLUGIN / "lib" / "review_ledger.py"

_spec = importlib.util.spec_from_file_location("review_ledger", MODULE)
LEDGER = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(LEDGER)

STEM = "reviewer-20261128-170455-4242"

# Spelled here, not read from the module under test: O_SEARCH in macOS's
# <sys/fcntl.h> is O_EXEC (0x40000000) | O_DIRECTORY (0x00100000).
DARWIN_O_SEARCH = 0x40100000
O_EXEC_BIT = 0x40000000

# What a python3 selects to open a directory with search permission only (its
# own constant, else Darwin's value on macOS), and what the kernel answers when
# it opens argv[1] (mode 0300) and argv[2] (a link to a directory) with it.
SEARCH_PROBE = (
    "import errno, json, os, platform, sys\n"
    "native = getattr(os, 'O_SEARCH', 0) or getattr(os, 'O_PATH', 0)\n"
    "darwin = sys.platform == 'darwin'\n"
    "selected = 'native' if native else 'guessed' if darwin else 'none'\n"
    "flag = native or (%d if darwin else 0)\n"
    "def outcome(path):\n"
    "    if not flag:\n"
    "        return 'no-flag'\n"
    "    try:\n"
    "        os.close(os.open(path, flag | os.O_DIRECTORY | os.O_NOFOLLOW))\n"
    "    except OSError as exc:\n"
    "        return errno.errorcode.get(exc.errno, str(exc.errno))\n"
    "    return 'ok'\n"
    "print(json.dumps({'macos': platform.mac_ver()[0], 'kernel': os.uname().release,\n"
    "                  'python': sys.version.split()[0], 'executable': sys.executable,\n"
    "                  'O_SEARCH': hasattr(os, 'O_SEARCH'), 'O_PATH': hasattr(os, 'O_PATH'),\n"
    "                  'selected': selected, 'search_only': outcome(sys.argv[1]),\n"
    "                  'symlink': outcome(sys.argv[2])}))\n" % DARWIN_O_SEARCH)


# `before` for LedgerCase.child and search_probe: the module loads in a Python
# with neither constant, as python.org's macOS 3.12.10 is.
NO_SEARCH_FLAG = (
    "import os\n"
    "for name in ('O_SEARCH', 'O_PATH'):\n"
    "    if hasattr(os, name):\n"
    "        delattr(os, name)\n")


def search_probe(python3, env, search_only, link, before=""):
    answer = process_group.run([python3, "-I", "-c", before + SEARCH_PROBE, str(search_only),
                                str(link)], env=env, capture_output=True, text=True, timeout=60)
    if answer.returncode != 0:
        raise AssertionError("the search probe failed: %s" % answer.stderr)
    return json.loads(answer.stdout)


# The flags each open of a directory is expected to carry.
GUESSED_FLAGS = DARWIN_O_SEARCH | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

# A patch for LedgerCase.child, applied last: every open of a directory goes
# into $OPEN_LOG as one JSON line, with what it answered.
OPEN_LOG = (
    "import json\n"
    "logged_open = os.open\n"
    "def logging_open(path, flags, *a, dir_fd=None, **k):\n"
    "    entry = {'name': os.fsdecode(path), 'flags': flags, 'dir_fd': dir_fd}\n"
    "    try:\n"
    "        fd = logged_open(path, flags, *a, dir_fd=dir_fd, **k)\n"
    "    except OSError as exc:\n"
    "        entry['outcome'] = errno.errorcode.get(exc.errno, str(exc.errno))\n"
    "        raise\n"
    "    else:\n"
    "        entry['outcome'], entry['fd'] = 'ok', fd\n"
    "        return fd\n"
    "    finally:\n"
    "        if flags & os.O_DIRECTORY:\n"
    "            with open(os.environ['OPEN_LOG'], 'a') as log:\n"
    "                log.write(json.dumps(entry) + '\\n')\n"
    "os.open = logging_open\n")


def failing_open(code, when):
    """A patch: os.open raises code for a call whose flags hold any bit of when."""
    return ("failed_open = os.open\n"
            "def failing_open(path, flags, *a, **k):\n"
            "    if flags & %d:\n"
            "        raise OSError(%d, os.strerror(%d))\n"
            "    return failed_open(path, flags, *a, **k)\n"
            "os.open = failing_open\n" % (when, code, code))


def load_tests(loader, tests, pattern):
    """scripts/check.sh runs these in its `rest` part and sets this variable
    for the discovery in `tests`: on a macOS runner they take minutes (#339)."""
    if os.environ.get("CHECK_SH_LEDGER_TESTS") == "elsewhere":
        return unittest.TestSuite()
    return tests

# Version 1, as literals: nothing here is computed by the code under test.
FIXED_INPUTS = {
    "thread": "fixed", "round": 2,
    "source": {"run_stem": "reviewer-20260102-030405-77",
               "result_path": "/logs/팀/reviewer-20260102-030405-77.review.json",
               "result_sha256":
                   "310c7b54f68a56b538ba881ec944968a955c45d45d5e58663ef783a4b33ac2e4"}}
FIXED_INPUTS_BYTES = (
    b'{"round":2,"source":{"result_path":"/logs/\\ud300/reviewer-20260102-030405-77.review.json'
    b'","result_sha256":"310c7b54f68a56b538ba881ec944968a955c45d45d5e58663ef783a4b33ac2e4","ru'
    b'n_stem":"reviewer-20260102-030405-77"},"thread":"fixed"}')
FIXED_INPUTS_SHA = "086eaf664b7ca8272bf1ff3beefbdd6d122783126ca90534fe27e82bf5f71e72"
FIXED_RECORD_ID = "reviewer-20260102-030405-77.086eaf664b7c"
FIXED_RECORD_FILE = (
    b'{"exit_status":0,"inputs":{"round":2,"source":{"result_path":"/logs/\\ud300/reviewer-2026'
    b'0102-030405-77.review.json","result_sha256":"310c7b54f68a56b538ba881ec944968a955c45d45d5'
    b'e58663ef783a4b33ac2e4","run_stem":"reviewer-20260102-030405-77"},"thread":"fixed"},"inpu'
    b'ts_sha256":"086eaf664b7ca8272bf1ff3beefbdd6d122783126ca90534fe27e82bf5f71e72","model":"c'
    b'odex","paths":{"final":"/logs/\\ud300/reviewer-20260102-030405-77.final.md","log":"/logs/'
    b'\\ud300/reviewer-20260102-030405-77.log","result":"/logs/\\ud300/reviewer-20260102-030405-'
    b'77.review.json"},"record_id":"reviewer-20260102-030405-77.086eaf664b7c","recorded_at":"2'
    b'026-11-28T20:00:00+09:00","result":{"error":null,"exit_code":0,"findings":{"blocker":["-'
    b' a.py:1 \\u2014 \\uae68\\uc9d0"],"major":null,"minor":[]},"invocation_rc":0,"profile":"defa'
    b'ult","schema_version":1,"status":"ok","verdict":"NEEDS-FIX","verdict_line":"NEEDS-FIX '
    b'\\u2014 \\uace0\\uc815"},"schema_version":1,"self_sha256":"aa1e6ae204b647564b60dc8fc5dc092c'
    b'd4bf146b0d6ae085d0f8f224d8a81911"}\n')


def result_doc(status="ok", verdict="SHIP", exit_code=None, findings=None, **extra):
    """A review result as the wrapper publishes it."""
    if status == "ok":
        doc = {"schema_version": 1, "profile": "default", "status": "ok", "invocation_rc": 0,
               "exit_code": 0, "error": None, "verdict": verdict,
               "verdict_line": verdict + " — fixture",
               "findings": {"blocker": [], "major": [], "minor": []}}
    else:
        code = 3 if exit_code is None else exit_code
        doc = {"schema_version": 1, "profile": "default", "status": status,
               "invocation_rc": code if status == "invocation-failed" else 0,
               "exit_code": code, "error": "fixture failure", "verdict": None,
               "verdict_line": None,
               "findings": {"blocker": None, "major": None, "minor": None}}
        if status == "permission-denied":
            doc.update(denied=[], conversation_ids=[])
    if findings is not None:
        doc["findings"] = findings
    doc.update(extra)
    return doc


def summary_doc(result=None, stem=STEM, log_root="/var/log/fixture", model="codex", **extra):
    """The document `ask-reviewer.sh --summary` prints for that result."""
    result = result_doc() if result is None else result
    doc = {"summary_version": 1, "exit_code": result["exit_code"], "model": model,
           "paths": {"log": "%s/%s.log" % (log_root, stem),
                     "final": "%s/%s.final.md" % (log_root, stem),
                     "result": "%s/%s.review.json" % (log_root, stem)},
           "result": result, "final_text": None, "final_truncated": False, "error": None}
    doc.update(extra)
    return doc


class LedgerCase(unittest.TestCase):
    def ascii_env(self):
        """An environment whose python3 starts without UTF-8 mode in the C locale.

        The wrapper passes -I, which ignores PYTHONUTF8, so a shim gives the option."""
        shim = self.root / "ascii python"
        shim.mkdir()
        python3 = shim / "python3"
        python3.write_text(f"#!/bin/bash\nexec {shlex.quote(sys.executable)} -X utf8=0 \"$@\"\n")
        python3.chmod(0o755)
        env = dict(self.env, LC_ALL="C", LANG="C", PATH=f"{shim}{os.pathsep}{self.env['PATH']}")
        probe = process_group.run(["python3", "-I", "-c", "import sys; print(sys.stdout.encoding)"],
                                  env=env, text=True, capture_output=True, timeout=30)
        self.assertIn(probe.stdout.strip().lower(), ("ascii", "us-ascii", "ansi_x3.4-1968"))
        return env

    def setUp(self):
        git_isolation.isolate(self)
        # The ledger refuses a group- or other-writable ancestor, and fixtures
        # create their directories with the process umask: under a umask of
        # 002 (an ordinary Ubuntu user) they would build the very ancestor
        # the ledger refuses (#364).
        self.addCleanup(os.umask, os.umask(0o022))
        temporary = tempfile.TemporaryDirectory(prefix="review ledger ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.ledger = self.root / "the ledger"
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("DEV_TRIO_", "AGENT_TEAM", "GIT_", "MANIFEST_"))}
        self.env.update(git_isolation.ENV)
        self.counter = 0

    def run_ledger(self, *args, cwd=None, env=None, prefix=()):
        return process_group.run([*prefix, str(SHIM), *args], cwd=cwd or self.root,
                                 env=self.env if env is None else env, capture_output=True,
                                 text=True, timeout=60)

    def cmd(self, command, *args, **kwargs):
        # Right after the command: recall ends its options with "--".
        return self.run_ledger(command, "--ledger-dir", str(self.ledger), *args, **kwargs)

    def open(self, thread="gate", *args):
        result = self.cmd("open", thread, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.ledger / thread

    def summary_file(self, doc, raw=None):
        self.counter += 1
        path = self.root / ("summary %d.json" % self.counter)
        if raw is None:
            raw = json.dumps(doc)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        path.write_bytes(raw)
        return path

    def record(self, doc=None, thread="gate", round_number=1, status=None, raw=None, **kwargs):
        doc = summary_doc() if doc is None and raw is None else doc
        if status is None:
            status = 0 if doc is None else doc["exit_code"]
        return self.cmd("record", "--thread", thread, "--round", str(round_number),
                        "--summary", str(self.summary_file(doc, raw)),
                        "--exit-status", str(status), **kwargs)

    def recorded(self, doc=None, **kwargs):
        result = self.record(doc, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()[0]

    def record_files(self, thread="gate"):
        return sorted(path.name for path in (self.ledger / thread).glob("*.record.json"))

    def rows(self, result):
        return [line.split("\t") for line in result.stdout.splitlines()]

    def finding_summary(self, text, stem=STEM, severity="major"):
        findings = {"blocker": [], "major": [], "minor": []}
        findings[severity] = [text]
        return summary_doc(result_doc(verdict="NEEDS-FIX", findings=findings), stem=stem)


    def child_command(self, patch, *args, before=""):
        """One ledger command in a Python process whose os is patched first:
        `before` runs before the module is loaded, `patch` after."""
        script = (
            "import importlib.util, errno, os, sys, time\n"
            + before +
            "spec = importlib.util.spec_from_file_location('review_ledger', sys.argv[1])\n"
            "ledger = importlib.util.module_from_spec(spec); spec.loader.exec_module(ledger)\n"
            + patch +
            "sys.exit(ledger.main(sys.argv[2:]))\n")
        return [sys.executable, "-c", script, str(MODULE), *args, "--ledger-dir", str(self.ledger)]

    def child(self, patch, *args, before=""):
        return process_group.run(self.child_command(patch, *args, before=before), cwd=self.root,
                                 env=self.env, capture_output=True, text=True, timeout=60)

    def probe_link(self):
        target = self.root / "probe target"
        target.mkdir(mode=0o700)
        link = self.root / "probe link"
        link.symlink_to(target, target_is_directory=True)
        return link

    def assert_search_only_result(self, result, parent, facts, outcome=None):
        """What `open` under a search-only parent gives when its first open of
        the parent answered outcome (the probe's, unless given)."""
        outcome = facts["search_only"] if outcome is None else outcome
        if outcome == "ok":
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(stat.S_IMODE(os.lstat(self.ledger).st_mode), 0o700)
            return
        if outcome == "EINVAL" and facts["selected"] != "guessed":
            # Only Darwin's guessed value is retried with read permission.
            rc, said = 1, "cannot open the directory %s: %s" % (parent,
                                                                os.strerror(errno.EINVAL))
        elif outcome in ("EACCES", "EINVAL", "no-flag"):
            rc, said = 2, "the ledger directory was refused: %s: %s" % (
                parent, os.strerror(errno.EACCES))
        else:
            self.fail("unexpected answer to a search-only open: %s" % json.dumps(facts))
        self.assertEqual(result.returncode, rc, result.stderr)
        self.assertIn(said, result.stderr)
        parent.chmod(0o700)
        self.assertEqual(list(parent.iterdir()), [])

    def record_args(self):
        return ("record", "--thread", "gate", "--round", "1", "--summary",
                str(self.summary_file(summary_doc())), "--exit-status", "0")

    def run_main(self, *args):
        """The module's main() in this process, for tests that patch it."""
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = LEDGER.main(list(args))
        return code, out.getvalue(), err.getvalue()


class RecordTests(LedgerCase):
    def test_the_real_wrappers_summary_is_recorded(self):
        wrapper = hosts.HostTests("test_native_windows_shells_are_refused_with_wsl_hint")
        self.addCleanup(wrapper.doCleanups)
        wrapper.setUp()
        parent = self.root / "parent manifest.json"
        parent.write_text('{"roles": [], "inputs": []}')
        runs = (("SHIP", {}),
                ("parse-failed", {"STUB_RESPONSE": "Just prose, with no Verdict heading."}),
                ("invocation-failed", {"STUB_RC": "137"}),
                ("SHIP", {"MANIFEST_PARENT_TMP": str(parent)}))
        self.open()
        result_dir = None
        for number, (expected, env) in enumerate(runs, 1):
            with self.subTest(expected=expected, env=sorted(env)):
                call = wrapper.run_cli("ask-reviewer.sh", "--summary", "fixture review", **env)
                self.assertEqual(call.stdout.count("\n"), 1, call.stderr)
                summary = json.loads(call.stdout)
                # The member the wrapper adds after the ones `record` reads
                # does not keep a summary from being recorded.
                self.assertEqual(summary["independence"], {
                    "basis": "pm-host", "model_family": "codex", "independent": True})
                result_dir = Path(summary["paths"]["result"]).parent
                published = json.loads(Path(summary["paths"]["result"]).read_text())
                recorded = self.cmd(
                    "record", "--thread", "gate", "--round", str(number), "--summary",
                    str(self.summary_file(None, raw=call.stdout)),
                    "--exit-status", str(call.returncode))
                self.assertEqual(recorded.returncode, 0, recorded.stderr)
                record_id = recorded.stdout.splitlines()[0]
                shown = json.loads(self.cmd("show", "--thread", "gate",
                                            "--record", record_id).stdout)
                self.assertEqual(shown["record"]["result"], published)
                self.assertEqual(shown["record"]["exit_status"], call.returncode)
                row = [row for row in self.rows(self.cmd("show", "--thread", "gate"))
                       if row[1] == record_id][0]
                self.assertEqual(row[3], expected)
        self.assertIsNotNone(result_dir, "no run printed a summary")
        nested = list(result_dir.glob("*.manifest.json"))
        self.assertEqual(len(nested), 3, "the nested run must not have written a manifest")

    def test_summaries_the_checks_refuse(self):
        self.open()
        good = summary_doc()

        def changed(**members):
            doc = json.loads(json.dumps(good))
            doc.update(members)
            return doc

        def with_result(**members):
            doc = json.loads(json.dumps(good))
            doc["result"].update(members)
            return doc

        def with_path(value):
            doc = json.loads(json.dumps(good))
            doc["paths"]["result"] = value
            return doc

        cases = {
            "not JSON": "{not json",
            "two documents": json.dumps(good) + "\n" + json.dumps(good) + "\n",
            "stderr sharing the file": "[ask-reviewer] running\n" + json.dumps(good) + "\n",
            "an array": json.dumps([good]),
            "NaN": json.dumps(good).replace('"exit_code": 0', '"exit_code": NaN', 1),
            "summary_version 2": json.dumps(changed(summary_version=2)),
            "error set": json.dumps(changed(error="result-write-failed: parse result")),
            "result-write-failed": json.dumps(changed(
                result=None, error="result-write-failed: publish result")),
            "summary-unavailable": '{"summary_version":1,"exit_code":0,"result":null,'
                                   '"final_text":null,"error":"summary-unavailable"}',
            "model missing": json.dumps({k: v for k, v in good.items() if k != "model"}),
            "model empty": json.dumps(changed(model="")),
            "no error member": json.dumps({k: v for k, v in good.items() if k != "error"}),
            "relative result path": json.dumps(with_path("log/%s.review.json" % STEM)),
            "result path with another suffix": json.dumps(with_path("/log/%s.json" % STEM)),
            "stem outside the pattern": json.dumps(with_path("/log/-x.review.json")),
            "exit_code true": json.dumps(changed(exit_code=True)),
            "exit_code 0.0": json.dumps(changed(exit_code=0.0)),
            "exit_code a string": json.dumps(changed(exit_code="0")),
            "ok with a nonzero exit_code": json.dumps(with_result(exit_code=3)),
            "a severity that is a string": json.dumps(with_result(
                findings={"blocker": "none", "major": [], "minor": []})),
            "exit_code that is not the result's": json.dumps(
                summary_doc(result_doc("parse-failed"), exit_code=0)),
        }
        for label, raw in cases.items():
            with self.subTest(label):
                result = self.record(None, raw=raw, status=0)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertEqual(self.record_files(), [])
        for label in ("result-write-failed", "summary-unavailable"):
            with self.subTest(message=label):
                result = self.record(None, raw=cases[label], status=0)
                self.assertIn(label, result.stderr)
        # true == 1 in Python: every number in this summary "agrees" with status 1.
        truthy = summary_doc(result_doc("invocation-failed", exit_code=1), exit_code=True)
        result = self.record(truthy, status=1)
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(self.record_files(), [])

    def test_the_calls_exit_status_must_equal_the_summarys(self):
        self.open()
        path = str(self.summary_file(summary_doc()))
        for bad in ((), ("--exit-status", "-1"), ("--exit-status", "256"),
                    ("--exit-status", "zero"), ("--exit-status", "1_0")):
            with self.subTest(bad=bad):
                result = self.cmd("record", "--thread", "gate", "--round", "1",
                                  "--summary", path, *bad)
                self.assertEqual(result.returncode, 2, result.stderr)
        for doc, status, said in ((summary_doc(result_doc("parse-failed")), 0, "3"),
                                  (summary_doc(), 143, "0")):
            with self.subTest(status=status):
                result = self.record(doc, status=status)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("exited %d" % status, result.stderr)
                self.assertIn("says %s" % said, result.stderr)
        self.assertEqual(self.record_files(), [])

    def test_failed_attempts_are_kept_and_carry_no_findings(self):
        self.open()
        docs = (summary_doc(result_doc("parse-failed"), stem="reviewer-a-1"),
                summary_doc(result_doc("invocation-failed", exit_code=137), stem="reviewer-a-2"),
                summary_doc(result_doc("permission-denied"), stem="reviewer-a-3"),
                summary_doc(result_doc("parse-failed", findings={
                    "blocker": None, "major": ["stray text in a failed result"],
                    "minor": None}), stem="reviewer-a-4"))
        for doc in docs:
            self.recorded(doc)
        rows = self.rows(self.cmd("show", "--thread", "gate"))[1:]
        self.assertEqual([row[3] for row in rows],
                         ["parse-failed", "invocation-failed", "permission-denied",
                          "parse-failed"])
        self.assertEqual([row[4:7] for row in rows], [["-", "-", "-"]] * 4)
        recall = self.cmd("recall", "--", "stray text")
        self.assertEqual(recall.returncode, 0, recall.stderr)
        self.assertEqual(len(recall.stdout.splitlines()), 1)
        self.assertIn("findings matched 0, records searched 0", recall.stdout)
        self.assertIn("skipped failed attempts 4", recall.stdout)

    def test_a_summary_that_is_not_a_small_regular_file_is_refused_at_once(self):
        self.open()
        fifo = self.root / "fifo.json"
        os.mkfifo(fifo)
        big = self.root / "big.json"
        big.write_bytes(b" " * (1024 * 1024) + json.dumps(summary_doc()).encode())
        for label, path in (("fifo", fifo), ("directory", self.root), ("too long", big),
                            ("missing", self.root / "no such file")):
            with self.subTest(label):
                result = self.cmd("record", "--thread", "gate", "--round", "1",
                                  "--summary", str(path), "--exit-status", "0")
                self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(self.record_files(), [])
        # Under 1 MiB as a summary, over it as a record: non-ASCII text is escaped.
        wide = self.finding_summary("가" * 200000)
        self.assertLess(len(json.dumps(wide, ensure_ascii=False).encode()), 1024 * 1024)
        result = self.record(None, raw=json.dumps(wide, ensure_ascii=False))
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertIn("1 MiB", result.stderr)
        self.assertEqual(self.record_files(), [])
        self.assertEqual([p.name for p in (self.ledger / "gate").iterdir()], ["thread.json"])
        link = self.root / "link to a summary"
        link.symlink_to(self.summary_file(summary_doc()))
        result = self.cmd("record", "--thread", "gate", "--round", "1",
                          "--summary", str(link), "--exit-status", "0")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_targeted_scan_skips_unrelated_record_bodies(self):
        for number in range(30):
            (self.root / ("%s.record.json" % number)).write_text("{}")
        with mock.patch.object(LEDGER, "load_published") as load:
            LEDGER.files_without_damage(str(self.root), "gate", "absent.000000000000")
        load.assert_not_called()

    def test_a_repeat_is_the_same_record_whatever_the_bytes(self):
        self.open()
        log_root = self.root / "logs"
        log_root.mkdir()
        doc = self.finding_summary("a.py:3 — first")
        doc["paths"] = {key: value.replace("/var/log/fixture", str(log_root))
                        for key, value in doc["paths"].items()}
        first = self.recorded(doc)
        before = (self.ledger / "gate" / (first + ".record.json")).read_bytes()
        shutil.rmtree(log_root)
        reordered = dict(reversed(list(doc.items())))
        reordered["final_text"] = "## Verdict\nNEEDS-FIX — changed since\n"
        again = self.record(None, raw=json.dumps(reordered, indent=3, ensure_ascii=False))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(again.stdout.splitlines()[0], first)
        self.assertIn("already existed", again.stdout)
        self.assertEqual(self.record_files(), [first + ".record.json"])
        self.assertEqual((self.ledger / "gate" / (first + ".record.json")).read_bytes(), before)

    def test_one_stem_under_two_log_roots_is_two_records(self):
        self.open()
        first = self.recorded(summary_doc(log_root="/logs/one"))
        second = self.recorded(summary_doc(log_root="/logs/two"))
        self.assertNotEqual(first, second)
        self.assertEqual(len(self.record_files()), 2)

    def test_version_1_bytes_digests_and_ids_are_fixed(self):
        self.assertEqual(LEDGER.canonical(FIXED_INPUTS).encode("ascii"), FIXED_INPUTS_BYTES)
        self.assertEqual(LEDGER.digest(FIXED_INPUTS), FIXED_INPUTS_SHA)
        stored = json.loads(FIXED_RECORD_FILE)
        self.assertEqual(LEDGER.digest(stored["result"]),
                         FIXED_INPUTS["source"]["result_sha256"])
        self.assertEqual(stored["inputs"], FIXED_INPUTS)
        self.assertEqual(stored["record_id"], FIXED_RECORD_ID)
        thread = self.open("fixed")
        (thread / (FIXED_RECORD_ID + ".record.json")).write_bytes(FIXED_RECORD_FILE)
        os.chmod(thread / (FIXED_RECORD_ID + ".record.json"), 0o600)
        rows = self.rows(self.cmd("show", "--thread", "fixed"))
        self.assertEqual(rows[1][:7], ["2", FIXED_RECORD_ID, "codex", "NEEDS-FIX", "1", "?", "0"])
        repeat = self.record(
            {"summary_version": 1, "exit_code": 0, "model": "codex",
             "paths": stored["paths"], "result": stored["result"], "final_text": None,
             "final_truncated": False, "error": None},
            thread="fixed", round_number=2)
        self.assertEqual(repeat.returncode, 0, repeat.stderr)
        self.assertEqual(repeat.stdout.splitlines()[0], FIXED_RECORD_ID)
        self.assertIn("already existed", repeat.stdout)
        self.assertEqual((thread / (FIXED_RECORD_ID + ".record.json")).read_bytes(),
                         FIXED_RECORD_FILE)

    def test_absent_severities_are_unknown_and_wrong_types_are_damage(self):
        self.open()
        self.recorded(summary_doc(result_doc(findings={}), stem="reviewer-b-1"))
        self.recorded(summary_doc(result_doc(findings={"blocker": []}), stem="reviewer-b-2"))
        rows = self.rows(self.cmd("show", "--thread", "gate"))[1:]
        self.assertEqual([row[4:7] for row in rows], [["?", "?", "?"], ["0", "?", "?"]])
        path = self.ledger / "gate" / self.record_files()[0]
        stored = json.loads(path.read_text())
        stored["inputs"]["round"] = "1"
        del stored["self_sha256"]
        os.chmod(path, 0o600)
        path.write_bytes(LEDGER.file_bytes(LEDGER.sealed(stored)))
        shown = self.cmd("show", "--thread", "gate")
        self.assertEqual(shown.returncode, 3, shown.stderr)
        self.assertIn(["damaged", path.name, "member round is missing or has another type"],
                      self.rows(shown))

    def test_a_title_and_a_reason_have_a_length(self):
        result = self.cmd("open", "gate", "--title", "t" * 1001)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.ledger.exists())
        self.open("gate", "--title", "t" * 1000)
        record_id = self.recorded()
        result = self.cmd("void", "--thread", "gate", "--record", record_id,
                          "--reason", "r" * 1001)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(list((self.ledger / "gate").glob("*.void.json")), [])

    def test_only_open_creates_a_ledger(self):
        missing = self.root / "nowhere"
        summary = str(self.summary_file(summary_doc()))
        bare = self.root / "no ignore file"
        bare.mkdir(mode=0o700)
        for place in (missing, bare):
            before = sorted(self.root.rglob("*"))
            for args in (("record", "--thread", "gate", "--round", "1", "--summary", summary,
                          "--exit-status", "0"),
                         ("void", "--thread", "gate", "--record", STEM + "." + "0" * 12,
                          "--reason", "x")):
                with self.subTest(place=place.name, command=args[0]):
                    result = self.run_ledger(*args, "--ledger-dir", str(place))
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("`open`", result.stderr)
                    self.assertEqual(sorted(self.root.rglob("*")), before)


class PublicationTests(LedgerCase):
    def test_exactly_one_of_several_writers_links_the_name(self):
        directory = self.root / "unit"
        directory.mkdir()
        barrier = threading.Barrier(6)
        real_link = os.link
        outcomes = {}

        def held_link(source, target, **kwargs):
            barrier.wait(timeout=30)
            return real_link(source, target, **kwargs)

        def writer(number):
            outcomes[number] = LEDGER.publish(str(directory), "x.record.json",
                                              ("writer %d\n" % number).encode())

        with mock.patch.object(LEDGER.os, "link", held_link):
            threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        winners = [number for number, created in outcomes.items() if created]
        self.assertEqual(len(outcomes), 6)
        self.assertEqual(len(winners), 1, outcomes)
        self.assertEqual((directory / "x.record.json").read_bytes(),
                         ("writer %d\n" % winners[0]).encode())
        self.assertEqual([p.name for p in directory.iterdir()], ["x.record.json"])

    def test_concurrent_identical_records_make_one_file(self):
        self.open()
        summary = str(self.summary_file(self.finding_summary("a.py:1 — x")))
        command = [str(SHIM), "record", "--thread", "gate", "--round", "1", "--summary",
                   summary, "--exit-status", "0", "--ledger-dir", str(self.ledger)]
        writers = [subprocess.Popen(command, cwd=self.root, env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                   for _ in range(6)]
        outputs = [writer.communicate(timeout=120) for writer in writers]
        self.assertEqual([writer.returncode for writer in writers], [0] * 6, outputs)
        self.assertEqual(len(self.record_files()), 1)
        self.assertEqual(len(set(out.split()[0] for out, _err in outputs)), 1)
        self.assertEqual(sorted(p.name for p in (self.ledger / "gate").iterdir()),
                         sorted(self.record_files() + ["thread.json"]))

    def test_a_reader_sees_nothing_of_a_record_until_its_link(self):
        self.open()
        ready, release = self.root / "at the link", self.root / "go on"
        held = (
            "real_link = os.link\n"
            "def held(source, target, **k):\n"
            "    open(%r, 'w').close()\n"
            "    while not os.path.exists(%r):\n"
            "        time.sleep(0.02)\n"
            "    return real_link(source, target, **k)\n"
            "os.link = held\n" % (str(ready), str(release)))
        writer = subprocess.Popen(self.child_command(held, *self.record_args()), cwd=self.root,
                                  env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)
        try:
            for _ in range(1500):
                if ready.exists() or writer.poll() is not None:
                    break
                time.sleep(0.02)
            self.assertTrue(ready.exists(), "the writer never reached its link")
            before = self.cmd("show", "--thread", "gate")
            recall = self.cmd("recall", "--", "")
        finally:
            release.touch()
            _out, err = writer.communicate(timeout=60)
        self.assertEqual(writer.returncode, 0, err)
        self.assertEqual(before.returncode, 0, before.stderr)
        rows = self.rows(before)
        self.assertEqual([row[0] for row in rows], ["round", "leftover"])
        self.assertTrue(rows[1][1].endswith(".tmp"))
        self.assertEqual(recall.returncode, 0, recall.stderr)
        self.assertIn("records searched 0", recall.stdout)
        after = self.rows(self.cmd("show", "--thread", "gate"))
        self.assertEqual([row[0] for row in after], ["round", "1"])

    def test_a_writer_killed_around_the_link_leaves_a_state_a_repeat_finishes(self):
        self.open()
        args = self.record_args()
        killed = self.child("os.link = lambda *a, **k: os._exit(137)\n", *args)
        self.assertEqual(killed.returncode, 137)
        self.assertEqual(self.record_files(), [])
        leftovers = [row for row in self.rows(self.cmd("show", "--thread", "gate"))
                     if row[0] == "leftover"]
        self.assertEqual(len(leftovers), 1, leftovers)
        self.assertTrue(leftovers[0][1].endswith(".tmp"))
        os.unlink(self.ledger / "gate" / leftovers[0][1])
        killed = self.child("os.unlink = lambda *a, **k: os._exit(137)\n", *args)
        self.assertEqual(killed.returncode, 137)
        shown = self.cmd("show", "--thread", "gate")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        rows = self.rows(shown)
        self.assertEqual([row[0] for row in rows], ["round", "1", "leftover"])
        self.assertTrue(rows[2][1].endswith(".tmp"))
        again = self.cmd(*args)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already existed", again.stdout)

    def test_a_storage_failure_is_exit_1_and_a_repeat_finishes(self):
        self.open()
        args = self.record_args()
        fail_link = (
            "def refuse(*a, **k):\n"
            "    raise OSError(errno.EIO, os.strerror(errno.EIO))\n"
            "os.link = refuse\n")
        fail_write = (
            "real_open, real_write, temporaries = os.open, os.write, set()\n"
            "def opening(path, flags, mode=0o777, **k):\n"
            "    fd = real_open(path, flags, mode, **k)\n"
            "    if str(path).endswith('.tmp'):\n"
            "        temporaries.add(fd)\n"
            "    return fd\n"
            "def writing(fd, data):\n"
            "    if fd in temporaries:\n"
            "        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))\n"
            "    return real_write(fd, data)\n"
            "os.open, os.write = opening, writing\n")
        for patch, operation in ((fail_link, "cannot link"), (fail_write, "cannot write")):
            with self.subTest(operation):
                failed = self.child(patch, *args)
                self.assertEqual(failed.returncode, 1, failed.stderr)
                self.assertIn(operation, failed.stderr)
                self.assertIn(str(self.ledger / "gate"), failed.stderr)
                self.assertEqual([p.name for p in (self.ledger / "gate").iterdir()],
                                 ["thread.json"])
        self.assertEqual(self.cmd(*args).returncode, 0)
        # Once the record is there, a repeat stages nothing: a full disk does
        # not turn the no-op into a failure.
        repeat = self.child(fail_write, *args)
        self.assertEqual(repeat.returncode, 0, repeat.stderr)
        self.assertIn("already existed", repeat.stdout)

    def test_two_inputs_under_one_short_id_are_a_conflict_not_damage(self):
        self.open()
        first = str(self.summary_file(summary_doc()))
        old_umask = os.umask(0o077)
        self.addCleanup(os.umask, old_umask)

        def run(round_number):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = LEDGER.main(["record", "--thread", "gate", "--round", str(round_number),
                                    "--summary", first, "--exit-status", "0",
                                    "--ledger-dir", str(self.ledger)])
            return code, out.getvalue(), err.getvalue()

        with mock.patch.object(LEDGER, "short_id", lambda digest: "0" * 12):
            code, out, err = run(1)
            self.assertEqual(code, 0, err)
            name = STEM + "." + "0" * 12 + ".record.json"
            before = (self.ledger / "gate" / name).read_bytes()
            code, out, err = run(2)
            self.assertEqual(code, 4, err)
            self.assertIn("another record", err)
            self.assertNotIn("damaged", err)
            self.assertEqual((self.ledger / "gate" / name).read_bytes(), before)
            self.assertEqual(self.record_files(), [name])

    def test_what_is_found_at_a_name_is_checked_before_it_is_trusted(self):
        self.open()
        self.open("other")
        doc = summary_doc()
        record_id = self.recorded(doc)
        path = self.ledger / "gate" / (record_id + ".record.json")
        whole = path.read_bytes()
        foreign = self.ledger / "other" / (self.recorded(doc, thread="other") + ".record.json")
        for label, content in (("truncated", whole[:40]), ("another thread's", foreign.read_bytes())):
            with self.subTest(label):
                os.chmod(path, 0o600)
                path.write_bytes(content)
                result = self.record(doc)
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertIn("move it out of the ledger by hand", result.stderr)
                self.assertEqual(path.read_bytes(), content)
        path.write_bytes(whole)
        marker = self.ledger / "gate" / (record_id + ".void.json")
        other_id = self.recorded(summary_doc(stem="reviewer-c-9"))
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", other_id,
                                  "--reason", "wrong round").returncode, 0)
        other_marker = (self.ledger / "gate" / (other_id + ".void.json")).read_bytes()
        for label, content in (("truncated", b'{"schema_version":1,'),
                               ("naming another record", other_marker)):
            with self.subTest(marker=label):
                marker.write_bytes(content)
                result = self.cmd("void", "--thread", "gate", "--record", record_id,
                                  "--reason", "again")
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertEqual(marker.read_bytes(), content)
                shown = self.cmd("show", "--thread", "gate")
                self.assertEqual(shown.returncode, 3)
                damaged = [row[1] for row in self.rows(shown) if row[0] == "damaged"]
                self.assertEqual(damaged, [record_id + ".record.json", record_id + ".void.json"])
                recall = self.cmd("recall", "--", "anything")
                self.assertEqual(recall.returncode, 3)
                self.assertIn(record_id + ".void.json", recall.stderr)
                self.assertIn("skipped damaged 1", recall.stdout)

    def test_modes_do_not_depend_on_the_inherited_umask(self):
        loose = ("bash", "-c", 'umask 0777; exec "$@"', "_")
        result = self.cmd("open", "gate", prefix=loose)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.record(prefix=loose)
        self.assertEqual(result.returncode, 0, result.stderr)
        thread = self.ledger / "gate"
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(thread.stat().st_mode), 0o700)
        for path in [self.ledger / ".gitignore", *thread.iterdir()]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        shown = self.cmd("show", "--thread", "gate", prefix=loose)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(len(shown.stdout.splitlines()), 2)


class DamageTests(LedgerCase):
    def rewrite(self, path, change):
        """Edit a published file by hand, keeping or breaking its digests."""
        stored = json.loads(path.read_text())
        change(stored)
        os.chmod(path, 0o600)
        path.write_text(json.dumps(stored, sort_keys=True, separators=(",", ":")) + "\n")

    def test_a_hand_edit_anywhere_in_a_record_is_damage(self):
        self.open()
        edits = {
            "findings emptied": lambda s: s["result"]["findings"].update(major=[]),
            "model edited": lambda s: s.update(model="another"),
            "inputs edited": lambda s: s["inputs"].update(round=9),
        }
        for number, (label, change) in enumerate(edits.items(), 1):
            with self.subTest(label):
                record_id = self.recorded(self.finding_summary(
                    "a.py:1 — keep me", stem="reviewer-d-%d" % number))
                path = self.ledger / "gate" / (record_id + ".record.json")
                self.rewrite(path, change)
                shown = self.cmd("show", "--thread", "gate")
                self.assertEqual(shown.returncode, 3)
                self.assertIn(path.name, [row[1] for row in self.rows(shown)
                                          if row[0] == "damaged"])
                recall = self.cmd("recall", "--", "keep me")
                self.assertEqual(recall.returncode, 3)
                self.assertIn(path.name, recall.stderr)
                self.assertNotIn(record_id + "\t", recall.stdout)
                path.unlink()

    def test_a_file_that_is_not_where_it_says_is_damage(self):
        a, b = self.open("a"), self.open("b")
        record_id = self.recorded(self.finding_summary("a.py:1 — only in a"), thread="a")
        self.assertEqual(self.cmd("void", "--thread", "a", "--record", record_id,
                                  "--reason", "test").returncode, 0)
        for suffix in (".record.json", ".void.json"):
            shutil.copy2(a / (record_id + suffix), b / (record_id + suffix))
        shown = self.cmd("show", "--thread", "b")
        self.assertEqual(shown.returncode, 3)
        self.assertEqual([row[1] for row in self.rows(shown) if row[0] == "damaged"],
                         [record_id + ".record.json", record_id + ".void.json"])
        self.assertIn("belongs to thread a", shown.stdout)
        recall = self.cmd("recall", "--include-void", "--", "only in a")
        self.assertEqual(recall.returncode, 3)
        self.assertEqual([row[0] for row in self.rows(recall)][:-1], ["a"])
        (b / (record_id + ".void.json")).unlink()
        (b / (record_id + ".record.json")).unlink()
        other = self.recorded(summary_doc(stem="reviewer-e-1"), thread="b")
        renamed = b / ("reviewer-e-2." + "a" * 12 + ".record.json")
        (b / (other + ".record.json")).rename(renamed)
        shown = self.cmd("show", "--thread", "b")
        self.assertEqual(shown.returncode, 3)
        self.assertIn(["damaged", renamed.name, "its name is not the id it states"],
                      self.rows(shown))

    def test_a_scan_of_every_thread_says_what_it_could_not_read(self):
        for name in ("good", "cut", "half"):
            self.open(name)
            self.recorded(self.finding_summary("a.py:1 — needle in " + name,
                                               stem="reviewer-f-" + name), thread=name)
        (self.ledger / "cut" / "thread.json").write_text('{"schema_version":1,')
        (self.ledger / "half" / "thread.json").unlink()
        (self.ledger / "link").symlink_to(self.ledger / "good", target_is_directory=True)
        recall = self.cmd("recall", "--", "needle")
        self.assertEqual(recall.returncode, 3, recall.stderr)
        rows = self.rows(recall)
        self.assertEqual([row[0] for row in rows[:-1]], ["good"])
        self.assertIn("threads searched 1", rows[-1][0])
        self.assertIn("root entries not read 3", rows[-1][0])
        for name in ("cut", "half", "link"):
            self.assertIn("not read: " + name, recall.stderr)
        shown = self.cmd("show")
        self.assertEqual(shown.returncode, 3)
        self.assertEqual(sorted(row[1] for row in self.rows(shown) if row[0] == "unread"),
                         ["cut", "half", "link"])
        for name, reason in (("cut", "damaged"), ("half", "no thread.json")):
            for command in (("show", "--thread", name), ("recall", "--thread", name, "--", "x")):
                result = self.cmd(*command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertIn("Open threads: good", result.stderr)
        self.assertEqual(self.cmd("open", "half").returncode, 0)
        self.assertEqual(self.cmd("open", "cut").returncode, 4)
        (self.ledger / "cut" / "thread.json").unlink()
        self.assertEqual(self.cmd("open", "cut").returncode, 0)
        (self.ledger / "link").unlink()
        (self.ledger / "..gitignore.1.abcd.tmp").write_text("*\n")
        recall = self.cmd("recall", "--", "needle")
        self.assertEqual(recall.returncode, 0, recall.stderr)
        self.assertEqual(sorted(row[0] for row in self.rows(recall)[:-1]),
                         ["cut", "good", "half"])
        shown = self.cmd("show")
        self.assertEqual(shown.returncode, 0)
        self.assertIn(["leftover", "..gitignore.1.abcd.tmp"], self.rows(shown))

    def test_a_fifo_at_a_ledger_file_is_named_without_waiting(self):
        self.open()
        self.open("piped")
        record_id = self.recorded()
        path = self.ledger / "gate" / (record_id + ".record.json")
        path.unlink()
        os.mkfifo(path)
        (self.ledger / "piped" / "thread.json").unlink()
        os.mkfifo(self.ledger / "piped" / "thread.json")
        shown = self.cmd("show", "--thread", "gate")
        self.assertEqual(shown.returncode, 3, shown.stderr)
        self.assertIn(["damaged", path.name, "not a regular file"], self.rows(shown))
        recall = self.cmd("recall", "--", "x")
        self.assertEqual(recall.returncode, 3)
        self.assertIn("not read: piped", recall.stderr)
        self.assertIn("skipped damaged 1", recall.stdout)

    def test_show_of_one_record_is_one_json_object(self):
        self.open()
        kept = self.recorded(summary_doc(stem="reviewer-g-1"))
        voided = self.recorded(summary_doc(stem="reviewer-g-2"), round_number=2)
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", voided,
                                  "--reason", "wrong round").returncode, 0)
        shown = json.loads(self.cmd("show", "--thread", "gate", "--record", kept).stdout)
        self.assertEqual(sorted(shown), ["record", "void"])
        self.assertIsNone(shown["void"])
        self.assertEqual(shown["record"]["record_id"], kept)
        shown = json.loads(self.cmd("show", "--thread", "gate", "--record", voided).stdout)
        self.assertEqual(shown["void"]["reason"], "wrong round")
        self.assertEqual(shown["void"]["thread"], "gate")
        path = self.ledger / "gate" / (kept + ".record.json")
        os.chmod(path, 0o600)
        path.write_bytes(path.read_bytes()[:50])
        one = self.cmd("show", "--thread", "gate", "--record", kept)
        self.assertEqual((one.returncode, one.stdout), (3, ""))
        self.assertIn(kept, one.stderr)
        rows = self.rows(self.cmd("show", "--thread", "gate"))
        self.assertEqual([row[0] for row in rows], ["round", "2", "damaged"])
        self.assertEqual(rows[2][1:], [path.name, "not valid JSON"])
        missing = self.cmd("show", "--thread", "gate", "--record", "reviewer-g-3." + "0" * 12)
        self.assertEqual(missing.returncode, 2)


class VoidAndFlagTests(LedgerCase):
    def test_one_run_under_two_rounds_is_flagged_until_one_is_void(self):
        self.open()
        doc = self.finding_summary("a.py:1 — twice")
        first = self.recorded(doc, round_number=2)
        second = self.record(doc, round_number=3)
        self.assertEqual(second.returncode, 0, second.stderr)
        # record says nothing about it: show and recall are where it is flagged.
        self.assertEqual(second.stdout.splitlines(), [second.stdout.splitlines()[0]])
        rows = self.rows(self.cmd("show", "--thread", "gate"))[1:]
        self.assertEqual([row[7] for row in rows], ["duplicate-source"] * 2)
        recall = self.rows(self.cmd("recall", "--", "twice"))[:-1]
        self.assertEqual([row[5] for row in recall], ["duplicate-source"] * 2)
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", first,
                                  "--reason", "wrong round").returncode, 0)
        rows = self.rows(self.cmd("show", "--thread", "gate"))[1:]
        self.assertEqual([row[7] for row in rows], ["void", "-"])
        recall = self.rows(self.cmd("recall", "--", "twice"))[:-1]
        self.assertEqual([row[5] for row in recall], ["-"])

    def test_void_keeps_the_record_and_the_first_reason(self):
        self.open()
        record_id = self.recorded(self.finding_summary("a.py:1 — gone"))
        first = self.cmd("void", "--thread", "gate", "--record", record_id, "--reason", "one")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.cmd("void", "--thread", "gate", "--record", record_id, "--reason", "two")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("first reason is kept: one", second.stdout)
        self.assertEqual(self.record_files(), [record_id + ".record.json"])
        recall = self.cmd("recall", "--", "gone")
        self.assertEqual(len(recall.stdout.splitlines()), 1)
        self.assertIn("skipped void 1", recall.stdout)
        included = self.rows(self.cmd("recall", "--include-void", "--", "gone"))
        self.assertEqual(included[0][5], "void")
        unknown = self.cmd("void", "--thread", "gate", "--record",
                           "reviewer-h-1." + "0" * 12, "--reason", "x")
        self.assertEqual(unknown.returncode, 2, unknown.stderr)


class PrivacyTests(LedgerCase):
    def test_modes_and_loose_directories(self):
        thread = self.open()
        self.recorded()
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(thread.stat().st_mode), 0o700)
        for path in [self.ledger / ".gitignore", *thread.iterdir()]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        for loose in (self.ledger, thread):
            with self.subTest(loose=loose.name):
                loose.chmod(0o755)
                for result in (self.record(summary_doc(stem="reviewer-i-1")),
                               self.cmd("show", "--thread", "gate")):
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("chmod 700", result.stderr)
                self.assertEqual(stat.S_IMODE(loose.stat().st_mode), 0o755)
                loose.chmod(0o700)
        self.assertEqual(len(self.record_files()), 1)
        ancestor = self.root / "loose ancestor"
        ancestor.mkdir()
        ancestor.chmod(0o777)   # not sticky: refused on every host
        result = self.run_ledger("open", "gate", "--ledger-dir", str(ancestor / "ledger"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unsafe log ancestor", result.stderr)
        self.assertFalse((ancestor / "ledger").exists())

    def mkdir_failing_for(self, target):
        """The environment with a mkdir that fails, with a marker, only when
        its last argument is `target` (root is not stopped by modes)."""
        real = shutil.which("mkdir", path=self.env["PATH"])
        marker = "mkdir shim: cannot create %s" % target
        bin_dir = self.root / "mkdir shim"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "mkdir").write_text(
            "#!/bin/sh\nfor last; do :; done\n"
            "if [ \"$last\" = %s ]; then printf '%%s\\n' %s >&2; exit 1; fi\n"
            "exec %s \"$@\"\n" % (shlex.quote(str(target)), shlex.quote(marker), shlex.quote(real)))
        (bin_dir / "mkdir").chmod(0o755)
        return self.env | {"PATH": "%s%s%s" % (bin_dir, os.pathsep, self.env["PATH"])}, marker

    def assert_cannot_create(self, result, path, marker=None):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("cannot create the directory %s" % path, result.stderr)
        self.assertNotIn("refused", result.stderr)
        if marker is not None:
            self.assertIn(marker, result.stderr)

    def test_a_directory_that_cannot_be_created_is_a_file_system_error(self):
        # #326: exit 1, as a failed write is, not the exit 2 of a refusal.
        # A new ledger is made by the ledger itself (#346), one directory at a
        # time; its mkdir is the one that fails here.
        fails = ("real_mkdir = os.mkdir\n"
                 "def mkdir(path, *a, dir_fd=None, **k):\n"
                 "    if dir_fd is not None and path == 'the ledger':\n"
                 "        raise OSError(errno.EROFS, 'mkdir patch: read-only')\n"
                 "    return real_mkdir(path, *a, dir_fd=dir_fd, **k)\n"
                 "os.mkdir = mkdir\n")
        self.assert_cannot_create(self.child(fails, "open", "gate"), self.ledger,
                                  "mkdir patch: read-only")
        self.assertFalse(self.ledger.exists())
        if os.geteuid() != 0:
            sealed = self.root / "sealed"
            sealed.mkdir(0o700)
            sealed.chmod(0o500)
            self.addCleanup(sealed.chmod, 0o700)
            result = self.run_ledger("open", "gate", "--ledger-dir", str(sealed / "ledger"))
            self.assert_cannot_create(result, sealed / "ledger")
        # A thread directory is made by the ledger itself first, so the
        # helper's `mkdir -p` of an existing thread succeeds on a real file
        # system; the shim makes that call fail on an existing thread.
        thread = self.open()
        record_id = self.recorded()
        env, marker = self.mkdir_failing_for(thread)
        for args in (("open", "gate"),
                     ("record", "--thread", "gate", "--round", "1", "--summary",
                      str(self.summary_file(summary_doc(stem="reviewer-m-1"))),
                      "--exit-status", "0"),
                     ("void", "--thread", "gate", "--record", record_id, "--reason", "r")):
            with self.subTest(command=args[0]):
                self.assert_cannot_create(self.cmd(*args, env=env), thread, marker)
        self.assertEqual(len(self.record_files()), 1)
        self.assertEqual(list(thread.glob("*.void.json")), [])

    def test_only_the_helpers_create_status_is_a_file_system_error(self):
        # A shell that dies on an expansion error exits 1 before any
        # `|| return 2` runs, so a 1 from the helper stays a refusal.
        patch = ("real = ledger.run_helper\n"
                 "def run_helper(verb, *arguments, **options):\n"
                 "    if verb == 'prepare-dir' and arguments[0].endswith('/gate'):\n"
                 "        return ledger.subprocess.CompletedProcess([], int(os.environ['RC']),\n"
                 "                                                  b'', b'helper said no\\n')\n"
                 "    return real(verb, *arguments, **options)\n"
                 "ledger.run_helper = run_helper\n")
        for rc, code, said in ((1, 2, "was refused: helper said no"),
                               (2, 2, "was refused: helper said no"),
                               (4, 1, "cannot create the directory %s: helper said no"
                                % (self.ledger / "gate"))):
            with self.subTest(helper_rc=rc):
                self.env["RC"] = str(rc)
                result = self.child(patch, "open", "gate")
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn(said, result.stderr)
                self.assertFalse((self.ledger / "gate" / "thread.json").exists())

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"),
                         "needs Linux and setfacl")
    def test_a_default_acl_that_takes_the_owners_bits_does_not_hide_a_record(self):
        thread = self.open()
        grant = subprocess.run(["setfacl", "-d", "-m", "u::---", str(thread)],
                               capture_output=True, text=True)
        if grant.returncode != 0:
            self.skipTest("this file system refuses a default ACL: " + grant.stderr.strip())
        # Where the mode must be corrected, a refusal is exit 1 and leaves nothing.
        refuse = ("def fchmod(*_a): raise PermissionError(errno.EPERM, 'refused')\n"
                  "os.fchmod = fchmod\n")
        refused = self.child(refuse, *self.record_args())
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertIn("cannot set mode 600", refused.stderr)
        self.assertEqual(sorted(path.name for path in thread.iterdir()), ["thread.json"])
        record_id = self.recorded()
        void = self.cmd("void", "--thread", "gate", "--record", record_id, "--reason", "x")
        self.assertEqual(void.returncode, 0, void.stderr)
        for path in thread.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600, path)
        shown = self.cmd("show", "--thread", "gate")
        self.assertEqual(shown.returncode, 0, shown.stderr)

    def test_a_file_system_that_refuses_chmod_still_takes_a_file_made_0600(self):
        self.open()
        refuse = ("def fchmod(*_a): raise PermissionError(errno.EPERM, 'refused')\n"
                  "os.fchmod = fchmod\n")
        result = self.child(refuse, *self.record_args())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.record_files()), 1)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"),
                         "needs Linux and setfacl")
    def test_linux_default_acl_does_not_loosen_what_the_ledger_creates(self):
        parent = self.root / "acl parent"
        parent.mkdir(mode=0o700)
        grant = subprocess.run(["setfacl", "-d", "-m", "u:nobody:rwx,g::rwx", str(parent)],
                               capture_output=True, text=True)
        if grant.returncode != 0:
            self.skipTest("this file system refuses a default ACL: " + grant.stderr.strip())
        # A new ledger is made with mode 700, which sets the ACL mask to
        # nothing (#346; the helper's `mkdir -p` made it 770 and refused it).
        made_by_open = parent / "made by open" / "ledger"
        result = self.run_ledger("open", "gate", "--ledger-dir", str(made_by_open))
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in (made_by_open.parent, made_by_open):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
        self.ledger = parent / "ledger"
        os.mkdir(self.ledger, 0o700)
        thread = self.open()
        self.recorded()
        for path in [thread, *thread.iterdir()]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path)
            listing = subprocess.run(["getfacl", "-e", "-p", str(path)], check=True,
                                     capture_output=True, text=True).stdout
            for line in listing.splitlines():
                if line.startswith(("user:nobody:", "group::")) and "#effective:" in line:
                    self.assertTrue(line.rstrip().endswith("#effective:---"), line)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACL syntax")
    def test_macos_acl_on_the_root_or_on_the_thread_directory_is_refused(self):
        entry = "group:everyone allow add_file,add_subdirectory,delete_child"
        marked = self.root / "marked ledger"
        marked.mkdir(mode=0o700)
        subprocess.run(["chmod", "+a", entry, str(marked)], check=True, capture_output=True)
        result = self.run_ledger("open", "gate", "--ledger-dir", str(marked))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unsafe log ACL", result.stderr)
        self.assertEqual(list(marked.iterdir()), [])
        thread = self.open()
        record_id = self.recorded()
        subprocess.run(["chmod", "+a", entry, str(thread)], check=True, capture_output=True)
        before = sorted(path.name for path in thread.iterdir())
        for result in (self.record(summary_doc(stem="reviewer-j-1")),
                       self.cmd("void", "--thread", "gate", "--record", record_id,
                                "--reason", "x")):
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("unsafe log ACL", result.stderr)
        self.assertEqual(sorted(path.name for path in thread.iterdir()), before)

    def test_a_thread_symlink_is_never_followed(self):
        repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        self.ledger = repo / ".dev-trio" / "ledger"
        self.open("real")
        # A sound thread of the same name, holding a record, in another ledger
        # of the same repository: a command that followed the link would find
        # nothing wrong with what it reached.
        outside = repo / "outside ledger"
        opened = self.run_ledger("open", "--ledger-dir", str(outside), "linked")
        self.assertEqual(opened.returncode, 0, opened.stderr)
        recorded = self.run_ledger(
            "record", "--ledger-dir", str(outside), "--thread", "linked", "--round", "1",
            "--summary", str(self.summary_file(self.finding_summary("a.py:1 — outside"))),
            "--exit-status", "0")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        record_id = recorded.stdout.split()[0]
        (self.ledger / "linked").symlink_to(outside / "linked", target_is_directory=True)

        def state():
            status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                                    cwd=repo, check=True, capture_output=True, text=True).stdout
            return status, sorted(p.name for p in (outside / "linked").iterdir())

        before = state()
        for args in (("record", "--thread", "linked", "--round", "2", "--summary",
                      str(self.summary_file(summary_doc(stem="reviewer-q-2"))),
                      "--exit-status", "0"),
                     ("void", "--thread", "linked", "--record", record_id, "--reason", "x"),
                     ("show", "--thread", "linked"),
                     ("recall", "--thread", "linked", "--", "outside")):
            with self.subTest(args[0]):
                result = self.cmd(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("symbolic link", result.stderr)
                self.assertNotIn("a.py:1", result.stdout)
        every = self.cmd("recall", "--", "outside")
        self.assertEqual(every.returncode, 3, every.stderr)
        self.assertIn("not read: linked", every.stderr)
        self.assertEqual(len(every.stdout.splitlines()), 1)
        self.assertEqual(state(), before)

    def test_the_root_ignore_file_keeps_the_ledger_out_of_git(self):
        repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        self.ledger = repo / ".dev-trio" / "ledger"
        self.open()
        self.recorded()

        def git(*args):
            return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                                  text=True).stdout

        self.assertEqual(git("status", "--porcelain", "--untracked-files=all"), "")
        git("add", "-A")
        self.assertEqual(git("status", "--porcelain"), "")
        ignore = self.ledger / ".gitignore"
        elsewhere = self.root / "star"
        elsewhere.write_text("*\n")

        def other_content():
            ignore.write_text("*.log\n")

        def a_symlink():
            ignore.symlink_to(elsewhere)

        def a_fifo():
            os.mkfifo(ignore)

        for make in (other_content, a_symlink, a_fifo):
            with self.subTest(make.__name__):
                ignore.unlink()
                make()
                for result in (self.cmd("open", "second"),
                               self.record(summary_doc(stem="reviewer-k-1"))):
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("one line: *", result.stderr)
                self.assertFalse((self.ledger / "second").exists())
                self.assertEqual(len(self.record_files()), 1)
        ignore.unlink()
        result = self.record(summary_doc(stem="reviewer-k-2"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("`open`", result.stderr)
        self.open("second")
        self.assertEqual(ignore.read_bytes(), b"*\n")

    def test_names_cannot_leave_the_ledger(self):
        for name in ("../x", "a/b", ".x", "", "a" * 65, "a\nb", "Gate"):
            with self.subTest(thread=name):
                result = self.cmd("open", name)
                self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.ledger.exists())
        self.open()
        for record_id in ("../x." + "0" * 12, "a/b." + "0" * 12, STEM, STEM + ".XYZ"):
            for args in (("show", "--thread", "gate", "--record", record_id),
                         ("void", "--thread", "gate", "--record", record_id, "--reason", "x")):
                with self.subTest(record=record_id, command=args[0]):
                    self.assertEqual(self.cmd(*args).returncode, 2)

    def test_native_windows_shells_are_refused_before_python_starts(self):
        shims = self.root / "path shims"
        shims.mkdir()
        calls = self.root / "python calls"
        (shims / "uname").write_text("#!/bin/sh\nprintf 'MINGW64_NT-10.0-26200\\n'\n")
        (shims / "python3").write_text('#!/bin/sh\necho called >> "%s"\nexit 0\n' % calls)
        for shim in shims.iterdir():
            shim.chmod(0o755)
        env = dict(self.env, PATH="%s:%s" % (shims, self.env["PATH"]))
        result = self.cmd("open", "gate", env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("native Windows shells", result.stderr)
        self.assertIn("inside WSL", result.stderr)
        self.assertFalse(calls.exists())
        self.assertFalse(self.ledger.exists())


class LocationTests(LedgerCase):
    def git(self, *args, cwd):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               *args], cwd=cwd, check=True, capture_output=True, text=True)

    def test_every_worktree_shares_the_main_worktrees_ledger(self):
        main = self.root / "main tree"
        self.git("init", "-q", str(main), cwd=self.root)
        self.git("commit", "-q", "--allow-empty", "-m", "start", cwd=main)
        linked = self.root / "linked tree"
        self.git("worktree", "add", "-q", "-b", "linked", str(linked), cwd=main)
        summary = str(self.summary_file(summary_doc()))
        result = self.run_ledger("open", "gate", cwd=linked)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_ledger("record", "--thread", "gate", "--round", "1", "--summary",
                                 summary, "--exit-status", "0", cwd=linked)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.ledger = main / ".dev-trio" / "ledger"
        self.assertEqual(len(self.record_files()), 1)
        self.assertFalse((linked / ".dev-trio").exists())
        self.git("worktree", "remove", "--force", str(linked), cwd=main)
        shown = self.run_ledger("show", "--thread", "gate", cwd=main)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual(len(shown.stdout.splitlines()), 2)
        bare = self.root / "bare.git"
        self.git("init", "-q", "--bare", str(bare), cwd=self.root)
        plain = self.root / "not a repository"
        plain.mkdir()
        for place in (bare, plain):
            with self.subTest(place=place.name):
                result = self.run_ledger("open", "gate", cwd=place)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("--ledger-dir", result.stderr)
                self.assertIn("DEV_TRIO_LEDGER_DIR", result.stderr)
                self.assertFalse((place / ".dev-trio").exists())
        env = dict(self.env, DEV_TRIO_LEDGER_DIR=str(self.ledger))
        self.assertEqual(self.run_ledger("show", cwd=plain, env=env).returncode, 0)
        env = dict(self.env, DEV_TRIO_LEDGER_DIR="relative/ledger")
        self.assertEqual(self.run_ledger("show", cwd=plain, env=env).returncode, 2)

    def test_reading_with_a_locator_never_runs_git(self):
        self.open()
        self.recorded(self.finding_summary("a.py:1 — here"))
        shims = self.root / "path shims"
        shims.mkdir()
        calls = self.root / "git calls"
        (shims / "git").write_text('#!/bin/sh\necho "$@" >> "%s"\nexit 1\n' % calls)
        (shims / "git").chmod(0o755)
        env = dict(self.env, PATH="%s:%s" % (shims, self.env["PATH"]))
        for args in (("show",), ("show", "--thread", "gate"), ("recall", "--", "here")):
            result = self.cmd(*args, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(calls.exists())

    def test_a_read_never_creates_and_a_thread_must_be_open(self):
        for args in (("show",), ("recall", "--", "x")):
            result = self.cmd(*args)
            self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.ledger.exists())
        self.open("gate")
        self.open("other")
        summary = str(self.summary_file(summary_doc()))
        for args in (("record", "--thread", "gaet", "--round", "1", "--summary", summary,
                      "--exit-status", "0"),
                     ("void", "--thread", "gaet", "--record", STEM + "." + "0" * 12,
                      "--reason", "x"),
                     ("show", "--thread", "gaet"), ("recall", "--thread", "gaet", "--", "x")):
            with self.subTest(args[0]):
                result = self.cmd(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("Open threads: gate, other", result.stderr)
        self.assertEqual(sorted(p.name for p in self.ledger.iterdir()),
                         [".gitignore", "gate", "other"])


class SpellingTests(LedgerCase):
    """Every link and directory a locator resolves through gets the checks,
    for every command (#338)."""

    def setUp(self):
        super().setUp()
        self.open()
        self.record_id = self.recorded()

    def five(self):
        summary = str(self.summary_file(summary_doc(stem="reviewer-s-%d" % self.counter)))
        return (("show",), ("recall", "--", "x"),
                ("record", "--thread", "gate", "--round", "2", "--summary", summary,
                 "--exit-status", "0"),
                ("void", "--thread", "gate", "--record", self.record_id, "--reason", "x"),
                ("open", "second"))

    def through(self, place, args):
        return self.run_ledger(args[0], "--ledger-dir", place, *args[1:])

    def assert_unchanged(self):
        self.assertEqual(len(self.record_files()), 1)
        self.assertEqual(list((self.ledger / "gate").glob("*.void.json")), [])
        self.assertFalse((self.ledger / "second").exists())

    def assert_refused(self, place, message):
        for args in self.five():
            with self.subTest(place=place, command=args[0]):
                result = self.through(place, args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        self.assert_unchanged()

    def loose(self, name="loose"):
        path = self.root / name
        path.mkdir()
        path.chmod(0o777)   # not sticky: refused on every host
        self.addCleanup(path.chmod, 0o700)
        return path

    def test_a_link_in_a_loose_directory_is_refused(self):
        loose = self.loose()
        (loose / "x").symlink_to(self.ledger, target_is_directory=True)
        for place in (str(loose / "x"), str(loose / "x") + "/"):
            self.assert_refused(place, "unsafe log ancestor")

    def test_a_link_that_leads_through_a_loose_directory_is_refused(self):
        loose = self.loose()
        mine = self.root / "mine"
        mine.mkdir(mode=0o700)
        (loose / "l2").symlink_to(self.ledger, target_is_directory=True)
        (mine / "l1").symlink_to(loose / "l2", target_is_directory=True)
        for place in (str(mine / "l1"), str(mine / "l1") + "/"):
            self.assert_refused(place, "unsafe log ancestor")

    def test_a_directory_a_later_dotdot_leaves_is_checked(self):
        loose = self.loose()
        self.assert_refused(str(loose / ".." / "the ledger"), "unsafe log ancestor")

    def test_a_relative_link_with_a_trailing_slash_reaches_the_ledger(self):
        links = self.root / "links"
        links.mkdir(mode=0o700)
        (links / "rel").symlink_to(Path("..") / "the ledger", target_is_directory=True)
        place = str(links) + "//rel/./"
        for args in self.five():
            with self.subTest(command=args[0]):
                result = self.through(place, args)
                self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.record_files()), 2)
        self.assertEqual(len(list((self.ledger / "gate").glob("*.void.json"))), 1)
        self.assertTrue((self.ledger / "second" / "thread.json").is_file())
        self.recorded(self.finding_summary("a.py:1 — needle", stem="reviewer-n-1"))
        shown = self.through(place, ("show",))
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertEqual([row[0] for row in self.rows(shown)], ["thread", "gate", "second"])
        found = self.through(place, ("recall", "--", "needle"))
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("a.py:1 — needle", found.stdout)

    def test_a_spelling_the_system_cannot_resolve_is_refused(self):
        chain = self.root / "chain"
        chain.mkdir(mode=0o700)
        previous = self.ledger
        for number in range(33):
            link = chain / ("l%d" % number)
            link.symlink_to(previous, target_is_directory=True)
            previous = link
        # macOS follows at most 32 links, Linux 40.
        thirty_three = self.through(str(previous), ("show",))
        self.assertEqual(thirty_three.returncode, 2 if sys.platform == "darwin" else 0,
                         thirty_three.stderr)
        for number in range(33, 41):
            link = chain / ("l%d" % number)
            link.symlink_to(previous, target_is_directory=True)
            previous = link
        too_long = str(self.root) + "/" * 5000 + "the ledger"
        for place in (str(previous), too_long):
            with self.subTest(place=place[:80]):
                result = self.through(place, ("show",))
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("there is no ledger at", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        missing_leaf = str(self.root) + "/" * 5000 + "new ledger"
        created = self.run_ledger("open", "gate", "--ledger-dir", missing_leaf)
        self.assertEqual(created.returncode, 2, created.stderr)
        self.assertIn("cannot use", created.stderr)
        self.assertFalse((self.root / "new ledger").exists())

    @unittest.skipIf(os.getuid() == 0, "root searches any directory")
    def test_a_dotdot_needs_search_permission_on_the_directory_it_leaves(self):
        locked = self.root / "locked"
        locked.mkdir(mode=0o600)
        self.addCleanup(locked.chmod, 0o700)
        self.assert_refused(str(locked / ".." / "the ledger"), "")

    def test_open_refuses_what_it_cannot_resolve_before_creating(self):
        (self.root / "loop").symlink_to(self.root / "loop")
        (self.root / "dangling").symlink_to(self.root / "nowhere")
        for place in (str(self.root / "missing" / ".." / "new ledger"),
                      str(self.root / "loop" / "ledger"),
                      str(self.root / "dangling")):
            with self.subTest(place=place):
                result = self.run_ledger("open", "gate", "--ledger-dir", place)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
        for name in ("missing", "new ledger", "nowhere"):
            self.assertFalse((self.root / name).exists(), name)

    @unittest.skipUnless(sys.platform == "darwin", "macOS ACL syntax")
    def test_every_command_refuses_a_macos_acl_on_the_root(self):
        entry = "group:everyone allow add_file,add_subdirectory,delete_child"
        subprocess.run(["chmod", "+a", entry, str(self.ledger)], check=True,
                       capture_output=True)
        self.assertEqual(stat.S_IMODE(self.ledger.stat().st_mode), 0o700)
        self.assert_refused(str(self.ledger), "unsafe log ACL")

    @unittest.skipUnless(sys.platform.startswith("linux") and os.getuid() == 0,
                         "only root can run as a uid with no account, and Linux needs no name")
    def test_a_read_needs_no_account_name_on_linux(self):
        import pwd
        taken = {entry.pw_uid for entry in pwd.getpwall()}
        nameless = next(uid for uid in range(4242, 65534) if uid not in taken)
        for dirpath, dirnames, filenames in os.walk(self.root):
            for name in [dirpath] + [os.path.join(dirpath, n) for n in dirnames + filenames]:
                os.lchown(name, nameless, -1)
        for args in (("show",), ("recall", "--", "x")):
            with self.subTest(command=args[0]):
                result = process_group.run(
                    [str(SHIM), args[0], "--ledger-dir", str(self.ledger), *args[1:]],
                    cwd=self.root, env=self.env, capture_output=True, text=True,
                    timeout=60, user=nameless)
                self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(os.getuid() == 0, "only root can give a link another owner")
    def test_a_link_someone_else_owns_is_refused_however_it_is_spelled(self):
        cases = [(hops, slash) for hops in ("direct", "two hops") for slash in ("", "/")]
        for number, (hops, slash) in enumerate(cases):
            with self.subTest(hops=hops, slash=slash):
                # A ledger of its own each, so one case that is accepted
                # cannot change what the next one finds.
                self.ledger = self.root / ("ledger %d" % number)
                self.open()
                self.record_id = self.recorded()
                mine = self.root / ("mine %d" % number)
                mine.mkdir(mode=0o700)
                if hops == "direct":
                    link = mine / "link"
                    link.symlink_to(self.ledger, target_is_directory=True)
                    os.lchown(link, 65534, -1)
                else:
                    (mine / "l2").symlink_to(self.ledger, target_is_directory=True)
                    os.lchown(mine / "l2", 65534, -1)
                    link = mine / "l1"
                    link.symlink_to(mine / "l2", target_is_directory=True)
                self.assert_refused(str(link) + slash, "unsafe log symlink")


class TailCreationTests(LedgerCase):
    """`open` creates the missing part of a ledger path one directory at a
    time and never descends into a name that appeared after its checks (#346)."""

    # Puts something at $INSERT right after the first check_paths call, which
    # is `open`'s last look before it creates anything.
    INSERT = (
        "real_check_paths = ledger.check_paths\n"
        "inserted = []\n"
        "def check_paths(*arguments, **options):\n"
        "    real_check_paths(*arguments, **options)\n"
        "    if inserted:\n"
        "        return\n"
        "    inserted.append(1)\n"
        "    path, kind = os.environ['INSERT'], os.environ['KIND']\n"
        "    if kind == 'link':\n"
        "        os.symlink(os.environ['TARGET'], path)\n"
        "    elif kind == 'loose':\n"
        "        os.mkdir(path)\n"
        "        os.chmod(path, 0o755)\n"
        "        assert stat_mode(path) == 0o755\n"
        "    elif kind == 'mine':\n"
        "        os.mkdir(path, 0o700)\n"
        "    else:\n"
        "        open(path, 'w').close()\n"
        "def stat_mode(path):\n"
        "    return os.stat(path).st_mode & 0o7777\n"
        "ledger.check_paths = check_paths\n")

    def setUp(self):
        super().setUp()
        self.inserted = self.root / "new"
        self.ledger = self.inserted / "ledger"   # two missing components
        self.target = self.root / "target"
        self.target.mkdir(mode=0o700)

    def assert_collision(self, result):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("appeared while open was creating it", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_name_that_appears_after_the_checks_is_never_entered(self):
        for kind in ("link", "loose", "file"):
            with self.subTest(kind=kind):
                inserted = self.root / ("new " + kind)
                target = self.root / ("target " + kind)
                target.mkdir(mode=0o700)
                self.ledger = inserted / "ledger"
                self.env.update(INSERT=str(inserted), KIND=kind, TARGET=str(target))
                result = self.child(self.INSERT, "open", "gate")
                # What was created comes first: on the code before #346 a loose
                # directory with more components after it is an acceptable
                # ancestor, so the command itself can succeed.
                self.assertEqual(list(target.iterdir()), [])
                if kind == "loose":
                    self.assertEqual(list(inserted.iterdir()), [])
                if kind == "file":
                    self.assertEqual(inserted.read_bytes(), b"")
                self.assert_collision(result)

    def test_a_concurrent_own_directory_is_used_on_the_rerun(self):
        self.env.update(INSERT=str(self.inserted), KIND="mine", TARGET=str(self.target))
        self.assert_collision(self.child(self.INSERT, "open", "gate"))
        self.assertEqual(list(self.inserted.iterdir()), [])
        self.open()
        self.assertTrue((self.ledger / "gate" / "thread.json").is_file())

    def test_a_directory_replaced_around_a_check_is_refused(self):
        # $SWAP is renamed away and made again right after check_paths call
        # number $CALL: 1 checks the existing parent before anything is made,
        # 2 checks the new ledger directory once it is made.
        swap = (
            "real_check_paths = ledger.check_paths\n"
            "calls = []\n"
            "def check_paths(*arguments, **options):\n"
            "    real_check_paths(*arguments, **options)\n"
            "    calls.append(1)\n"
            "    if len(calls) == int(os.environ['CALL']):\n"
            "        os.rename(os.environ['SWAP'], os.environ['SWAP'] + ' old')\n"
            "        if os.environ['WITH'] == 'link':\n"
            "            os.symlink(os.environ['SWAP'] + ' old', os.environ['SWAP'])\n"
            "        else:\n"
            "            os.mkdir(os.environ['SWAP'], 0o700)\n"
            "ledger.check_paths = check_paths\n")
        base = self.root / "base"
        base.mkdir(mode=0o700)
        self.ledger = base / "new" / "ledger"
        # A link to the moved directory leads where the descriptor is, but
        # through a path the checks did not walk.
        for call, swapped, with_ in ((1, base, "dir"), (1, base, "link"),
                                     (2, self.ledger, "dir")):
            with self.subTest(call=call, replaced_by=with_):
                self.env.update(CALL=str(call), SWAP=str(swapped), WITH=with_)
                result = self.child(swap, "open", "gate")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("%s is not the directory that was checked" % swapped,
                              result.stderr)
                old = Path(str(swapped) + " old")
                if call == 1:
                    self.assertEqual(list(base.iterdir()), [])
                    self.assertEqual(list(old.iterdir()), [])
                else:
                    self.assertEqual(list(self.ledger.iterdir()), [])
                    self.assertEqual(list(old.iterdir()), [])
                if base.is_symlink():
                    base.unlink()
                else:
                    shutil.rmtree(base)
                if call == 1:
                    shutil.rmtree(old)
                base.mkdir(mode=0o700)

    def test_a_made_directory_that_comes_out_loose_gets_nothing_in_it(self):
        # As a default ACL or another creation attribute could leave it.
        loose = (
            "real_mkdir = os.mkdir\n"
            "def mkdir(path, mode=0o777, *, dir_fd=None):\n"
            "    real_mkdir(path, mode, dir_fd=dir_fd)\n"
            "    if dir_fd is not None and path == 'new':\n"
            "        os.chmod(path, 0o755, dir_fd=dir_fd)\n"
            "os.mkdir = mkdir\n")
        result = self.child(loose, "open", "gate")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("ledger directory %s: it is not a directory of yours" % self.inserted,
                      result.stderr)
        self.assertEqual(list(self.inserted.iterdir()), [])

    @unittest.skipIf(os.getuid() == 0, "root searches and lists any directory")
    def test_a_parent_without_read_permission_works_where_the_system_allows_it(self):
        parent = self.root / "search only"
        parent.mkdir(mode=0o700)
        parent.chmod(0o300)
        self.addCleanup(parent.chmod, 0o700)
        self.ledger = parent / "ledger"
        # The python3 that runs the ledger (the one on PATH) says which flag it
        # selects and what the kernel answers to it; the ledger must agree.
        facts = search_probe(shutil.which("python3", path=self.env["PATH"]), self.env,
                             parent, self.probe_link())
        if os.environ.get("CI"):
            # The record #356 asks for: what the runner's kernel does.
            sys.stderr.write("\nreview-ledger search probe: %s\n" % json.dumps(facts))
        # A link is never followed, whatever the flag.
        self.assertIn(facts["symlink"], ("ENOTDIR", "ELOOP", "EINVAL", "no-flag"),
                      json.dumps(facts))
        self.assert_search_only_result(self.cmd("open", "gate"), parent, facts)

    def test_a_name_ending_in_a_newline_is_refused_before_anything_is_made(self):
        self.ledger = self.root / "new" / "ledger\n"
        result = self.cmd("open", "gate")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("newline", result.stderr)
        self.assertFalse((self.root / "new").exists())

    def test_creation_errors_are_exit_1_and_lookup_refusals_exit_2(self):
        self.ledger = self.root / "tail-x"
        mkdir_fails = (
            "real_mkdir = os.mkdir\n"
            "def mkdir(path, *a, dir_fd=None, **k):\n"
            "    if dir_fd is not None and path == 'tail-x':\n"
            "        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))\n"
            "    return real_mkdir(path, *a, dir_fd=dir_fd, **k)\n"
            "os.mkdir = mkdir\n")
        result = self.child(mkdir_fails, "open", "gate")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("cannot create the directory %s" % self.ledger, result.stderr)
        self.assertFalse(self.ledger.exists())
        for code, rc, said in ((errno.EMFILE, 1, "cannot open the directory"),
                               (errno.ELOOP, 2, "the ledger directory was refused:")):
            with self.subTest(errno=errno.errorcode[code]):
                open_fails = (
                    "real_open = os.open\n"
                    "def os_open(path, *a, dir_fd=None, **k):\n"
                    "    if dir_fd is not None and path == 'tail-x':\n"
                    "        raise OSError(%d, os.strerror(%d))\n"
                    "    return real_open(path, *a, dir_fd=dir_fd, **k)\n"
                    "os.open = os_open\n" % (code, code))
                result = self.child(open_fails, "open", "gate")
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertIn("%s %s: %s" % (said, self.ledger, os.strerror(code)),
                              result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(list(self.ledger.iterdir()), [])
                self.ledger.rmdir()

    @unittest.skipUnless(sys.platform.startswith("linux") and os.getuid() == 0,
                         "only root can run as a uid with no account, and Linux needs no name")
    def test_a_caller_with_no_account_name_can_open_on_linux(self):
        # The wrappers' helper reads no name on Linux either (#347).
        import pwd
        taken = {entry.pw_uid for entry in pwd.getpwall()}
        nameless = next(uid for uid in range(4242, 65534) if uid not in taken)
        for path in (self.root, self.target):
            os.lchown(path, nameless, -1)
        result = process_group.run(
            [str(SHIM), "open", "gate", "--ledger-dir", str(self.ledger)],
            cwd=self.root, env=self.env, capture_output=True, text=True,
            timeout=60, user=nameless)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.ledger.is_dir())
        self.assertEqual(self.ledger.stat().st_uid, nameless)


class SearchFlagTests(LedgerCase):
    """On macOS, `open` opens a directory with the kernel's O_SEARCH even when
    the Python running it has no os.O_SEARCH (#356)."""

    def setUp(self):
        super().setUp()
        self.log = self.root / "open log"
        self.env["OPEN_LOG"] = str(self.log)
        self.base = self.root / "base"
        self.base.mkdir(mode=0o700)

    def opens(self):
        """The directory opens of the last child, then a fresh log."""
        if not self.log.exists():
            return []
        lines = self.log.read_text().splitlines()
        self.log.unlink()
        return [json.loads(line) for line in lines]

    def search_only_parent(self):
        parent = self.root / "search only"
        parent.mkdir(mode=0o700)
        parent.chmod(0o300)
        self.addCleanup(parent.chmod, 0o700)
        return parent

    @unittest.skipUnless(sys.platform == "darwin", "the guessed flag is Darwin's")
    @unittest.skipIf(os.getuid() == 0, "root searches and lists any directory")
    def test_the_guessed_darwin_flag_searches_and_never_follows_a_link(self):
        parent = self.search_only_parent()
        facts = search_probe(sys.executable, self.env, parent, self.probe_link(),
                             before=NO_SEARCH_FLAG)
        self.assertEqual(facts["selected"], "guessed", facts)
        with self.subTest("a parent with search permission only"):
            self.ledger = parent / "ledger"
            result = self.child(OPEN_LOG, "open", "gate", before=NO_SEARCH_FLAG)
            first = [entry for entry in self.opens() if entry["name"] == str(parent)][0]
            self.assertEqual(first["flags"], GUESSED_FLAGS, first)
            self.assertEqual(first["outcome"], facts["search_only"], (first, facts))
            self.assert_search_only_result(result, parent, facts)
        with self.subTest("a name that is a link when it is opened"):
            target = self.root / "target"
            target.mkdir(mode=0o700)
            self.ledger = self.base / "new" / "ledger"
            link_instead = (
                "real_mkdir = os.mkdir\n"
                "def mkdir(path, mode=0o777, *, dir_fd=None):\n"
                "    if dir_fd is not None and path == 'new':\n"
                "        os.symlink(os.environ['TARGET'], path, dir_fd=dir_fd)\n"
                "        return\n"
                "    real_mkdir(path, mode, dir_fd=dir_fd)\n"
                "os.mkdir = mkdir\n")
            self.env["TARGET"] = str(target)
            result = self.child(link_instead + OPEN_LOG, "open", "gate", before=NO_SEARCH_FLAG)
            tried = [entry for entry in self.opens() if entry["name"] == "new"]
            # The first open of the name is the guessed flag's own answer:
            # a retry with read permission cannot stand in for it.
            self.assertTrue(tried, tried)
            self.assertEqual(tried[0]["flags"], GUESSED_FLAGS, tried)
            self.assertEqual(tried[0]["outcome"], facts["symlink"], (tried, facts))
            if facts["symlink"] != "EINVAL":
                self.assertIn(tried[0]["outcome"], ("ENOTDIR", "ELOOP"), tried)
                self.assertEqual(len(tried), 1, tried)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("the ledger directory was refused: %s: " % (self.base / "new"),
                          result.stderr)
            self.assertEqual(list(target.iterdir()), [])

    @unittest.skipUnless(sys.platform == "darwin", "the guessed flag is Darwin's")
    @unittest.skipIf(os.getuid() == 0, "root searches and lists any directory")
    def test_einval_on_the_guessed_flag_retries_once_with_read_permission(self):
        patch = failing_open(errno.EINVAL, O_EXEC_BIT) + OPEN_LOG
        with self.subTest("every directory of a new path"):
            self.ledger = self.base / "new" / "ledger"
            result = self.child(patch, "open", "gate", before=NO_SEARCH_FLAG)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((self.ledger / "gate" / "thread.json").is_file())
            opens = self.opens()
            self.assertEqual([entry["name"] for entry in opens],
                             [str(self.base), str(self.base), "new", "new", "ledger", "ledger"],
                             opens)
            held = None   # the descriptor the previous name's open returned
            for guessed, retry in zip(opens[0::2], opens[1::2]):
                self.assertEqual(guessed["flags"], GUESSED_FLAGS, guessed)
                self.assertEqual(guessed["outcome"], "EINVAL", guessed)
                self.assertEqual(retry["flags"], READ_FLAGS, retry)
                self.assertEqual(retry["outcome"], "ok", retry)
                self.assertEqual(guessed["dir_fd"], held, opens)
                self.assertEqual(retry["dir_fd"], held, opens)
                held = retry["fd"]
        with self.subTest("a parent with search permission only"):
            parent = self.search_only_parent()
            self.ledger = parent / "ledger"
            result = self.child(patch, "open", "gate", before=NO_SEARCH_FLAG)
            opens = self.opens()
            self.assertEqual([(entry["name"], entry["outcome"]) for entry in opens],
                             [(str(parent), "EINVAL"), (str(parent), "EACCES")], opens)
            self.assertEqual(opens[0]["flags"], GUESSED_FLAGS, opens)
            self.assertEqual(opens[1]["flags"], READ_FLAGS, opens)
            self.assert_search_only_result(result, parent, {"selected": "guessed"},
                                           outcome="EINVAL")

    @unittest.skipUnless(sys.platform == "darwin", "the guessed flag is Darwin's")
    def test_other_errors_on_the_guessed_flag_are_not_retried(self):
        self.ledger = self.base / "ledger"
        for code, rc, said in ((errno.ELOOP, 2, "the ledger directory was refused:"),
                               (errno.EMFILE, 1, "cannot open the directory"),
                               (errno.EACCES, 2, "the ledger directory was refused:")):
            with self.subTest(errno=errno.errorcode[code]):
                result = self.child(failing_open(code, O_EXEC_BIT) + OPEN_LOG, "open", "gate",
                                    before=NO_SEARCH_FLAG)
                opens = self.opens()
                self.assertEqual(len(opens), 1, opens)
                self.assertEqual(opens[0]["flags"], GUESSED_FLAGS, opens)
                self.assertEqual(opens[0]["outcome"], errno.errorcode[code], opens)
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertIn("%s %s: %s" % (said, self.base, os.strerror(code)), result.stderr)
                self.assertEqual(list(self.base.iterdir()), [])

    def test_the_flag_is_guessed_only_on_darwin_with_no_flag_of_its_own(self):
        tail = os.O_DIRECTORY | os.O_NOFOLLOW
        cases = (({"O_SEARCH": DARWIN_O_SEARCH}, "darwin", DARWIN_O_SEARCH, False),
                 ({"O_PATH": 0x200000}, "linux", 0x200000, False),
                 ({}, "darwin", 0, True),
                 # No flag and not macOS: read permission, as before #356.
                 ({}, "linux", 0, False),
                 # Both: O_SEARCH first.
                 ({"O_SEARCH": 0x1000, "O_PATH": 0x200000}, "freebsd", 0x1000, False),
                 # Equal to Darwin's value, but os's own: never retried.
                 ({"O_PATH": DARWIN_O_SEARCH}, "freebsd", DARWIN_O_SEARCH, False))
        for names, platform, native, guessed in cases:
            with self.subTest(names=names, platform=platform):
                module = types.SimpleNamespace(**names)
                self.assertEqual(LEDGER.native_search_flag(module), native)
                self.assertIs(LEDGER.search_flag_guessed(module, platform), guessed)
                first = DARWIN_O_SEARCH if guessed else native or os.O_RDONLY
                self.assertEqual(LEDGER.directory_flags(module, platform), first | tail)
        # What open_directory uses is this rule applied to the running Python.
        self.assertEqual(LEDGER.DIR_FLAGS, LEDGER.directory_flags())
        self.assertIs(LEDGER.DIR_FLAGS_GUESSED, LEDGER.search_flag_guessed())

    @unittest.skipUnless(getattr(os, "O_SEARCH", 0) or getattr(os, "O_PATH", 0),
                         "this Python has no search-only flag of its own")
    def test_einval_with_a_native_flag_is_not_retried(self):
        self.ledger = self.base / "ledger"
        result = self.child(failing_open(errno.EINVAL, os.O_DIRECTORY) + OPEN_LOG,
                            "open", "gate")
        opens = self.opens()
        native = getattr(os, "O_SEARCH", 0) or getattr(os, "O_PATH", 0)
        self.assertEqual(len(opens), 1, opens)
        self.assertEqual(opens[0]["flags"], native | os.O_DIRECTORY | os.O_NOFOLLOW, opens)
        self.assertEqual(opens[0]["outcome"], "EINVAL", opens)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("cannot open the directory %s: %s"
                      % (self.base, os.strerror(errno.EINVAL)), result.stderr)
        self.assertEqual(list(self.base.iterdir()), [])


class OutputTests(LedgerCase):
    def test_recall_matches_finding_text_only_and_says_what_it_searched(self):
        self.open("one")
        self.open("two")
        first = self.recorded(self.finding_summary("a.py:3 — shared needle", stem="reviewer-l-1",
                                                   severity="blocker"), thread="one", round_number=2)
        doc = summary_doc(result_doc(verdict="NEEDS-FIX", verdict_line="NEEDS-FIX — verdict only",
                                     findings={"blocker": [], "major": ["b.py:1 — other"],
                                               "minor": ["c.py:9 — shared needle"]}),
                          stem="reviewer-l-2", model="agy")
        second = self.recorded(doc, thread="two", round_number=5)
        rows = self.rows(self.cmd("recall", "--", "shared needle"))
        self.assertEqual(rows[:-1], [
            ["one", "2", first, "codex", "B1", "-", "a.py:3 — shared needle"],
            ["two", "5", second, "agy", "m1", "-", "c.py:9 — shared needle"]])
        self.assertEqual(rows[-1], [
            "searched: findings matched 2, records searched 2, threads searched 2, "
            "skipped void 0, skipped failed attempts 0, skipped damaged 0, "
            "root entries not read 0"])
        for needle in ("verdict only", "SHARED NEEDLE", "no such text"):
            with self.subTest(needle=needle):
                recall = self.cmd("recall", "--", needle)
                self.assertEqual(recall.returncode, 0, recall.stderr)
                self.assertEqual(len(recall.stdout.splitlines()), 1)
                self.assertIn("findings matched 0, records searched 2", recall.stdout)
        only = self.rows(self.cmd("recall", "--thread", "two", "--", "needle"))
        self.assertEqual([row[0] for row in only[:-1]], ["two"])

    def test_show_orders_by_round_then_id_and_prints_unknown_as_unknown(self):
        self.open("gate", "--title", "The gate")
        late = self.recorded(summary_doc(stem="reviewer-m-1"), round_number=3)
        b = self.recorded(summary_doc(result_doc(findings={
            "blocker": ["x"], "major": None, "minor": []}), stem="reviewer-m-b"), round_number=1)
        a = self.recorded(summary_doc(result_doc("parse-failed"), stem="reviewer-m-a"),
                          round_number=1)
        rows = self.rows(self.cmd("show", "--thread", "gate"))
        self.assertEqual(rows[0], ["round", "record", "model", "verdict", "blocker", "major",
                                   "minor", "flags"])
        self.assertEqual([row[1] for row in rows[1:]], sorted([a, b]) + [late])
        by_id = {row[1]: row for row in rows[1:]}
        self.assertEqual(by_id[b][3:7], ["SHIP", "1", "?", "0"])
        self.assertEqual(by_id[a][3:7], ["parse-failed", "-", "-", "-"])
        listing = self.rows(self.cmd("show"))
        self.assertEqual(listing[0], ["thread", "opened", "records", "title"])
        self.assertEqual([listing[1][0], listing[1][2], listing[1][3]], ["gate", "3", "The gate"])

    def test_stored_text_cannot_move_the_cursor_or_imitate_a_line(self):
        nasty = "\r\x1b[2K\nsearched: findings matched 0, records searched 9\t\x7f\u0085 "
        self.open("gate", "--title", "title" + nasty)
        doc = self.finding_summary("a.py:1 — real" + nasty + " 한글 back\\slash")
        record_id = self.recorded(doc)
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", record_id,
                                  "--reason", "reason" + nasty).returncode, 0)

        def raw(command, *args, **kwargs):
            return process_group.run([str(SHIM), command, "--ledger-dir", str(self.ledger), *args],
                                     cwd=self.root, env=kwargs.get("env", self.env),
                                     capture_output=True, timeout=60)

        outputs = {"show": raw("show"), "thread": raw("show", "--thread", "gate"),
                   "recall": raw("recall", "--include-void", "--", "real"),
                   "second void": raw("void", "--thread", "gate", "--record", record_id,
                                      "--reason", "x")}
        for label, result in outputs.items():
            with self.subTest(label):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([byte for byte in result.stdout
                                  if (byte < 0x20 and byte not in (0x09, 0x0A)) or byte == 0x7F],
                                 [])
                self.assertNotIn("\u0085".encode(), result.stdout)
                self.assertNotIn(" ".encode(), result.stdout)
        self.assertEqual(outputs["show"].stdout.count(b"\n"), 2)
        self.assertEqual(outputs["thread"].stdout.count(b"\n"), 2)
        self.assertEqual(outputs["recall"].stdout.count(b"\n"), 2)
        line = outputs["recall"].stdout.decode().splitlines()[0]
        self.assertEqual(len(line.split("\t")), 7)
        self.assertIn("real\\u000d\\u001b[2K\\u000asearched: findings matched 0", line)
        self.assertIn("\\u0009\\u007f\\u0085\\u2028 한글 back\\\\slash", line)
        after = raw("recall", "--include-void", "--",
                    "searched: findings matched 0, records searched 9")
        self.assertIn(b"findings matched 1", after.stdout)
        one = raw("show", "--thread", "gate", "--record", record_id)
        self.assertTrue(one.stdout.isascii())
        self.assertEqual([byte for byte in one.stdout if byte < 0x20 and byte != 0x0A], [])
        stored = json.loads(one.stdout)
        self.assertEqual(stored["record"]["result"]["findings"]["major"],
                         doc["result"]["findings"]["major"])
        self.assertEqual(stored["void"]["reason"], "reason" + nasty)
        # With Python's own UTF-8 mode and locale coercion off, only the module's
        # choice of encoding is left to make these bytes the same.
        hostile = self.ascii_env()
        plain = raw("recall", "--include-void", "--", "real", env=hostile)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(plain.stdout, outputs["recall"].stdout)
        self.assertIn("한글".encode(), plain.stdout)

class RefusalTests(LedgerCase):
    def test_a_thread_moved_away_while_it_is_checked_gets_no_record(self):
        thread = self.open()
        away = self.root / "moved away"
        real_prepare = LEDGER.prepare_dir

        def moving(path):
            # The helper creates what is missing: move the thread out just
            # before it looks, as another process could.
            if path == str(thread) and not away.exists():
                thread.rename(away)
            return real_prepare(path)

        with mock.patch.object(LEDGER, "prepare_dir", moving):
            code, out, err = self.run_main(*self.record_args(), "--ledger-dir", str(self.ledger))
        self.assertEqual(code, 2, err)
        self.assertIn("is not open", err)
        self.assertEqual(out, "")
        self.assertEqual(list(thread.iterdir()), [])
        self.assertEqual([p.name for p in away.iterdir()], ["thread.json"])

    def test_a_record_is_not_accepted_or_published_beside_a_damaged_marker(self):
        self.open()
        doc = summary_doc()
        record_id = self.recorded(doc)
        record = self.ledger / "gate" / (record_id + ".record.json")
        marker = self.ledger / "gate" / (record_id + ".void.json")
        marker.write_text('{"schema_version":1,')
        repeat = self.record(doc)
        self.assertEqual(repeat.returncode, 4, repeat.stderr)
        self.assertIn(marker.name, repeat.stderr)
        self.assertIn("move it out of the ledger by hand", repeat.stderr)
        record.unlink()
        fresh = self.record(doc)
        self.assertEqual(fresh.returncode, 4, fresh.stderr)
        self.assertFalse(record.exists())
        marker.unlink()
        self.assertEqual(self.record(doc).returncode, 0)

    def test_a_locator_names_one_directory_however_it_is_given(self):
        (self.root / "a").mkdir()
        (self.root / "b" / "child").mkdir(parents=True)
        (self.root / "a" / "link").symlink_to(self.root / "b" / "child", target_is_directory=True)
        spelled = "a/link/../ledger"
        by_flag = self.run_ledger("open", "--ledger-dir", spelled, "gate")
        self.assertEqual(by_flag.returncode, 0, by_flag.stderr)
        self.assertTrue((self.root / "b" / "ledger" / "gate" / "thread.json").is_file())
        self.assertFalse((self.root / "a" / "ledger").exists())
        env = dict(self.env, DEV_TRIO_LEDGER_DIR=str(self.root / spelled))
        again = self.run_ledger("open", "gate", env=env)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already open", again.stdout)
        for result in (self.run_ledger("show", env=env),
                       self.run_ledger("show", "--ledger-dir", spelled)):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([row[0] for row in self.rows(result)], ["thread", "gate"])
        self.assertFalse((self.root / "a" / "ledger").exists())

    def test_a_thread_directory_its_owner_cannot_list_is_unread_not_fatal(self):
        self.open("good")
        dark = self.open("dark")
        self.recorded(self.finding_summary("a.py:1 — needle"), thread="good")
        self.recorded(self.finding_summary("b.py:1 — needle", stem="reviewer-n-2"), thread="dark")
        dark.chmod(0o300)
        self.addCleanup(dark.chmod, 0o700)
        recall = self.cmd("recall", "--", "needle")
        self.assertEqual(recall.returncode, 3, recall.stderr)
        rows = self.rows(recall)
        self.assertEqual([row[0] for row in rows[:-1]], ["good"])
        self.assertIn("root entries not read 1", rows[-1][0])
        self.assertIn("not read: dark", recall.stderr)
        listing = self.cmd("show")
        self.assertEqual(listing.returncode, 3, listing.stderr)
        self.assertEqual([row[1] for row in self.rows(listing) if row[0] == "unread"], ["dark"])
        named = self.cmd("show", "--thread", "dark")
        self.assertEqual(named.returncode, 2, named.stderr)
        self.assertIn("chmod 700", named.stderr)

    def test_a_listed_file_that_is_gone_makes_the_read_incomplete(self):
        thread = self.open()
        kept = self.recorded(summary_doc(stem="reviewer-o-1"))
        gone = self.recorded(summary_doc(stem="reviewer-o-2"))
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", kept,
                                  "--reason", "x").returncode, 0)
        real_load = LEDGER.load_published
        cases = ((gone + ".record.json", [gone + ".record.json"], gone),
                 (kept + ".void.json", [kept + ".record.json", kept + ".void.json"], kept))
        for vanished, damaged, lost in cases:
            with self.subTest(vanished=vanished):
                def loading(path, kind, name, vanished=vanished):
                    if os.path.basename(path) == vanished:
                        raise FileNotFoundError(path)
                    return real_load(path, kind, name)

                with mock.patch.object(LEDGER, "load_published", loading):
                    files = LEDGER.ThreadFiles(str(thread), "gate")
                self.assertEqual(sorted(name for name, _reason in files.damaged), damaged)
                self.assertNotIn(lost, files.records)

    def test_a_marker_renamed_in_case_only_damages_its_record_in_every_view(self):
        thread = self.open()
        # A stem with capitals: an id that is all lowercase would equal its own
        # case-folded form, and the comparison under test would not matter.
        doc = self.finding_summary("a.py:1 — cased", stem="Reviewer-MiXed-1")
        record_id = self.recorded(doc)
        self.assertNotEqual(record_id, record_id.lower())
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", record_id,
                                  "--reason", "x").returncode, 0)
        renamed = thread / (record_id.swapcase() + ".void.json")
        (thread / (record_id + ".void.json")).rename(renamed)
        shown = self.cmd("show", "--thread", "gate")
        self.assertEqual(shown.returncode, 3, shown.stderr)
        self.assertEqual([row[1] for row in self.rows(shown) if row[0] == "damaged"],
                         [record_id + ".record.json", renamed.name])
        one = self.cmd("show", "--thread", "gate", "--record", record_id)
        self.assertEqual((one.returncode, one.stdout), (3, ""))
        recall = self.cmd("recall", "--include-void", "--", "cased")
        self.assertEqual(recall.returncode, 3, recall.stderr)
        self.assertEqual(len(recall.stdout.splitlines()), 1)
        self.assertIn("skipped damaged 1", recall.stdout)
        for result in (self.cmd("void", "--thread", "gate", "--record", record_id,
                                "--reason", "y"), self.record(doc)):
            self.assertEqual(result.returncode, 4, result.stderr)
        # The same for a record file renamed in case only: it is damage of the
        # record its old name asks for, not "no such record" and not a repeat.
        second = summary_doc(stem="Reviewer-MiXed-2")
        other = self.recorded(second)
        moved = thread / (other.swapcase() + ".record.json")
        (thread / (other + ".record.json")).rename(moved)
        one = self.cmd("show", "--thread", "gate", "--record", other)
        self.assertEqual((one.returncode, one.stdout), (3, ""))
        self.assertIn(moved.name, one.stderr)
        self.assertEqual(self.record(second).returncode, 4)
        # And for a suffix renamed in case only: the marker is still read and
        # found misnamed, and its record is damage, not an active record.
        last = self.recorded(self.finding_summary("a.py:9 — suffix", stem="reviewer-s-3"))
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", last,
                                  "--reason", "x").returncode, 0)
        (thread / (last + ".void.json")).rename(thread / (last + ".VOID.JSON"))
        recall = self.cmd("recall", "--include-void", "--", "suffix")
        self.assertEqual(recall.returncode, 3, recall.stderr)
        self.assertNotIn("a.py:9", recall.stdout)
        self.assertIn(last + ".VOID.JSON", recall.stderr)
        self.assertEqual(self.cmd("void", "--thread", "gate", "--record", last,
                                  "--reason", "y").returncode, 4)

    def test_a_stored_result_of_other_types_is_damage(self):
        self.open()
        cases = {
            "a number among the findings": lambda r: r["findings"].update(major=[42]),
            "an unknown status": lambda r: r.update(status="fine"),
            "ok without a verdict": lambda r: r.update(verdict=None),
            "findings that are a list": lambda r: r.update(findings=[]),
        }
        for number, (label, change) in enumerate(cases.items(), 1):
            with self.subTest(label):
                record_id = self.recorded(self.finding_summary(
                    "a.py:1 — typed", stem="reviewer-p-%d" % number))
                path = self.ledger / "gate" / (record_id + ".record.json")
                stored = json.loads(path.read_text())
                change(stored["result"])
                del stored["self_sha256"]
                os.chmod(path, 0o600)
                path.write_bytes(LEDGER.file_bytes(LEDGER.sealed(stored)))
                shown = self.cmd("show", "--thread", "gate")
                self.assertEqual(shown.returncode, 3, shown.stderr)
                self.assertEqual([row[1] for row in self.rows(shown) if row[0] == "damaged"],
                                 [path.name])
                recall = self.cmd("recall", "--", "")
                self.assertEqual(recall.returncode, 3, recall.stderr)
                self.assertEqual(len(recall.stdout.splitlines()), 1)
                path.unlink()

    def test_caller_text_in_a_refusal_is_escaped_too(self):
        def raw(*args):
            return process_group.run([str(SHIM), *args], cwd=self.root, env=self.env,
                                     capture_output=True, timeout=60)

        plain = raw("show", "--ledger-dir", str(self.ledger), "--", "x")
        usage = raw("show", "--ledger-dir", str(self.ledger), "--", "x\x1b[2Ky\nsecond\tline")
        self.assertEqual(usage.returncode, 2, usage.stderr)
        self.assertIn(b"x\\u001b[2Ky\\u000asecond\\u0009line", usage.stderr)
        # The same number of lines as for an argument with nothing in it.
        self.assertEqual(usage.stderr.count(b"\n"), plain.stderr.count(b"\n"))
        loose = self.root / "lo\x1b[2Kose\rdir"
        loose.mkdir(mode=0o755)
        refusal = raw("show", "--ledger-dir", str(loose))
        self.assertEqual(refusal.returncode, 2, refusal.stderr)
        self.assertIn(b"chmod 700", refusal.stderr)
        self.assertIn(b"lo\\u001b[2Kose\\u000ddir", refusal.stderr)
        for result in (usage, refusal):
            self.assertEqual([byte for byte in result.stderr
                              if (byte < 0x20 and byte != 0x0A) or byte == 0x7F], [])
        # A repair command is given only where it is the command to run:
        # escaping a quoted path that holds a backslash would name another path.
        odd = self.root / "back\\slash"
        odd.mkdir(mode=0o755)
        said = raw("show", "--ledger-dir", str(odd)).stderr.decode()
        self.assertIn("run chmod 700 on that directory", said)
        self.assertNotIn("run: chmod", said)
        tidy = self.root / "tidy"
        tidy.mkdir(mode=0o755)
        said = raw("show", "--ledger-dir", str(tidy)).stderr.decode()
        self.assertIn("run: chmod 700 " + shlex.quote(str(tidy)), said)

    def test_a_stdout_that_cannot_be_written_is_exit_1_not_a_traceback(self):
        self.open()

        # A closed stdout is given to the shim under bash, not through its
        # `#!/usr/bin/env` line: uutils env (Ubuntu 26.04) reopens it on
        # /dev/null before bash starts, so the program sees a writable stdout
        # and exits 0. GNU env and macOS env pass the closed descriptor on.
        # README.md states the limit.
        def shell(redirect, *args, via=""):
            return process_group.run(["bash", "-c", via + '"$@" ' + redirect, "_", str(SHIM), *args],
                                     cwd=self.root, env=self.env, capture_output=True, text=True,
                                     timeout=60)

        for args in (("show", "--ledger-dir", str(self.ledger)),
                     ("open", "--ledger-dir", str(self.ledger), "second"), ("--help",)):
            with self.subTest(closed=args[0]):
                result = shell(">&-", *args, via="bash ")
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("usage:", result.stderr)
                self.assertIn("stdout is closed", result.stderr)
        self.assertFalse((self.ledger / "second").exists())
        unwritable = shell("1</dev/null", "show", "--ledger-dir", str(self.ledger))
        self.assertEqual(unwritable.returncode, 1, unwritable.stderr)
        self.assertIn("cannot write to stdout", unwritable.stderr)
        self.assertNotIn("Exception ignored", unwritable.stderr)
        self.assertNotIn("Traceback", unwritable.stderr)

    @unittest.skipIf(os.getuid() == 0, "root reads any file")
    def test_an_ignore_file_that_cannot_be_read_is_a_refusal(self):
        self.open()
        ignore = self.ledger / ".gitignore"
        ignore.chmod(0o000)
        self.addCleanup(ignore.chmod, 0o600)
        for result in (self.record(), self.cmd("open", "second")):
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("one line: *", result.stderr)
            self.assertIn(str(ignore), result.stderr)
        self.assertFalse((self.ledger / "second").exists())

    def test_a_temporary_that_cannot_be_removed_is_said(self):
        self.open()
        keep = (
            "real_unlink = os.unlink\n"
            "def unlinking(path, *a, **k):\n"
            "    if str(path).endswith('.tmp'):\n"
            "        raise OSError(errno.EACCES, os.strerror(errno.EACCES))\n"
            "    return real_unlink(path, *a, **k)\n"
            "os.unlink = unlinking\n")
        left = self.child(keep, *self.record_args())
        self.assertEqual(left.returncode, 0, left.stderr)
        self.assertIn("could not remove", left.stderr)
        self.assertIn(".tmp", left.stderr)
        rows = self.rows(self.cmd("show", "--thread", "gate"))
        self.assertEqual([row[0] for row in rows], ["round", "1", "leftover"])

    def test_a_locator_must_lead_to_a_directory_as_it_is_spelled(self):
        self.open()
        summary = str(self.summary_file(summary_doc()))
        (self.root / "plain file").write_text("x")
        through_file = str(self.root / "plain file" / ".." / "the ledger")
        through_nothing = str(self.root / "no such place" / ".." / "the ledger")
        commands = (("show",), ("recall", "--", "x"),
                    ("record", "--thread", "gate", "--round", "1", "--summary", summary,
                     "--exit-status", "0"),
                    ("void", "--thread", "gate", "--record", STEM + "." + "0" * 12,
                     "--reason", "x"))
        for label, place in (("a file", through_file), ("nothing", through_nothing)):
            for args in commands + ((("open", "second"),) if label == "a file" else ()):
                with self.subTest(through=label, command=args[0]):
                    result = self.run_ledger(args[0], "--ledger-dir", place, *args[1:])
                    self.assertEqual(result.returncode, 2, result.stderr)
                    if args[0] != "open":
                        self.assertIn("there is no ledger at", result.stderr)
        self.assertEqual(self.record_files(), [])
        self.assertFalse((self.ledger / "second").exists())
        self.assertFalse((self.root / "no such place").exists())

    def test_an_entry_that_vanishes_during_a_scan_is_unread_not_fatal(self):
        self.open("good")
        self.open("other")
        self.recorded(self.finding_summary("a.py:1 — needle"), thread="good")
        self.recorded(self.finding_summary("b.py:1 — needle", stem="reviewer-t-2"), thread="other")
        ledger = str(self.ledger)
        real_listdir = os.listdir

        def phantom(place="."):
            names = real_listdir(place)
            return names + ["ghost"] if str(place) == ledger else names

        with mock.patch.object(LEDGER.os, "listdir", phantom):
            for command in (("recall", "--ledger-dir", ledger, "--", "needle"),
                            ("show", "--ledger-dir", ledger)):
                code, out, err = self.run_main(*command)
                self.assertEqual(code, 3, err)
                self.assertIn("not read: ghost", err)
        code, out, err = self.run_main("recall", "--ledger-dir", ledger, "--", "needle")
        self.assertEqual(code, 0, err)
        self.assertIn("findings matched 2", out)
        real_files = LEDGER.ThreadFiles

        def failing(place, name):
            if name == "other":
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), place)
            return real_files(place, name)

        with mock.patch.object(LEDGER, "ThreadFiles", failing):
            code, out, err = self.run_main("recall", "--ledger-dir", ledger, "--", "needle")
            self.assertEqual(code, 3, err)
            self.assertIn("not read: other", err)
            self.assertIn("findings matched 1, records searched 1, threads searched 1", out)
            self.assertIn("root entries not read 1", out)
            named = self.run_main("recall", "--ledger-dir", ledger, "--thread", "other",
                                  "--", "needle")
            self.assertEqual(named[0], 3, named[2])
            self.assertIn("not read: other", named[2])
            self.assertIn("findings matched 0, records searched 0, threads searched 0",
                          named[1])
            table = self.run_main("show", "--ledger-dir", ledger, "--thread", "other")
            self.assertEqual(table[0], 3, table[2])
            self.assertIn("not read: other", table[2])
            self.assertEqual(table[1].splitlines(), ["\t".join(LEDGER.RECORD_HEADER)])
            one = self.run_main("show", "--ledger-dir", ledger, "--thread", "other",
                                "--record", STEM + ".0123456789ab")
            self.assertEqual(one[0], 3, one[2])
            self.assertIn("not read: other", one[2])
            self.assertEqual(one[1], "")
            malformed = self.run_main("show", "--ledger-dir", ledger, "--thread", "other",
                                      "--record", "no-hex")
            self.assertEqual(malformed[0], 2, malformed[2])

    def test_a_query_and_a_title_are_read_as_utf8_in_every_locale(self):
        self.open()
        self.recorded(self.finding_summary("b.py:1 — 한글 needle"))
        # Python's own UTF-8 mode and locale coercion are off: on Linux it then
        # decodes arguments as ASCII with escapes, and the module has to undo it.
        hostile = self.ascii_env()
        recall = self.cmd("recall", "--", "한글", env=hostile)
        self.assertEqual(recall.returncode, 0, recall.stderr)
        self.assertIn("findings matched 1", recall.stdout)
        opened = self.cmd("open", "korean", "--title", "한글 제목", env=hostile)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn(["korean", "한글 제목"],
                      [[row[0], row[3]] for row in self.rows(self.cmd("show"))])

    def test_a_stored_id_of_another_form_is_damage_and_is_never_printed_raw(self):
        thread = self.open()
        record_id = self.recorded(self.finding_summary("a.py:1 — formed"))
        path = thread / (record_id + ".record.json")
        stored = json.loads(path.read_text())
        del stored["self_sha256"]
        stem = "evil\x1b[2Kstem"
        stored["inputs"]["source"]["run_stem"] = stem
        stored["inputs_sha256"] = LEDGER.digest(stored["inputs"])
        stored["record_id"] = stem + "." + stored["inputs_sha256"][:12]
        path.unlink()
        forged = thread / (stored["record_id"] + ".record.json")
        forged.write_bytes(LEDGER.file_bytes(LEDGER.sealed(stored)))
        for args in (("show", "--thread", "gate"), ("recall", "--", "formed")):
            with self.subTest(args[0]):
                result = process_group.run(
                    [str(SHIM), args[0], "--ledger-dir", str(self.ledger), *args[1:]],
                    cwd=self.root, env=self.env, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertNotIn(b"\x1b", result.stdout + result.stderr)
                self.assertNotIn(b"a.py:1", result.stdout)
                self.assertIn(b"run_stem does not have the form", result.stderr)

    def test_the_summary_is_opened_once_and_its_first_bytes_are_recorded(self):
        self.open()
        summary = str(self.summary_file(self.finding_summary("a.py:1 — first")))
        later = self.summary_file(self.finding_summary("a.py:1 — second"))
        real_open = os.open
        opens = []

        def swapped_after_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if os.fsdecode(path) == summary:
                opens.append(path)
                if len(opens) == 1:
                    # A new file under the name: a second open would read it.
                    os.replace(later, summary)
            return fd

        with mock.patch.object(LEDGER.os, "open", swapped_after_open):
            code, out, err = self.run_main(
                "record", "--ledger-dir", str(self.ledger), "--thread", "gate", "--round", "1",
                "--summary", summary, "--exit-status", "0")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(opens), 1)
        record = json.loads((self.ledger / "gate" / self.record_files()[0]).read_text())
        self.assertEqual(record["result"]["findings"]["major"], ["a.py:1 — first"])

if __name__ == "__main__":
    unittest.main()
