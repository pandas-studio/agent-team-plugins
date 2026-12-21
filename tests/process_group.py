"""End a test's child process together with everything it started.

Imported by the test modules (not itself a test module); they put this directory on
`sys.path` first, so it loads whether the suite is discovered or a module is run alone.

The child must have been started with `start_new_session=True`, so that its pid is also
its process group's id; `run()` does that itself and stands in for a timed
`subprocess.run`. `subprocess.run(timeout=)` kills only the direct child: a descendant
that traps or ignores TERM keeps running, reparented to init or launchd (#451).
And a child in a session of its own does not get the terminal's SIGINT, while
`Popen.__exit__` does not kill on KeyboardInterrupt, so ^C has to be handled here too.

Nothing here signals a child that has already been reaped: its pid, and so the group
id, may then name an unrelated group. So a caller that waits for such a child to get
ready checks it with `exited()`, never `poll()`: `poll()` reaps an exited child, and its
descendants are then left running. Known limits that follow from the same rule:
- `Popen.send_signal()` calls `poll()` first, so a child that exited before a test
  signals it is reaped there.
- On KeyboardInterrupt, CPython's own `communicate()` and `wait()` wait up to 0.25 s for
  the child and may reap it before the exception gets here.
- ^C between the fork and the end of the exec escapes `run()` and the Popen sites alike:
  CPython's Popen constructor closes the pipes and re-raises without killing the child,
  and no Popen object comes back to kill it with. That child, in a session of its own,
  also misses the terminal's SIGINT.
In all these cases the child's descendants are left running.
"""

import os
import signal
import subprocess
import time


def _kill(proc):
    """SIGKILL proc's process group. A group that is gone is not an error."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # macOS answers EPERM for a group whose only member is the exited, unreaped leader.
        pass


def exited(proc):
    """True once proc has exited, without reaping it, so its group can still be killed."""
    if proc.returncode is not None:
        return True
    if hasattr(os, "waitid"):
        return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    # macOS before Python 3.13 has no os.waitid. An exited, unreaped child is a zombie,
    # and an unreaped child always has a row, so no row means the check itself failed.
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(proc.pid)],
                            capture_output=True, text=True, timeout=5)
    stat = result.stdout.strip()
    if result.returncode != 0 or not stat:
        raise RuntimeError(f"ps found no row for unreaped pid {proc.pid}: "
                           f"rc {result.returncode}, {result.stderr.strip()!r}")
    return stat.startswith("Z")


def wait_exited(proc, timeout):
    """Wait until proc has exited, without reaping it, so that its group can still be
    listed and killed: follow it with kill() or end(). On a timeout, ^C or any other error
    the whole group is killed, as in wait(). An exited() whose `ps` hangs can add that
    call's own 5 s to the timeout."""
    try:
        deadline = time.monotonic() + timeout
        delay = 0.0005
        while not exited(proc):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(proc.args, timeout)
            delay = min(delay * 2, remaining, 0.05)
            time.sleep(delay)
    except BaseException:
        kill(proc)
        raise


def kill(proc):
    """Kill proc's process group and reap proc, unless proc has already been reaped.
    The parent's ends of proc's pipes stay open, for a caller that still reads them.

    Also safe for an exited child that was not started in a session of its own: while it
    is unreaped, its pid can name no group but one the child itself started."""
    if proc.returncode is None:
        _kill(proc)
        # wait(), not communicate(): a descendant that left the group would hold the
        # pipes open forever.
        proc.wait()


def end(proc):
    """Kill proc's process group and reap proc, unless proc has already been reaped,
    then close the parent's ends of proc's pipes."""
    kill(proc)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def communicate(proc, input=None, timeout=None):
    """proc.communicate(), killing the whole group on a timeout, ^C or any other error."""
    try:
        return proc.communicate(input, timeout=timeout)
    except BaseException:
        kill(proc)
        raise


def run(args, *, timeout, input=None, capture_output=False, check=False, **kwargs):
    """subprocess.run() with the child in a session of its own, so that a timeout, ^C or
    any other error kills the whole group, not just the child. For a call with a timeout
    in a test; `start_new_session` is always on, so the child has no controlling terminal."""
    if "start_new_session" in kwargs:
        raise TypeError("process_group.run always starts the child in a new session")
    if input is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used.")
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    # `with`, as in subprocess.run: the parent's pipe ends are closed on every path, which
    # kill() leaves to its caller.
    with subprocess.Popen(args, start_new_session=True, **kwargs) as proc:
        stdout, stderr = communicate(proc, input, timeout=timeout)
        returncode = proc.poll()
    if check and returncode:
        raise subprocess.CalledProcessError(returncode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, returncode, stdout, stderr)


def wait(proc, timeout=None):
    """proc.wait(), killing the whole group on a timeout, ^C or any other error."""
    try:
        return proc.wait(timeout=timeout)
    except BaseException:
        kill(proc)
        raise
