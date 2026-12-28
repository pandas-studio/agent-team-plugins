"""Every bash script that runs as its own process restores the default IFS first.

A fresh bash never imports IFS from the environment, but a BASH_ENV file runs
before the script and can set it. #455 put the reset in the five wrappers; #458
extends it to every regular bash file under */bin/ and to the library files
that are run as a child process rather than sourced. Each one's first commands
are its `set` line, a subshell probe that refuses a readonly IFS, and the reset.
The behavioral tests for a script's own lists live with that script's tests;
this module pins the order and the refusal for all of them, and finds the
*/bin/ files itself so that a new one without the reset fails here.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# Library files that run as their own process. Every other lib/*.sh is sourced
# and keeps its caller's IFS (#458 part 1), so lib/ is never discovered.
CHILD_LIBRARIES = (
    "debate-conductor/lib/ask-generator.sh",   # run by debate.sh
    "debate-conductor/lib/ask-critic.sh",      # run by debate.sh
    "debate-conductor/lib/prepare-view.sh",    # exec bash from team-3pane.sh
    "debate-conductor/lib/prune-views.sh",     # exec bash from team-3pane.sh
    "dev-trio/lib/ledger-helpers.sh",          # run by review_ledger.py
)

# Where exit 2 already means something to the caller.
REFUSAL_STATUS = {
    "ralph-trio/bin/stop-hook.sh": 1,            # a Stop hook's 2 blocks the stop
    "debate-conductor/bin/announce-view.sh": 0,  # a PreToolUse hook must not block
    "eval-trio/bin/eval-trio": 3,                # 2 is HOLD, 3 is ERROR
}
SILENT = {"debate-conductor/bin/announce-view.sh"}

# Scripts whose --help has no side effects and exits 0.
HELP_EXITS_ZERO = (
    "dev-trio/bin/agent-team-models.sh", "dev-trio/bin/ask-researcher.sh",
    "dev-trio/bin/ask-reviewer.sh", "dev-trio/bin/dev-trio-doctor.sh",
    "dev-trio/bin/pr-context.sh", "dev-trio/bin/repo-fact.sh", "dev-trio/bin/review-ledger.sh",
    "dev-trio/bin/team-layout.sh",
    "debate-conductor/bin/agent-team-models.sh", "debate-conductor/bin/debate.sh",
    "debate-conductor/bin/open-view.sh", "debate-conductor/bin/run-debate.sh",
    "debate-conductor/bin/team-3pane.sh",
    "ralph-trio/bin/ralph-debate.sh", "ralph-trio/bin/ralph-meta.sh",
    "ralph-trio/bin/ralph-solo.sh", "ralph-trio/bin/ralph-trio.sh",
    "spec-trio/bin/spec-coverage.sh", "spec-trio/bin/spec-trio.sh",
    "spec-forge/bin/spec-forge", "eval-trio/bin/eval-trio",
)
RESET = "IFS=$' \\t\\n'"
SET_LINE = re.compile(r"^set -(e?uo pipefail|u)$")


def bin_scripts():
    # Tracked files only: a local tool or a virtualenv under some */bin/ is
    # not ours, and the refusal test runs every file found here. An inherited
    # GIT_DIR or GIT_INDEX_FILE would list another repository's files (#477).
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        listed = process_group.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--", "*/bin/*"], env=env,
            capture_output=True, check=True, timeout=30).stdout.decode().split("\0")
    except (OSError, subprocess.SubprocessError) as error:
        raise unittest.SkipTest(f"no git file list to discover */bin/ from: {error}")
    found = []
    for rel in sorted(filter(None, listed)):
        path = ROOT / rel
        if rel.count("/") != 2 or path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as handle:
            first = handle.readline()
        if first.startswith(b"#!") and b"bash" in first:
            found.append(path.relative_to(ROOT).as_posix())
    return found


def scripts():
    return bin_scripts() + list(CHILD_LIBRARIES)


def name_of(path):
    base = path.rsplit("/", 1)[-1]
    return base[:-3] if base.endswith(".sh") else base


# The hooks read their event before refusing: the host writes it to stdin and
# must never meet a closed pipe.
HOOKS = {"ralph-trio/bin/stop-hook.sh", "debate-conductor/bin/announce-view.sh"}
# `command -p` finds cat under any PATH; a read loop would assign REPLY,
# which a BASH_ENV can make readonly too.
DRAIN = "  [ -t 0 ] || command -p cat >/dev/null 2>&1 || :  # never leave the host a closed pipe"


def prologue(path):
    """The code lines that must follow the `set` line, in order."""
    status = REFUSAL_STATUS.get(path, 2)
    # `|| :`: a closed stderr must not turn the refusal into set -e's exit 1.
    message = f'echo "{name_of(path)}: IFS is readonly; refusing to run" >&2 || :'
    if path in HOOKS:
        refuse = f"  exit {status}" if path in SILENT else f"  {message}; exit {status}"
        return ["( IFS=x ) 2>/dev/null || {", DRAIN, refuse, "}", RESET]
    return [f"( IFS=x ) 2>/dev/null || {{ {message}; exit {status}; }}", RESET]


def has_prologue(path):
    lines = (ROOT / path).read_text().splitlines()
    code = [line for line in lines[1:]
            if line.strip() and not line.lstrip().startswith("#")]
    want = prologue(path)
    return (lines[0].startswith("#!") and bool(code) and bool(SET_LINE.match(code[0]))
            and code[1:1 + len(want)] == want), code


def shells():
    found = ("/bin/bash", shutil.which("bash"))
    return tuple(dict.fromkeys(s for s in found if s and os.path.exists(s)))


class IfsResetTests(unittest.TestCase):
    def test_discovery_finds_the_known_scripts(self):
        found = scripts()
        # 30 under */bin/ and 5 child-process libraries at the time of #458.
        self.assertGreaterEqual(len(found), 35, found)
        for path in ("spec-trio/bin/spec-coverage.sh", "debate-conductor/bin/debate.sh",
                     "dev-trio/bin/ask-reviewer.sh", *REFUSAL_STATUS, *HELP_EXITS_ZERO):
            self.assertIn(path, found)

    def test_set_probe_and_reset_come_first(self):
        for path in scripts():
            with self.subTest(path=path):
                ok, code = has_prologue(path)
                self.assertRegex(code[0], SET_LINE)
                self.assertEqual(code[1:1 + len(prologue(path))], prologue(path))
                self.assertTrue(ok)

    def test_a_readonly_ifs_is_refused_before_anything_runs(self):
        # A script whose guard went missing would run for real, so the child
        # gets nothing to run with: an empty PATH and a scratch HOME and cwd.
        with tempfile.TemporaryDirectory() as tmp:
            readonly = Path(tmp) / "readonly.bash_env"
            readonly.write_text("readonly IFS=\n")
            empty_path = Path(tmp) / "path"
            empty_path.mkdir()
            home = Path(tmp) / "home"
            home.mkdir()
            env = {"PATH": str(empty_path), "HOME": str(home), "TMPDIR": tmp,
                   "BASH_ENV": str(readonly)}
            for shell in shells():
                for path in scripts():
                    with self.subTest(shell=shell, path=path):
                        # Run nothing whose guard is not in place.
                        self.assertTrue(has_prologue(path)[0], path)
                        result = process_group.run(
                            [shell, str(ROOT / path), "--help"], cwd=home, env=env,
                            stdin=subprocess.DEVNULL, text=True, capture_output=True,
                            timeout=20)
                        stderr = ("" if path in SILENT else
                                  f"{name_of(path)}: IFS is readonly; refusing to run\n")
                        self.assertEqual(
                            (result.returncode, result.stdout, result.stderr),
                            (REFUSAL_STATUS.get(path, 2), "", stderr))
                        self.assertEqual(sorted(os.listdir(home)), [])

    def test_a_closed_descriptor_keeps_the_refusal_status(self):
        # Under set -e a failing echo (stderr closed) or drain (stdin closed)
        # would end the refusal with exit 1 instead of its own status.
        with tempfile.TemporaryDirectory() as tmp:
            readonly = Path(tmp) / "readonly.bash_env"
            readonly.write_text("readonly IFS=\n")
            empty_path = Path(tmp) / "path"
            empty_path.mkdir()
            home = Path(tmp) / "home"
            home.mkdir()
            env = {"PATH": str(empty_path), "HOME": str(home), "TMPDIR": tmp,
                   "BASH_ENV": str(readonly)}
            for closed in (0, 2):
                for path in scripts():
                    with self.subTest(closed=closed, path=path):
                        self.assertTrue(has_prologue(path)[0], path)
                        result = process_group.run(
                            ["/bin/bash", str(ROOT / path), "--help"], cwd=home, env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=20,
                            preexec_fn=lambda fd=closed: os.close(fd))
                        self.assertEqual((result.returncode, result.stdout),
                                         (REFUSAL_STATUS.get(path, 2), b""))
                        self.assertEqual(sorted(os.listdir(home)), [])

    def test_the_probe_refuses_nothing_without_the_file(self):
        env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
        env["DEV_TRIO_PM_HOST"] = "claude"
        with tempfile.TemporaryDirectory() as tmp:
            for shell in shells():
                for path in HELP_EXITS_ZERO:
                    with self.subTest(shell=shell, path=path):
                        result = process_group.run(
                            [shell, str(ROOT / path), "--help"], cwd=tmp, env=env,
                            stdin=subprocess.DEVNULL, text=True, capture_output=True,
                            timeout=20)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertNotIn("IFS is readonly", result.stderr)

    def test_a_refusing_hook_still_reads_its_whole_event(self):
        # A host that writes more than a pipe buffer must not meet EPIPE.
        event = ("x" * 1023 + "\n") * 1024
        # The second file also makes REPLY readonly, which a `read` drain
        # would assign on every line.
        bash_envs = ("readonly IFS=\n", "readonly IFS=; readonly REPLY=\n")
        with tempfile.TemporaryDirectory() as tmp:
            for index, path in ((i, p) for i in range(len(bash_envs)) for p in sorted(HOOKS)):
                with self.subTest(path=path, bash_env=bash_envs[index]):
                    readonly = Path(tmp) / f"readonly-{index}.bash_env"
                    readonly.write_text(bash_envs[index])
                    env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "BASH_ENV": str(readonly)}
                    out, err = Path(tmp) / "out", Path(tmp) / "err"
                    with out.open("w") as stdout_file, err.open("w") as stderr_file:
                        proc = subprocess.Popen(
                            ["/bin/bash", str(ROOT / path)], cwd=tmp, env=env,
                            stdin=subprocess.PIPE, stdout=stdout_file, stderr=stderr_file,
                            text=True, start_new_session=True)
                    broken = []

                    def write():
                        try:
                            proc.stdin.write(event)
                            proc.stdin.close()
                        except BrokenPipeError as error:
                            broken.append(error)

                    writer = threading.Thread(target=write, daemon=True)
                    writer.start()
                    # A hook that stalls is killed with its group on the timeout,
                    # and that also ends a write blocked on the full pipe.
                    process_group.wait(proc, timeout=20)
                    writer.join(timeout=20)
                    self.assertFalse(writer.is_alive())
                    self.assertEqual(broken, [],
                                     f"{path} closed its stdin before reading the event")
                    stdout, stderr = out.read_text(), err.read_text()
                    expected = ("" if path in SILENT else
                                f"{name_of(path)}: IFS is readonly; refusing to run\n")
                    self.assertEqual((proc.returncode, stdout, stderr),
                                     (REFUSAL_STATUS[path], "", expected))

    def test_ralph_solo_help_is_the_header_only(self):
        env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
        result = process_group.run(
            ["bash", str(ROOT / "ralph-trio/bin/ralph-solo.sh"), "--help"], env=env,
            stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        help_lines = result.stderr.splitlines()
        self.assertTrue(help_lines[-1].startswith("#   latest-ralph.log"), help_lines[-1])
        self.assertFalse(any(line.startswith("set -") for line in help_lines))
        self.assertNotIn("IFS", result.stderr)


if __name__ == "__main__":
    unittest.main()
