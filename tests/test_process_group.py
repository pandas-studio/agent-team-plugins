"""tests/process_group.py, and the rule that test modules end their children through it (#453)."""

import ast
import contextlib
import os
from pathlib import Path
import platform
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

TESTS = Path(__file__).resolve().parent

# A shell that outlived both `bash -c`'s death and SIGTERM in #451: it ignores TERM, so
# only a SIGKILL of the whole group stops it. It beats 150 times, about 30 s, so a
# failing run leaves nothing for long.
HEARTBEAT = ("( trap '' TERM; i=0; while [ $i -lt 150 ]; do i=$((i+1)); "
             'echo $i > "$BEAT.t" && mv "$BEAT.t" "$BEAT"; sleep 0.2; done ) &\n')

# A descendant in a session of its own keeps the call's stdout and stderr open for 15 s.
# A group kill does not reach it, so only a cleanup that does not drain the pipes returns
# before it exits. It marks $HELD once it has left the group.
HOLDER = (shlex.quote(sys.executable) + " -c " + shlex.quote(
    "import os, time; os.setsid(); open(os.environ['HELD'], 'w').close(); time.sleep(15)")
    + " &\n")

# HOLDER for process_group.run, whose timeout can start up to 10 s after the holder: it
# outlives that wait plus the 10 s bound, so a cleanup that drains the pipes still fails.
LONG_HOLDER = HOLDER.replace("time.sleep(15)", "time.sleep(30)")
assert LONG_HOLDER != HOLDER

# Every `os.killpg` in tests/**/*.py outside process_group.py, by (file, enclosing
# function): each sends the signal a test is about, already ignores both errors, or
# kills tmux viewers that are not the test's children. A child that a test merely has to
# get rid of is ended through process_group.
KILLPG_ALLOWED = {
    ("process_group.py", "_kill"): 1,
    # The signal under test, sent while the child is held and not yet reaped.
    ("test_debate_answers.py", "test_cancellation_removes_native_capture_without_publishing_it"): 1,
    ("test_debate_conductor_hosts.py", "test_killed_run_leaves_a_start_with_no_end_and_the_round_reruns"): 1,
    ("test_dev_trio_hosts.py", "test_research_denial_snapshot_is_removed_on_term"): 1,
    ("test_dev_trio_hosts.py", "test_pr_context_group_signal_ends_the_script_and_gh"): 1,
    ("test_research_diagnostics.py", "run_helper"): 1,
    # Already ignores ProcessLookupError and PermissionError.
    ("test_here_layout.py", "kill_group"): 1,
    ("test_debate_viewer_controls.py", "end_viewer"): 1,
    ("test_dashboard_controls.py", "end_dashboard"): 1,
    # Viewers in tmux panes, not children of the test: tmux or init reaps them.
    ("test_debate_views.py", "stop_server"): 1,
    # This module's own checks of os.killpg.
    ("test_process_group.py", "test_a_killpg_error_is_ignored_and_the_original_exception_escapes"): 1,
    ("test_process_group.py", "test_end_reaps_an_exited_leader_quietly"): 1,
}


def killpg_references():
    """{(file, enclosing function): count} of `os.killpg` references in tests/**/*.py."""
    found = {}
    for path in sorted(TESTS.rglob("*.py")):
        tree = ast.parse(path.read_text(), str(path))

        def visit(node, function):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if (isinstance(node, ast.Attribute) and node.attr == "killpg"
                    and isinstance(node.value, ast.Name) and node.value.id == "os"):
                key = (str(path.relative_to(TESTS)), function)
                found[key] = found.get(key, 0) + 1
            for child in ast.iter_child_nodes(node):
                visit(child, function)

        visit(tree, None)
    return found


# The same for the Python in tests/**/*.sh heredocs, as `os.killpg` occurrences per file. A
# count says nothing about order: before raising one, check that the new call cannot run
# after its child was reaped (#466).
SHELL_KILLPG_ALLOWED = {
    # The interrupt under test, sent before the wait.
    "smoke-hardening/40-workers.sh": 1,
    # The signal under test, and four failure cleanups of a child not yet reaped.
    "smoke-hardening/60-viewer.sh": 5,
}


