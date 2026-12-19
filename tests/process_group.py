"""End a test's child process together with everything it started.

Imported by the test modules (not itself a test module); they put this directory on
`sys.path` first, so it loads whether the suite is discovered or a module is run alone.

The child must have been started with `start_new_session=True`, so that its pid is also
its process group's id. `subprocess.run(timeout=)` kills only the direct child: a
descendant that traps or ignores TERM keeps running, reparented to init or launchd (#451).
And a child in a session of its own does not get the terminal's SIGINT, while
`Popen.__exit__` does not kill on KeyboardInterrupt, so ^C has to be handled here too.

Nothing here signals a child that has already been reaped: its pid, and so the group
id, may then name an unrelated group. Known limits that follow from it:
- A caller that reaped the child earlier (a readiness loop calling `poll()`) leaves any
  descendant still running.
- On KeyboardInterrupt, CPython's own `communicate()` and `wait()` wait up to 0.25 s for
  the child and may reap it before the exception gets here; its descendants are then
  left running too.
"""

import os
import signal


def _kill(proc):
    """SIGKILL proc's process group. A group that is gone is not an error."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # macOS answers EPERM for a group whose only member is the exited, unreaped leader.
        pass


def _kill_unreaped(proc):
    if proc.returncode is None:
        _kill(proc)
        # wait(), not communicate(): a descendant that left the group would hold the
        # pipes open forever.
        proc.wait()


def end(proc):
    """Kill proc's process group and reap proc, unless proc has already been reaped,
    then close the parent's ends of proc's pipes."""
    _kill_unreaped(proc)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def communicate(proc, input=None, timeout=None):
    """proc.communicate(), killing the whole group on a timeout, ^C or any other error."""
    try:
        return proc.communicate(input, timeout=timeout)
    except BaseException:
        _kill_unreaped(proc)
        raise


def wait(proc, timeout=None):
    """proc.wait(), killing the whole group on a timeout, ^C or any other error."""
    try:
        return proc.wait(timeout=timeout)
    except BaseException:
        _kill_unreaped(proc)
        raise
