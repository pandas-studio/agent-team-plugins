"""dev-trio's dashboard.sh on a real pty: keys, signals during the key wait, stdin at EOF."""
import errno
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group

PLUGIN = Path(__file__).resolve().parents[1] / 'dev-trio'
SHOW_CURSOR = b'\x1b[?25h'
FRAME = b'controls:'


class DashboardControlsTests(unittest.TestCase):
    # The whole line, so that a note goes before the statement the read is part of.
    KEY_WAIT = re.compile(r'^.*IFS= read -rs -t 1 -n 1 KEY.*$', re.M)
    KEY_USE = re.compile(r'^  case "\$KEY" in$', re.M)

    def setUp(self):
        git_isolation.isolate(self)
        self.addCleanup(os.umask, os.umask(0o022))
        temporary = tempfile.TemporaryDirectory(prefix='dashboard controls ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.plugin = self.root / 'plugin'
        shutil.copytree(PLUGIN, self.plugin)
        self.script = self.plugin / 'bin/dashboard.sh'
        source = self.script.read_text()
        # The copy notes every key wait it begins and every turn of its loop.
        for line, note in ((self.KEY_WAIT, 'wait'), (self.KEY_USE, 'turn')):
            source, count = line.subn(
                lambda found: f'echo {note} >> "$DASHBOARD_TEST_NOTES"\n{found[0]}', source)
            self.assertEqual(count, 1)
        self.script.write_text(source)
        self.tools = self.root / 'tools'
        self.tools.mkdir()

    def environment(self, name):
        """A workspace of its own for each dashboard: {workspace, temporary, notes, env}."""
        base = self.root / name
        place = dict(workspace=base / 'workspace', temporary=base / 'tmp', notes=base / 'notes')
        place['workspace'].mkdir(parents=True)
        place['temporary'].mkdir()
        place['notes'].write_text('')
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(('DEV_TRIO_', 'AGENT_TEAM')) and k not in ('BASH_ENV', 'ENV')}
        env.update(PATH=f"{self.tools}:{env['PATH']}", TMPDIR=str(place['temporary']), TMUX='',
                   AGENT_TEAM='controls', TERM='xterm', DASHBOARD_TEST_NOTES=str(place['notes']))
        place['env'] = env
        return place

    def start(self, name):
        dashboard = self.environment(name) | dict(status=None, seen=b'')
        pid, master = pty.fork()
        if pid == 0:
            try:
                # A shell cannot trap a signal it inherited as ignored, which is how a
                # background job of a non-interactive shell inherits SIGINT.
                for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                    signal.signal(number, signal.SIG_DFL)
                os.chdir(dashboard['workspace'])
                os.execve('/bin/bash', ['/bin/bash', str(self.script), 'reviewer'], dashboard['env'])
            finally:
                os._exit(127)  # never back into the test runner this child was forked from
        dashboard.update(pid=pid, master=master)
        self.addCleanup(self.end_dashboard, dashboard)
        return dashboard

    def end_dashboard(self, dashboard):
        """Close the terminal, kill what is left of the pty's session and reap its leader.
        The leader's PID is still held here, so the group number cannot have been reused."""
        if dashboard['master'] is not None:
            os.close(dashboard['master'])
            dashboard['master'] = None
        if dashboard['status'] is None:
            for send in (os.killpg, os.kill):
                try:
                    send(dashboard['pid'], signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            dashboard['status'] = os.waitpid(dashboard['pid'], 0)[1]

    def pump(self, dashboard, seconds):
        """Let SECONDS pass while reading the terminal: a process cannot finish exiting
        while its terminal holds unread output."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            if dashboard['master'] is None:
                time.sleep(min(left, 0.05))
            elif select.select([dashboard['master']], [], [], min(left, 0.05))[0]:
                try:
                    data = os.read(dashboard['master'], 65536)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    data = b''
                dashboard['seen'] += data
                if not data:
                    os.close(dashboard['master'])
                    dashboard['master'] = None

    def noted(self, place, note):
        return place['notes'].read_text().count(note)

    def until(self, dashboard, condition, message, seconds=15):
        deadline = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), deadline, message)
            self.pump(dashboard, 0.02)

    def enter_key_wait(self, dashboard):
        """Return a third of a second into a key wait, so that what is sent now arrives
        inside the 1 s read. `read -n` takes the terminal out of canonical mode for as long
        as it runs; a runner that stalled past the read is caught by that and waits for the
        next one."""
        for _ in range(10):
            before = self.noted(dashboard, 'wait')
            self.until(dashboard, lambda: self.noted(dashboard, 'wait') > before, 'no key wait began')
            self.pump(dashboard, 0.3)
            if not termios.tcgetattr(dashboard['master'])[3] & termios.ICANON:
                return
        self.fail('never got inside a key wait')

    def assert_clean_exit(self, dashboard, seen_before):
        """SEEN_BEFORE is how much output there was when the exit was asked for."""
        def exited():
            if dashboard['status'] is None:
                pid, status = os.waitpid(dashboard['pid'], os.WNOHANG)
                if pid:
                    dashboard['status'] = status
            return dashboard['status'] is not None
        self.until(dashboard, exited, 'dashboard did not exit', seconds=10)
        self.pump(dashboard, 0.1)
        status = dashboard['status']
        self.assertTrue(os.WIFEXITED(status), f'killed by signal {status & 0x7f}')
        self.assertEqual(os.WEXITSTATUS(status), 0)
        self.assertEqual(list(dashboard['temporary'].iterdir()), [])
        self.assertIn(SHOW_CURSOR, dashboard['seen'][seen_before:])

    def test_a_signal_during_the_key_wait_still_finishes_a_slow_cleanup(self):
        # Guards against bash 3.2 (macOS), which runs a trap inside `read -t` with that
        # read's alarm still set: a cleanup that outlasts the alarm crashed the shell or
        # left it spinning. The slow rm outlasts what is left of the 1 s.
        slow = self.tools / 'rm'
        slow.write_text(f'#!/bin/sh\nsleep 1.2\nexec {shutil.which("rm")} "$@"\n')
        slow.chmod(0o755)
        for name in ('TERM', 'INT', 'ctrl-c'):
            with self.subTest(signal=name):
                dashboard = self.start(name)
                self.enter_key_wait(dashboard)
                self.assertNotEqual(list(dashboard['temporary'].iterdir()), [])
                self.assertNotIn(SHOW_CURSOR, dashboard['seen'])
                before = len(dashboard['seen'])
                if name == 'ctrl-c':
                    os.write(dashboard['master'], b'\x03')
                else:
                    os.kill(dashboard['pid'], getattr(signal, 'SIG' + name))
                self.assert_clean_exit(dashboard, before)

    def test_space_pauses_and_resumes_and_q_quits(self):
        dashboard = self.start('keys')
        self.enter_key_wait(dashboard)
        self.assertIn(FRAME, dashboard['seen'])
        os.write(dashboard['master'], b' ')
        self.until(dashboard, lambda: b'[PAUSED]' in dashboard['seen'], 'space did not pause')
        self.enter_key_wait(dashboard)
        frames = dashboard['seen'].count(FRAME)
        os.write(dashboard['master'], b' ')
        self.until(dashboard, lambda: dashboard['seen'].count(FRAME) > frames, 'space did not resume')
        self.enter_key_wait(dashboard)
        before = len(dashboard['seen'])
        os.write(dashboard['master'], b'q')
        self.assert_clean_exit(dashboard, before)

    def test_stdin_at_eof_keeps_polling_at_the_same_pace(self):
        place = self.environment('eof')
        shown = self.root / 'eof-output'
        with shown.open('wb') as output:
            dashboard = subprocess.Popen(
                ['/bin/bash', str(self.script), 'reviewer'], cwd=place['workspace'], env=place['env'],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            # A read that fails at once is what tells EOF from a timeout. After five of
            # those the loop stops reading and sleeps instead.
            deadline = time.monotonic() + 20
            while self.noted(place, 'turn') < 7 and time.monotonic() < deadline:
                time.sleep(0.05)
            started, before = time.monotonic(), self.noted(place, 'turn')
            time.sleep(3)
            turns = self.noted(place, 'turn') - before
            elapsed = time.monotonic() - started   # longer than 3 s on a stalled runner
            self.assertTrue(1 <= turns <= elapsed + 1,
                            f'{turns} turns in {elapsed:.1f} s; a paced loop makes one a second')
            waits = self.noted(place, 'wait')
            self.assertTrue(5 <= waits < before, f'{waits} key waits in {before} turns')
            self.assertFalse(process_group.exited(dashboard))
            log_dir = place['workspace'] / '.dev-trio/log/controls'
            log_dir.mkdir(parents=True)
            (log_dir / 'reviewer-20260919-120000-1.log').write_text('a run\n')
            (log_dir / 'latest-reviewer.log').symlink_to('reviewer-20260919-120000-1.log')
            deadline = time.monotonic() + 15
            while b'reviewer-20260919' not in shown.read_bytes() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertIn(b'reviewer-20260919', shown.read_bytes())
        finally:
            process_group.kill(dashboard)


if __name__ == '__main__':
    unittest.main()