def shell_killpg_references():
    """{file: count} of `os.killpg` in tests/**/*.sh."""
    counts = {str(path.relative_to(TESTS)): path.read_text().count("os.killpg")
              for path in sorted(TESTS.rglob("*.sh"))}
    return {name: count for name, count in counts.items() if count}


# Every `subprocess.run` with a `timeout=` keyword in tests/**/*.py, by (file, enclosing
# function). A timed call goes through process_group.run, which kills the whole group on a
# timeout; subprocess.run kills only the direct child (#453). `exited()`'s `ps` starts
# nothing of its own.
TIMED_RUN_ALLOWED = {
    ("process_group.py", "exited"): 1,
}


def timed_run_references():
    """{(file, enclosing function): count} of timed `subprocess.run` calls in tests/**/*.py."""
    found = {}
    for path in sorted(TESTS.rglob("*.py")):
        tree = ast.parse(path.read_text(), str(path))

        def visit(node, function):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node.name
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run" and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                    and any(keyword.arg == "timeout" for keyword in node.keywords)):
                key = (str(path.relative_to(TESTS)), function)
                found[key] = found.get(key, 0) + 1
            for child in ast.iter_child_nodes(node):
                visit(child, function)

        visit(tree, None)
    return found


@contextlib.contextmanager
def without_waitid():
    """process_group.exited() as on macOS before Python 3.13, where os.waitid is missing."""
    if not hasattr(os, "waitid"):
        yield
        return
    saved = os.waitid
    del os.waitid
    try:
        yield
    finally:
        os.waitid = saved


# exited()'s two ways of looking: os.waitid where it exists, `ps` everywhere.
EXITED_BRANCHES = ((("waitid", contextlib.nullcontext),) if hasattr(os, "waitid") else ()) + (
    ("ps", without_waitid),)


class ProcessGroupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.beat, self.held = self.root / "beat", self.root / "held"

    def start(self, script, stdin=subprocess.DEVNULL, leader_waits=True):
        proc = subprocess.Popen(
            ["/bin/bash", "-c", script + ("wait\n" if leader_waits else "")], stdin=stdin,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            env=dict(os.environ, BEAT=str(self.beat), HELD=str(self.held)))
        self.addCleanup(process_group.end, proc)
        return proc

    def await_path(self, path, what):
        deadline = time.monotonic() + 10
        while not path.exists():
            self.assertLess(time.monotonic(), deadline, what)
            time.sleep(0.05)

    def await_beat(self):
        self.await_path(self.beat, "the heartbeat never started")

    def await_exit_unreaped(self, proc):
        """Until proc is a zombie: exited, and not reaped, since nothing waited for it."""
        deadline = time.monotonic() + 10
        while subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)], capture_output=True,
                             text=True).stdout.strip()[:1] != "Z":
            self.assertLess(time.monotonic(), deadline, "the leader did not exit")
            time.sleep(0.05)
        self.assertIsNone(proc.returncode)

    def assert_beat_stopped(self):
        time.sleep(0.2)  # a killed mv may still have settled the last beat
        first = self.beat.read_text()
        # Below 150: the call did not just wait for the heartbeat to finish.
        self.assertIn(int(first), range(1, 150))
        time.sleep(1)
        self.assertEqual(self.beat.read_text(), first, "a process of the group is still beating")

    def test_a_timeout_kills_the_whole_group(self):
        proc = self.start(HEARTBEAT)
        self.await_beat()
        with self.assertRaises(subprocess.TimeoutExpired):
            process_group.communicate(proc, timeout=3)
        self.assertIsNotNone(proc.returncode)
        self.assert_beat_stopped()
        proc.stdout.close()
        proc.stderr.close()

    def test_a_timeout_returns_while_a_process_outside_the_group_holds_the_pipes(self):
        proc = self.start(HEARTBEAT + HOLDER)
        self.await_beat()
        self.await_path(self.held, "the pipe holder never left the group")
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            process_group.communicate(proc, timeout=3)
        self.assertLess(time.monotonic() - started, 10, "the cleanup waited for the pipes")
        self.assert_beat_stopped()
        proc.stdout.close()
        proc.stderr.close()

    def test_wait_kills_the_whole_group_with_stdin_still_open(self):
        proc = self.start(HEARTBEAT, stdin=subprocess.PIPE)
        self.await_beat()
        with self.assertRaises(subprocess.TimeoutExpired):
            process_group.wait(proc, timeout=3)
        self.assertIsNotNone(proc.returncode)
        self.assertFalse(proc.stdin.closed)
        self.assert_beat_stopped()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()

    def test_an_interrupt_kills_the_whole_group_and_escapes(self):
        # Only the exception path: a child in its own session gets no terminal SIGINT,
        # so the ^C reaches the test process alone, as here.
        for name in ("communicate", "wait"):
            with self.subTest(name):
                self.beat.unlink(missing_ok=True)
                proc = self.start(HEARTBEAT)
                self.await_beat()
                real_wait = proc.wait
                calls = []

                def interrupted(*args, **kwargs):
                    calls.append(args)
                    if len(calls) == 1:
                        raise KeyboardInterrupt
                    return real_wait()

                with mock.patch.object(proc, name, side_effect=interrupted):
                    with self.assertRaises(KeyboardInterrupt):
                        getattr(process_group, name)(proc)
                self.assertIsNotNone(proc.returncode)
                self.assert_beat_stopped()
                proc.stdout.close()
                proc.stderr.close()

    def test_a_killpg_error_is_ignored_and_the_original_exception_escapes(self):
        real_killpg = os.killpg
        for error in (PermissionError, ProcessLookupError):
            with self.subTest(error.__name__):
                proc = self.start("sleep 30 &\n")

                def failing(pid, sig):
                    real_killpg(pid, sig)  # the group still goes, so the test cannot hang
                    raise error

                with mock.patch.object(process_group.os, "killpg", side_effect=failing) as sent:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        process_group.communicate(proc, timeout=0.5)
                sent.assert_called_once_with(proc.pid, signal.SIGKILL)
                self.assertEqual(proc.returncode, -signal.SIGKILL)
                proc.stdout.close()
                proc.stderr.close()

    def test_end_kills_what_an_exited_leader_left_behind(self):
        # The leader's pid, so the group id, stays reserved until it is reaped: end() must
        # not poll() it first, or the heartbeat it left would keep going.
        proc = self.start(HEARTBEAT, leader_waits=False)
        self.await_beat()
        self.await_exit_unreaped(proc)
        process_group.end(proc)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)
        self.assert_beat_stopped()

    def test_an_error_after_the_child_is_reaped_escapes_without_a_signal(self):
        # communicate() reaps the child before it decodes the output.
        proc = subprocess.Popen(["printf", "\\377"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, encoding="utf-8", start_new_session=True)
        with mock.patch.object(process_group.os, "killpg") as sent:
            with self.assertRaises(UnicodeDecodeError):
                process_group.communicate(proc, timeout=10)
        self.assertEqual(proc.returncode, 0)
        sent.assert_not_called()
        proc.stdout.close()

    def test_end_signals_nothing_once_the_child_is_reaped(self):
        proc = subprocess.Popen(["true"], start_new_session=True)
        proc.wait()
        with mock.patch.object(process_group.os, "killpg") as sent:
            process_group.end(proc)
        sent.assert_not_called()

    def test_end_reaps_an_exited_leader_quietly(self):
        # macOS answers EPERM for killpg on a group whose only member is the exited,
        # unreaped leader (#452); Linux succeeds. end() must take both.
        proc = subprocess.Popen(["true"], start_new_session=True)
        self.addCleanup(process_group.end, proc)
        self.await_exit_unreaped(proc)
        try:
            os.killpg(proc.pid, 0)
            eperm = False
        except PermissionError:
            eperm = True
        process_group.end(proc)
        self.assertEqual(proc.returncode, 0)
        if platform.system() == "Darwin" and not eperm:
            self.skipTest("this macOS did not answer EPERM for a group of one zombie")

    def test_exited_is_false_while_the_child_runs(self):
        proc = self.start("sleep 30\n")
        for branch, context in EXITED_BRANCHES:
            with self.subTest(branch), context():
                self.assertFalse(process_group.exited(proc))
        self.assertIsNone(proc.returncode)

    def test_exited_leaves_the_leader_unreaped_for_the_group_kill(self):
        # poll() here would reap the leader, and end() would then spare the heartbeat.
        for branch, context in EXITED_BRANCHES:
            with self.subTest(branch), context():
                self.beat.unlink(missing_ok=True)
                proc = self.start(HEARTBEAT + "exit 3\n", leader_waits=False)
                self.await_beat()
                deadline = time.monotonic() + 10
                while not process_group.exited(proc):
                    self.assertLess(time.monotonic(), deadline, "the leader did not exit")
                    time.sleep(0.05)
                # A second look still sees it, and the status is still there to collect:
                # a check that consumed it would leave returncode at 0, not 3.
                self.assertTrue(process_group.exited(proc))
                self.assertIsNone(proc.returncode)
                process_group.end(proc)
                self.assertEqual(proc.returncode, 3)
                self.assert_beat_stopped()
                self.assertTrue(process_group.exited(proc))

    def test_wait_exited_leaves_the_leader_unreaped_for_the_group_kill(self):
        # wait() here would reap the leader, and kill() would then spare the heartbeat.
        for branch, context in EXITED_BRANCHES:
            with self.subTest(branch), context():
                self.beat.unlink(missing_ok=True)
                proc = self.start(HEARTBEAT + "sleep 0.5\nexit 3\n", leader_waits=False)
                self.await_beat()
                process_group.wait_exited(proc, timeout=10)
                # Looked at once, so a wait that returned early fails here.
                self.assertTrue(process_group.exited(proc))
                self.assertIsNone(proc.returncode)
                process_group.kill(proc)
                self.assertEqual(proc.returncode, 3)
                self.assert_beat_stopped()
                process_group.wait_exited(proc, timeout=0)  # already reaped: returns at once

    def test_wait_exited_kills_the_whole_group_on_a_timeout(self):
        for branch, context in EXITED_BRANCHES:
            with self.subTest(branch), context():
                self.beat.unlink(missing_ok=True)
                proc = self.start(HEARTBEAT)
                self.await_beat()
                with self.assertRaises(subprocess.TimeoutExpired):
                    process_group.wait_exited(proc, timeout=1)
                self.assertEqual(proc.returncode, -signal.SIGKILL)
                self.assert_beat_stopped()

    def test_wait_exited_kills_the_whole_group_on_an_interrupt(self):
        proc = self.start(HEARTBEAT)
        self.await_beat()
        with mock.patch.object(process_group, "exited", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                process_group.wait_exited(proc, timeout=10)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        self.assert_beat_stopped()

    def test_exited_raises_when_ps_does_not_answer(self):
        proc = self.start("sleep 30\n")
        answers = {
            "no row": subprocess.CompletedProcess([], 1, "", ""),
            "empty row": subprocess.CompletedProcess([], 0, " \n", ""),
            "timeout": subprocess.TimeoutExpired(["ps"], 5),
        }
        for name, answer in answers.items():
            with self.subTest(name), without_waitid():
                kwargs = {"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}
                with mock.patch.object(process_group.subprocess, "run", **kwargs):
                    with self.assertRaises((RuntimeError, subprocess.TimeoutExpired)):
                        process_group.exited(proc)
        self.assertIsNone(proc.returncode)

    def test_test_modules_end_their_children_through_process_group(self):
        self.assertEqual(killpg_references(), KILLPG_ALLOWED)
        self.assertEqual(shell_killpg_references(), SHELL_KILLPG_ALLOWED)

    def test_timed_calls_go_through_process_group_run(self):
        self.assertEqual(timed_run_references(), TIMED_RUN_ALLOWED)


class RunTests(unittest.TestCase):
    """process_group.run(): subprocess.run's contract, with the whole group ended."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.beat, self.held = self.root / "beat", self.root / "held"
        self.env = dict(os.environ, BEAT=str(self.beat), HELD=str(self.held))
        self.ready_at = time.monotonic()  # timeout_after() moves it to when the fixture is up

    def python(self, code, **kwargs):
        return process_group.run([sys.executable, "-c", code], **kwargs)

    def assert_beat_stopped(self):
        ProcessGroupTests.assert_beat_stopped(self)

    @contextlib.contextmanager
    def timeout_after(self, *paths):
        """run()'s communicate() timeout starts only once every path exists, so a slow
        start under load cannot fail the test: the start has its own 10 s deadline."""
        real = process_group.communicate

        def ready_then_communicate(proc, input=None, timeout=None):
            deadline = time.monotonic() + 10
            try:
                while not all(path.exists() for path in paths):
                    if time.monotonic() > deadline:
                        self.fail(f"the fixture never got ready: {[str(p) for p in paths]}")
                    time.sleep(0.05)
                # Ready, but past the deadline (the parent was held up): the 30 s holder
                # could then fit the bound, so the run proves nothing.
                if time.monotonic() > deadline:
                    self.fail("the fixture got ready only after the 10 s deadline")
            except BaseException:
                # The real communicate() has not taken over yet: end the group here,
                # also on ^C.
                process_group.kill(proc)
                raise
            self.ready_at = time.monotonic()
            return real(proc, input, timeout=timeout)

        with mock.patch.object(process_group, "communicate", ready_then_communicate):
            yield

    def test_a_timeout_kills_the_whole_group(self):
        script = HEARTBEAT + "wait\n"
        with self.timeout_after(self.beat), self.assertRaises(subprocess.TimeoutExpired):
            process_group.run(["/bin/bash", "-c", script], env=self.env,
                              capture_output=True, text=True, timeout=3)
        self.assert_beat_stopped()

    def test_a_timeout_returns_and_closes_the_pipes_a_process_outside_the_group_holds(self):
        made = []

        class RecordingPopen(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                made.append(self)

        script = HEARTBEAT + LONG_HOLDER + "wait\n"
        with mock.patch.object(process_group.subprocess, "Popen", RecordingPopen):
            with self.timeout_after(self.beat, self.held), \
                    self.assertRaises(subprocess.TimeoutExpired):
                process_group.run(["/bin/bash", "-c", script], env=self.env,
                                  capture_output=True, text=True, timeout=3)
        # The holder keeps the pipes open for 30 s from at most 10 s before ready_at.
        self.assertLess(time.monotonic() - self.ready_at, 10, "the cleanup waited for the pipes")
        self.assert_beat_stopped()
        self.assertEqual(len(made), 1)
        self.assertIsNotNone(made[0].returncode)
        self.assertTrue(made[0].stdout.closed and made[0].stderr.closed,
                        "the parent's pipe ends were left open")

    def test_a_timeout_carries_the_output_so_far(self):
        printed = self.root / "printed"
        code = ("import os, time; print('partial', flush=True); "
                "open(os.environ['PRINTED'], 'w').close(); time.sleep(30)")
        with self.timeout_after(printed), \
                self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.python(code, env=dict(os.environ, PRINTED=str(printed)),
                        capture_output=True, text=True, timeout=3)
        self.assertIn(b"partial", caught.exception.stdout)

    def test_a_completed_call_matches_subprocess_run(self):
        code = ("import sys; print(sys.stdin.read().upper()); "
                "print('err', file=sys.stderr); sys.exit(3)")
        args = [sys.executable, "-c", code]
        result = process_group.run(args, input="hi", capture_output=True, text=True, timeout=10)
        expected = subprocess.run(args, input="hi", capture_output=True, text=True)
        for field in ("args", "returncode", "stdout", "stderr"):
            self.assertEqual(getattr(result, field), getattr(expected, field), field)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (3, "HI\n", "err\n"))

    def test_check_raises_with_the_output(self):
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self.python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(4)",
                        capture_output=True, text=True, check=True, timeout=10)
        self.assertEqual((caught.exception.returncode, caught.exception.output,
                          caught.exception.stderr), (4, "out\n", "err\n"))
        self.assertEqual(self.python("pass", check=True, timeout=10).returncode, 0)

    def test_the_child_leads_a_session_of_its_own(self):
        result = self.python("import os; print(os.getsid(0) == os.getpid() == os.getpgrp())",
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(result.stdout, "True\n")

    def test_arguments_subprocess_run_refuses_are_refused(self):
        with self.assertRaises(ValueError):
            self.python("pass", input="x", stdin=subprocess.DEVNULL, timeout=10)
        with self.assertRaises(ValueError):
            self.python("pass", capture_output=True, stdout=subprocess.DEVNULL, timeout=10)
        with self.assertRaises(TypeError):
            self.python("pass", start_new_session=False, timeout=10)
        with self.assertRaises(TypeError):
            process_group.run([sys.executable, "-c", "pass"])  # no timeout


if __name__ == "__main__":
    unittest.main()
