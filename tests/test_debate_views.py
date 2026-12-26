"""Issue #205: view identity, dispatch receipts and optional GUI boundaries.

Fake tests never start a provider or terminal. Real tmux tests use a dedicated
TMUX_TMPDIR and a shim forcing /dev/null config, including inside viewer panes.
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "debate-conductor"
REAL_TMUX = shutil.which("tmux")



def non_atomic_mkdir(tools):
    """A mkdir that always succeeds, like uutils' under a race (Ubuntu 26.04:
    two concurrent mkdirs both succeeded in 131 of 200 runs)."""
    real = shutil.which("mkdir")
    path = tools / "mkdir"
    path.write_text(f'#!/bin/sh\nexec {shlex.quote(real)} -p "$@"\n')
    path.chmod(0o755)
    return path

class ViewFixture(unittest.TestCase):
    def setUp(self):
        # Log paths are walked the way debate.sh checks its log directories
        # (#373), which refuse the group-writable directories fixtures would
        # make under umask 002.
        self.addCleanup(os.umask, os.umask(0o022))
        tmp = tempfile.TemporaryDirectory(prefix="debate view ' ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.plugin = self.root / "installed plugin"
        shutil.copytree(PLUGIN, self.plugin)
        self.tools = self.root / "tools"
        self.tools.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.state = self.root / "fake.json"
        self.state.write_text(json.dumps(dict(current="%0", next=1, calls=[], windows={
            "@0": dict(options={}, panes=["%0"])})))
        fake = ROOT / "tests/fake_tmux.py"
        self.tool("tmux", f"exec {shlex.quote(sys.executable)} {shlex.quote(str(fake))} \"$@\"\n")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("AGENT_TEAM", "DEBATE_", "TMUX", "SSH_", "CLAUDE_", "CODEX_", "AGY_"))}
        self.env.update(PATH=str(self.tools) + os.pathsep + os.environ["PATH"],
                        TMPDIR=str(self.root), TMUX_TMPDIR=str(self.root),
                        TMUX="", TMUX_PANE="", FAKE_TMUX_STATE=str(self.state))

    def tool(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        return path

    def cli(self, script, *args, **env):
        return process_group.run([str(self.plugin / "bin" / script), *args],
                                 cwd=self.workspace, env=self.env | env, input="",
                                 text=True, capture_output=True, timeout=25)

    def prepare(self, *args, **env):
        # Preparing walks the log path with the real OS's checks (#373); a
        # test's `uname` that says Darwin on Linux is for the opener only.
        if "PATH" not in env:
            real = self.root / "real uname"
            if not real.exists():
                real.mkdir()
                found = shutil.which("uname", path=os.environ["PATH"])
                self.assertIsNotNone(found, "no real uname on PATH")
                (real / "uname").symlink_to(found)
            env["PATH"] = str(real) + os.pathsep + self.env["PATH"]
        result = self.cli("team-3pane.sh", *args or ("--view=none",), **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def read_state(self):
        return json.loads(self.state.read_text())

    def jq_failing_after_output(self, *queries):
        """A jq that prints the real output for any matching `-r <query>`, then exits 1."""
        real = shlex.quote(shutil.which("jq"))
        pattern = "|".join(shlex.quote(f"-r {q}") for q in queries)
        self.tool("jq", f'case "$*" in {pattern}) {real} "$@"; exit 1 ;; esac\nexec {real} "$@"\n')

    def jq_failing_after_geometry_output(self):
        """A jq that prints the recorded pane ids for `-r .gen,.crit`, then exits 1."""
        self.jq_failing_after_output(".gen,.crit")

    def jq_failing_nth(self, query, n):
        """A jq that fails only the n-th `jq -r <query>` call (real output, then exit 1).

        Returns a function giving how many matching calls ran, so a test can show
        the target was reached and was not masked by an earlier read of the field."""
        real = shlex.quote(shutil.which("jq"))
        counter = self.root / "jq-nth-count"
        counter.write_text("0")
        c = shlex.quote(str(counter))
        self.tool("jq", f'if [ "$#" = 2 ] && [ "$1" = -r ] && [ "$2" = {shlex.quote(query)} ]; then\n'
                  f'  n=$(($(cat {c}) + 1)); echo "$n" > {c}\n'
                  f'  if [ "$n" = {n} ]; then {real} "$@"; exit 1; fi\nfi\nexec {real} "$@"\n')
        return lambda: int(counter.read_text())


class ViewPreparationTests(ViewFixture):
    def test_released_lock_eexist_race_is_retried(self):
        mkdir = shutil.which('mkdir')
        marker = self.root / 'mkdir-raced'
        self.tool('mkdir', 'case "$1" in */debate-view-lock.*) if [ ! -f "$RACE_MARKER" ]; then\n' +
                  'touch "$RACE_MARKER"; echo "mkdir: File exists" >&2; exit 1; fi;; esac\n' +
                  f'exec {shlex.quote(mkdir)} "$@"\n')
        ctx = self.prepare('--view=tmux', RACE_MARKER=str(marker))
        self.assertEqual(ctx['status'], 'ready-detached')
        self.assertTrue(marker.exists())

    def test_lock_that_vanishes_after_a_reported_mkdir_success_is_retried(self):
        # uutils' mkdir can report success on a directory its previous owner
        # then removes; the owner file then cannot be created. That is a race
        # to retry, not a setup error.
        mkdir = shutil.which('mkdir')
        marker = self.root / 'mkdir-vanished'
        self.tool('mkdir', 'case "$1" in */debate-view-lock.*) if [ ! -f "$RACE_MARKER" ]; then\n' +
                  'touch "$RACE_MARKER"; exit 0; fi;; esac\n' +
                  f'exec {shlex.quote(mkdir)} "$@"\n')
        ctx = self.prepare('--view=tmux', RACE_MARKER=str(marker))
        self.assertEqual(ctx['status'], 'ready-detached')
        self.assertTrue(marker.exists())

    def test_dead_private_lock_owner_has_exact_advisory_cleanup(self):
        ctx = self.prepare('--view=tmux')
        key = subprocess.run(['cksum'], input=ctx['socket'] + '\n' + ctx['session'],
                             text=True, capture_output=True, check=True).stdout.split()[0]
        lock = Path('/tmp').resolve() / f'debate-view-lock.{os.getuid()}.{key}'
        lock.mkdir(mode=0o700)
        owner = lock / 'owner'
        owner.write_text('2147483647-123-456')
        owner.chmod(0o600)
        self.addCleanup(lambda: lock.rmdir())
        self.addCleanup(owner.unlink)
        result = self.cli('team-3pane.sh', '--view=tmux')
        self.assertEqual(result.returncode, 2)
        self.assertIn('no longer exists', result.stderr)
        cleanup = next(line.removeprefix('debate-view: ') for line in result.stderr.splitlines()
                       if line.startswith('debate-view: rm -f -- '))
        self.assertEqual(shlex.split(cleanup), ['rm', '-f', '--', str(owner), '&&', 'rmdir', '--', str(lock)])
        self.assertEqual(owner.read_text(), '2147483647-123-456')

    def test_lock_creation_permission_denial_is_not_busy_lock(self):
        mkdir = shutil.which('mkdir')
        self.tool('mkdir', 'case "$1" in */debate-view-lock.*) echo "mkdir: Operation not permitted" >&2; exit 1;; esac\n' +
                  f'exec {shlex.quote(mkdir)} "$@"\n')
        ctx = self.prepare('--view=auto')
        self.assertEqual(ctx['status'], 'manual')
        self.assertEqual(ctx['reason_code'], 'sandbox-denied')
        self.assertNotIn('busy', ctx['reason'])
        self.assertIn(ctx['reason'], ctx['user_message'])

    def test_manual_context_and_posix_quoting(self):
        ctx = self.prepare(DEBATE_LOG_DIR="logs ' ; $(no-command)", AGENT_TEAM="custom")
        self.assertEqual(ctx["status"], "manual")
        self.assertEqual(ctx["team"], "custom")
        self.assertTrue(ctx["log_base"].startswith(str(self.workspace)))
        self.assertEqual(shlex.split(ctx["tail_commands"][0])[-1], ctx["log_dir"] + "/latest-debate/stream-gen.log")
        self.assertEqual(Path(ctx["context_file"]).stat().st_mode & 0o777, 0o600)
        self.assertFalse(Path(ctx["receipt"]).exists())
        self.assertEqual((ctx["reason"], ctx["reason_code"]),
                         ("manual viewing requested or raw continuation directory", ""))
        self.assertTrue(all(command in ctx["user_message"] for command in ctx["tail_commands"]))

    def test_strict_detached_create_reuse_and_context_separation(self):
        first = self.prepare("--view=tmux")
        second = self.prepare("--view=tmux")
        self.assertEqual(first["session"], second["session"])
        self.assertNotEqual(first["context_file"], second["context_file"])
        states = self.read_state()
        self.assertEqual(sum(c[0] == "split-window" for c in states["calls"]), 1)
        third = self.prepare("--view=tmux", AGENT_TEAM="other.team")
        self.assertNotEqual(first["session"], third["session"])
        self.assertNotIn(".", third["session"])
        self.assertEqual(shlex.split(first["attach_command"])[-1], "=" + first["session"])

    def test_owned_dead_viewer_is_respawned_without_splitting(self):
        first = self.prepare("--view=tmux")
        state = self.read_state()
        win = next(v for v in state["windows"].values() if v.get("session") == first["session"])
        record = json.loads(win["options"]["@debate-view"])
        state["dead"] = {record["gen"]: 1}
        self.state.write_text(json.dumps(state))
        second = self.prepare("--view=tmux")
        state = self.read_state()
        self.assertEqual(second["session"], first["session"])
        self.assertEqual(sum(c[0] == "split-window" for c in state["calls"]), 1)
        self.assertEqual(sum(c[0] == "respawn-pane" for c in state["calls"]), 3)

    def test_jq_failing_after_geometry_output_refuses_reuse(self):
        first = self.prepare("--view=tmux")
        state = self.read_state()
        win = next(v for v in state["windows"].values() if v.get("session") == first["session"])
        state["dead"] = {json.loads(win["options"]["@debate-view"])["gen"]: 1}
        self.state.write_text(json.dumps(state))
        before = len(self.read_state()["calls"])
        self.jq_failing_after_geometry_output()
        result = self.cli("team-3pane.sh", "--view=tmux")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("incomplete, conflicting or modified view", result.stderr)
        later = [c[0] for c in self.read_state()["calls"][before:]]
        self.assertNotIn("respawn-pane", later)
        self.assertNotIn("split-window", later)

    def test_jq_failing_after_detached_reuse_field_output_refuses_reuse(self):
        # view_complete reads .nonce before prepare_detached does; view_wait_ready
        # reads .gen and .crit after it.
        for query, n, reason in ((".type", 1, "incomplete, conflicting or modified view"),
                                 (".nonce", 2, "readiness could not be verified"),
                                 (".gen", 1, "readiness could not be verified"),
                                 (".crit", 1, "readiness could not be verified")):
            with self.subTest(query=query):
                first = self.prepare("--view=tmux")
                # A stopped Generator: no respawn may run before every lookup passed.
                state = self.read_state()
                win = next(v for v in state["windows"].values() if v.get("session") == first["session"])
                state["dead"] = {json.loads(win["options"]["@debate-view"])["gen"]: 1}
                self.state.write_text(json.dumps(state))
                before = len(self.read_state()["calls"])
                calls = self.jq_failing_nth(query, n)
                result = self.cli("team-3pane.sh", "--view=tmux")
                self.tools.joinpath("jq").unlink()
                self.assertGreaterEqual(calls(), n)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(reason, result.stderr)
                out = json.loads(result.stdout)
                self.assertEqual((out["status"], out["reason_code"]), ("manual", "setup-failed"))
                self.assertIn(reason, out["reason"])
                later = [c[0] for c in self.read_state()["calls"][before:]]
                self.assertNotIn("respawn-pane", later)
                self.assertNotIn("split-window", later)

    def test_foreign_collision_is_not_modified(self):
        ctx = self.prepare("--view=tmux")
        state = self.read_state()
        win = next(v for v in state["windows"].values() if v.get("session") == ctx["session"])
        win["options"]["@debate-view-owner"] = "someone-else"
        before = list(win["panes"])
        self.state.write_text(json.dumps(state))
        result = self.cli("team-3pane.sh", "--view=tmux")
        self.assertEqual(result.returncode, 2)
        self.assertIn("foreign", result.stderr)
        win = next(v for v in self.read_state()["windows"].values() if v.get("session") == ctx["session"])
        self.assertEqual(win["panes"], before)

    def test_untagged_here_freezes_session_team(self):
        # The fake session_name format is implemented with its real session below.
        state = self.read_state()
        state["windows"]["@0"].update(session="work", sid="$0")
        self.state.write_text(json.dumps(state))
        ctx = self.prepare("--view=auto", TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0")
        self.assertEqual(ctx["status"], "present")
        self.assertEqual(ctx["team"], "work")
        self.assertEqual(self.read_state()["windows"]["@0"]["panes"], ["%0", "%1", "%2"])

    def test_jq_failing_after_geometry_output_does_not_confirm_here(self):
        state = self.read_state()
        state["windows"]["@0"].update(session="work", sid="$0")
        self.state.write_text(json.dumps(state))
        env = dict(TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0")
        first = self.prepare("--view=auto", **env)
        self.assertEqual(first["status"], "present")
        state = self.read_state()
        panes = state["windows"]["@0"]["panes"]
        before = len(state["calls"])

        self.jq_failing_after_geometry_output()
        second = self.prepare("--view=auto", **env)
        self.assertEqual(second["status"], "manual")
        self.assertEqual(second["reason_code"], "setup-failed")
        # The failing geometry check writes nothing to stderr (#291).
        self.assertEqual(second["reason"], "view setup failed without an error message")
        self.assertIn(second["reason"], second["user_message"])
        state = self.read_state()
        later = [call[0] for call in state["calls"][before:]]
        self.assertIn("new-session", later)
        self.assertIn("kill-session", later)
        self.assertEqual({key: win["panes"] for key, win in state["windows"].items()},
                         {"@0": panes})

    def test_silent_setup_failure_is_not_reported_as_a_manual_request(self):
        self.tool("tmux", "exit 1\n")
        for mode, status in (("auto", 0), ("tmux", 2)):
            with self.subTest(mode=mode):
                result = self.cli("team-3pane.sh", "--view=" + mode)
                self.assertEqual(result.returncode, status, result.stderr)
                out = json.loads(result.stdout)
                self.assertEqual((out["status"], out["reason_code"]), ("manual", "setup-failed"))
                self.assertEqual(out["reason"], "view setup failed without an error message")
                self.assertIn(out["reason"], out["user_message"])
                self.assertIn("debate-view: " + out["reason"], result.stderr.splitlines())

    def test_jq_failing_after_here_type_output_does_not_confirm_here(self):
        state = self.read_state()
        state["windows"]["@0"].update(session="work", sid="$0")
        self.state.write_text(json.dumps(state))
        env = dict(TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0")
        first = self.prepare("--view=auto", **env)
        self.assertEqual(first["status"], "present")
        panes = self.read_state()["windows"]["@0"]["panes"]

        self.jq_failing_after_output(".type")
        second = self.prepare("--view=auto", **env)
        self.assertEqual(second["status"], "ready-detached")
        self.assertEqual(self.read_state()["windows"]["@0"]["panes"], panes)

    def test_jq_failing_after_here_cwd_output_does_not_confirm_here(self):
        state = self.read_state()
        state["windows"]["@0"].update(session="work", sid="$0")
        self.state.write_text(json.dumps(state))
        env = dict(TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0")
        first = self.prepare("--view=auto", **env)
        self.assertEqual(first["status"], "present")
        panes = self.read_state()["windows"]["@0"]["panes"]

        self.jq_failing_after_output(".cwd")
        second = self.prepare("--view=auto", **env)
        self.assertEqual(second["status"], "ready-detached")
        self.assertEqual(self.read_state()["windows"]["@0"]["panes"], panes)

    def test_jq_failing_after_wait_ready_field_output_does_not_confirm_here(self):
        state = self.read_state()
        state["windows"]["@0"].update(session="work", sid="$0")
        self.state.write_text(json.dumps(state))
        env = dict(TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0")
        first = self.prepare("--view=auto", **env)
        self.assertEqual(first["status"], "present")

        for field in (".gen", ".crit", ".nonce", ".team", ".log_dir"):
            with self.subTest(field=field):
                state = self.read_state()
                panes = state["windows"]["@0"]["panes"]
                before = len(state["calls"])
                self.jq_failing_after_output(field)
                second = self.prepare("--view=auto", **env)
                self.assertEqual(second["status"], "manual")
                self.assertEqual(second["reason_code"], "setup-failed")
                self.assertIn("readiness could not be verified", second["reason"])
                state = self.read_state()
                later = [call[0] for call in state["calls"][before:]]
                self.assertIn("new-session", later)
                self.assertIn("kill-session", later)
                self.assertEqual({key: win["panes"] for key, win in state["windows"].items()},
                                 {"@0": panes})

    def test_hand_split_window_is_preserved_with_separate_view(self):
        state = self.read_state()
        state["windows"]["@0"]["panes"].append("%9")
        state["next"] = 10
        self.state.write_text(json.dumps(state))
        ctx = self.prepare("--view=auto", TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0", AGENT_TEAM="same")
        self.assertEqual(ctx["status"], "ready-detached")
        self.assertEqual(self.read_state()["windows"]["@0"]["panes"], ["%0", "%9"])

    def test_legacy_three_panes_are_not_claimed_as_verified(self):
        state = self.read_state()
        state["windows"]["@0"] = dict(panes=["%0", "%1", "%2"], options={
            "@team-name": "legacy", "@team-layout": "debate-3pane %0 %1 %2"})
        state["next"] = 3
        self.state.write_text(json.dumps(state))
        ctx = self.prepare("--view=auto", TMUX=str(self.root / "socket") + ",1,0", TMUX_PANE="%0", AGENT_TEAM="legacy")
        self.assertEqual(ctx["status"], "ready-detached")
        self.assertEqual(self.read_state()["windows"]["@0"]["panes"], ["%0", "%1", "%2"])

    def test_concurrent_preparations_create_only_one_view(self):
        state = self.read_state()
        state["delay"] = {"split-window": 0.3}
        self.state.write_text(json.dumps(state))
        args = [str(self.plugin / "bin/team-3pane.sh"), "--view=tmux"]
        runs = [subprocess.Popen(args, cwd=self.workspace, env=self.env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True) for _ in range(2)]
        results = []
        for run in runs:
            out, err = run.communicate(timeout=20)
            self.assertEqual(run.returncode, 0, err)
            results.append(json.loads(out))
        self.assertEqual(results[0]["session"], results[1]["session"])
        self.assertEqual(sum(c[0] == "split-window" for c in self.read_state()["calls"]), 1)

    def test_concurrent_preparations_create_only_one_view_with_a_non_atomic_mkdir(self):
        shim = non_atomic_mkdir(self.tools)
        try:
            self.test_concurrent_preparations_create_only_one_view()
        finally:
            shim.unlink()

    def test_partial_creation_cleans_only_the_new_unattached_view(self):
        state = self.read_state()
        state["fail"] = {"split-window": 1}
        self.state.write_text(json.dumps(state))
        ctx = self.prepare("--view=auto")
        self.assertEqual(ctx["status"], "manual")
        self.assertEqual(list(self.read_state()["windows"]), ["@0"])

    def test_interrupted_unstamped_view_is_preserved_with_cleanup_instructions(self):
        ctx = self.prepare("--view=tmux")
        state = self.read_state()
        win = next(v for v in state["windows"].values() if v.get("session") == ctx["session"])
        win["options"].pop("@debate-view-complete")
        before = list(win["panes"])
        state["pane_options"] = {}
        calls_before = len(state["calls"])
        self.state.write_text(json.dumps(state))
        result = self.cli("team-3pane.sh", "--view=tmux")
        self.assertEqual(result.returncode, 2)
        self.assertIn("kill-session", result.stderr)
        self.assertIn(ctx["session"], result.stderr)
        state = self.read_state()
        self.assertFalse(any(c[0] in ("respawn-pane", "kill-session", "split-window") for c in state["calls"][calls_before:]))
        self.assertEqual(next(v for v in state["windows"].values() if v.get("session") == ctx["session"])["panes"], before)

    def test_existing_lock_is_not_taken_over_and_reports_exact_path(self):
        ctx = self.prepare("--view=tmux")
        key = subprocess.run(["cksum"], input=ctx["socket"] + "\n" + ctx["session"],
                             text=True, capture_output=True, check=True).stdout.split()[0]
        lock = Path('/tmp').resolve() / f'debate-view-lock.{os.getuid()}.{key}'
        lock.mkdir()
        (lock / 'owner').write_text('stale-test-owner')
        self.addCleanup(lambda: lock.rmdir())
        self.addCleanup(lambda: (lock / 'owner').unlink())
        result = self.cli('team-3pane.sh', '--view=tmux')
        self.assertEqual(result.returncode, 2)
        self.assertIn(str(lock), result.stderr)
        self.assertEqual((lock / 'owner').read_text(), 'stale-test-owner')

    def test_false_success_socket_denial_falls_back_and_strict_fails(self):
        self.tool("tmux", 'if [ "$1" = -V ]; then echo "tmux 3.6"; else echo "Operation not permitted" >&2; fi\n')
        ctx = self.prepare("--view=auto")
        self.assertEqual(ctx["status"], "manual")
        self.assertEqual(ctx["reason_code"], "sandbox-denied")
        self.assertEqual(self.cli("team-3pane.sh", "--view=tmux").returncode, 2)

    def test_old_tmux_falls_back_before_mutation(self):
        self.tool("tmux", 'echo "tmux 3.1"\n')
        ctx = self.prepare("--view=auto")
        self.assertEqual(ctx["status"], "manual")
        self.assertIn(">=3.2", ctx["reason"])
        self.assertEqual(self.read_state()["calls"], [])

    def test_raw_context_and_invalid_combinations(self):
        raw = self.root / "nonstandard team"
        raw.mkdir()
        ctx = self.prepare("--view=auto", "--log-dir=" + str(raw))
        self.assertEqual(ctx["kind"], "log-dir")
        self.assertIsNone(ctx["team"])
        self.assertEqual((ctx["reason"], ctx["reason_code"]),
                         ("manual viewing requested or raw continuation directory", ""))
        for args in (("--view=tmux", "--log-dir=" + str(raw)),
                     ("--view=nope",), ("--view=auto", "--view=none"),
                     ("--view=auto", "--here"), ("--view=auto", "--team=x")):
            with self.subTest(args=args):
                self.assertEqual(self.cli("team-3pane.sh", *args).returncode, 2)


class SpelledLogPathTests(ViewFixture):
    def test_a_link_through_an_open_directory_is_refused_before_it_is_resolved(self):
        # view_absolute resolves links, and debate.sh only ever sees the
        # physical path; the spelling is walked first (#373).
        safe = self.root / "safe logs"
        safe.mkdir()
        open_dir = self.root / "open"
        open_dir.mkdir()
        open_dir.chmod(0o777)
        link = open_dir / "link"
        link.symlink_to(safe, target_is_directory=True)
        for label, args, env in (
            ("DEBATE_LOG_DIR", ("--view=none",), {"DEBATE_LOG_DIR": str(link)}),
            ("--log-base", ("--view=none", "--team=t1", "--log-base=" + str(link)), {}),
            ("--log-dir", ("--view=none", "--log-dir=" + str(link)), {}),
        ):
            with self.subTest(option=label):
                result = self.cli("team-3pane.sh", *args, **env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unsafe log ancestor", result.stderr)
                self.assertEqual(list(safe.iterdir()), [])
        # The same directory reached without the open one is accepted.
        result = self.cli("team-3pane.sh", "--view=none", "--team=t1", "--log-base=" + str(safe))
        self.assertEqual(result.returncode, 0, result.stderr)

    def refused(self, message, *args, **env):
        """Preparing exits 2 with MESSAGE, before a viewer or a context exists."""
        before = self.read_state()["calls"]
        result = self.cli("team-3pane.sh", *args, **env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.root.glob("debate-view-context.*")), [])
        self.assertEqual(self.read_state()["calls"], before)

    def test_a_team_directory_that_is_a_link_is_refused(self):
        # log_dir is log_base/team, and debate.sh writes to the directory a
        # link leads to: the debate ran and its receipt was refused (#445).
        base = self.root / "team's log base"
        base.mkdir()
        open_dir = self.root / "open"
        open_dir.mkdir()
        open_dir.chmod(0o777)
        for name, target in (("safe", self.root / "safe team"), ("open", open_dir / "target"),
                             ("newline", self.root / "logs\n"), ("dangling", None)):
            if target is not None:
                target.mkdir()
            (base / name).symlink_to(target or self.root / "nowhere", target_is_directory=True)
            message = f"team log directory is a link: {base / name} ("
            for label, args, env in (
                ("--log-base", ("--view=tmux", "--team=" + name, "--log-base=" + str(base)), {}),
                ("DEBATE_LOG_DIR", ("--view=tmux",), {"DEBATE_LOG_DIR": str(base), "AGENT_TEAM": name}),
            ):
                with self.subTest(option=label, target=name):
                    self.refused(message, *args, **env)

    def test_an_existing_team_directory_is_held_to_the_log_directory_rule(self):
        base = self.root / "base"
        base.mkdir()
        (base / "sticky").mkdir()
        (base / "sticky").chmod(0o1777)
        (base / "file").write_text("")
        for name, message in (("sticky", "unsafe team log directory"),
                              ("file", "team log directory is not a directory")):
            for label, args, env in (
                ("--log-base", ("--view=tmux", "--team=" + name, "--log-base=" + str(base)), {}),
                ("DEBATE_LOG_DIR", ("--view=tmux",), {"DEBATE_LOG_DIR": str(base), "AGENT_TEAM": name}),
            ):
                with self.subTest(option=label, team=name):
                    self.refused(message, *args, **env)

    def test_a_line_break_in_the_given_path_is_refused(self):
        # The directory such a link leads to has an ordinary name, so only the
        # spelling shows the line break.
        logs = self.root / "logs"
        logs.mkdir()
        for name, char in (("LF", "\n"), ("CR", "\r")):
            link = self.root / ("link" + char)
            link.symlink_to(logs, target_is_directory=True)
            for label, args, env in (
                ("DEBATE_LOG_DIR", ("--view=none",), {"DEBATE_LOG_DIR": str(link)}),
                ("--log-base", ("--view=none", "--team=t1", "--log-base=" + str(link)), {}),
                ("--log-dir", ("--view=none", "--log-dir=" + str(link)), {}),
            ):
                with self.subTest(option=label, char=name):
                    self.refused("line breaks in log paths are unsupported", *args, **env)

    def test_missing_components_after_a_link_and_before_dot_dot(self):
        logs = self.root / "logs"
        logs.mkdir()
        (self.root / "link").symlink_to(logs, target_is_directory=True)
        ctx = self.prepare("--view=none", "--team=t1", f"--log-base={self.root}/link/new/base")
        self.assertEqual(ctx["log_base"], str(logs / "new/base"))
        self.assertEqual(ctx["log_dir"], str(logs / "new/base/t1"))
        self.assertEqual(list(logs.iterdir()), [])
        result = self.cli("team-3pane.sh", "--view=none", "--team=t1", f"--log-base={self.root}/missing/../logs")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('".." follows', result.stderr)

    def test_workflow_says_where_to_search_when_discovery_is_refused(self):
        # The continue skills of all three hosts find the base with a
        # preparation call for the current team, which a linked one refuses.
        text = " ".join((self.plugin / "lib/view-workflow.md").read_text().split())
        self.assertIn("A team directory that is a link or fails the log directory check is refused (exit 2)", text)
        self.assertIn("the message names `<absolute-log-base>/<team>`: search that base.", text)
        for host in ("claude", "codex", "agy"):
            skill = (self.plugin / f"{host}-skills/continue/SKILL.md").read_text()
            self.assertIn("lib/view-workflow.md", skill)

    def test_a_link_to_a_name_ending_in_a_newline_is_not_read_as_its_sibling(self):
        # `$(cd && pwd -P)` drops a trailing newline: the link to "logs<LF>"
        # would be prepared as "logs". The walk keeps the name, and a path with
        # a line break is refused.
        base = self.root / "bases"
        (base / "logs").mkdir(parents=True)
        (base / "logs\n").mkdir()
        link = base / "link"
        link.symlink_to(base / "logs\n", target_is_directory=True)
        for label, args, env in (
            ("DEBATE_LOG_DIR", ("--view=none",), {"DEBATE_LOG_DIR": str(link)}),
            ("--log-base", ("--view=none", "--team=t1", "--log-base=" + str(link)), {}),
            ("--log-dir", ("--view=none", "--log-dir=" + str(link)), {}),
        ):
            with self.subTest(option=label):
                result = self.cli("team-3pane.sh", *args, **env)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("control characters", result.stderr)
        self.assertEqual(list((base / "logs").iterdir()), [])


class DispatchTests(ViewFixture):
    def setUp(self):
        super().setUp()
        self.calls = self.root / "engine-argv.json"
        self.env["RECORD_ARGS"] = str(self.calls)
        engine = self.plugin / "bin/debate.sh"
        engine.write_text(f"#!{sys.executable}\n" + '''
import json, os, pathlib, sys
args = sys.argv[1:]
pathlib.Path(os.environ["RECORD_ARGS"]).write_text(json.dumps(args))
if os.environ.get("ENGINE_WAIT"):
    import signal, time
    pathlib.Path(os.environ["RECORD_ARGS"] + ".pid").write_text(str(os.getpid()))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    while True: time.sleep(0.1)
if "--help" in args or "-h" in args: sys.exit(0)
if os.environ.get("ENGINE_RC"): sys.exit(int(os.environ["ENGINE_RC"]))
if args and args[0] == "--continue-from":
    target = pathlib.Path(args[1])
else:
    target = pathlib.Path(os.environ["DEBATE_LOG_DIR"]) / os.environ["AGENT_TEAM"] / "debate-fixture"
target.mkdir(parents=True, exist_ok=True)
pathlib.Path(os.environ["DEBATE_RECEIPT"]).write_text(json.dumps(dict(
    schema_version=1, debate_dir=str(target.resolve()), last_round=1, critic_round=None, critic_file=None)))
pathlib.Path(os.environ["DEBATE_RECEIPT"]).chmod(0o600)
''')
        engine.chmod(0o755)

    def run_context(self, ctx, *args, **env):
        host = [] if "--read-receipt" in args else ["--host=claude"]
        return self.cli("run-debate.sh", *host, "--context", ctx["context_file"], *args, **env)

    def test_receipt_binding_and_private_context_paths(self):
        ctx = self.prepare()
        result = self.run_context(ctx, "--", "topic ' ; $(not-executed)")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_context(ctx, "--read-receipt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["debate_dir"], ctx["log_dir"] + "/debate-fixture")
        self.assertEqual(json.loads(self.calls.read_text()), ["topic ' ; $(not-executed)"])
        self.assertEqual(self.run_context(ctx, "--", "again").returncode, 2)

    def test_jq_failing_after_context_field_output_does_not_dispatch(self):
        # view_context_read reads .cwd once before run-debate.sh does.
        for query, n in ((".kind", 1), (".log_dir", 1), (".team", 1), (".log_base", 1), (".cwd", 2)):
            with self.subTest(query=query):
                ctx = self.prepare()
                calls = self.jq_failing_nth(query, n)
                result = self.run_context(ctx, "--", "topic")
                self.tools.joinpath("jq").unlink()
                self.assertGreaterEqual(calls(), n)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("invalid context", result.stderr)
                self.assertFalse(Path(ctx["context_file"]).with_name("dispatch.started").exists())
                self.assertFalse(self.calls.exists())

    def test_late_context_reads_follow_continuation_validation(self):
        for query in (".team", ".log_base", ".cwd"):
            with self.subTest(query=query):
                ctx = self.prepare()
                calls = self.jq_failing_nth(query, 1 if query != ".cwd" else 2)
                result = self.run_context(ctx, "--continue-from", "relative", "--", "topic")
                self.tools.joinpath("jq").unlink()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("continuation must be absolute", result.stderr)
                self.assertEqual(calls(), 0 if query != ".cwd" else 1)
                self.assertFalse(Path(ctx["context_file"]).with_name("dispatch.started").exists())

    def test_jq_failing_after_receipt_lookup_output_is_rejected(self):
        for query, message in (('.debate_dir | split("/") | .[:-1] | join("/")', "invalid receipt"),
                               (".log_dir", "invalid context")):
            with self.subTest(query=query):
                ctx = self.prepare()
                self.assertEqual(self.run_context(ctx, "--", "topic").returncode, 0)
                self.calls.unlink()
                calls = self.jq_failing_nth(query, 1)
                result = self.run_context(ctx, "--read-receipt")
                self.tools.joinpath("jq").unlink()
                self.assertGreaterEqual(calls(), 1)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertFalse(self.calls.exists())

    def test_continuation_override_is_rejected_even_in_value_position(self):
        for args in (("--continue-from", "/other", "topic"),
                     ("--continue-from=/other", "topic"),
                     ("-n", "--continue-from", "topic"),
                     # The engine takes this `--` as the value of --context (#307).
                     ("--context", "--", "--continue-from=/other", "topic"),
                     ("--", "--continue-from=/other"),
                     ("--", "--continue-from")):
            with self.subTest(args=args):
                ctx = self.prepare()
                result = self.run_context(ctx, "--", *args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(Path(ctx["context_file"]).with_name("dispatch.started").exists())
                self.assertFalse(self.calls.exists())

    def test_validated_continuation_cannot_be_overridden_and_uses_physical_path(self):
        ctx = self.prepare()
        target = Path(ctx["log_dir"]) / "debate-existing"
        target.mkdir(parents=True)
        link = self.root / "link"
        link.symlink_to(target, target_is_directory=True)
        result = self.run_context(ctx, "--continue-from", str(link), "--", "--continue-from=/other", "topic")
        self.assertEqual(result.returncode, 2)
        result = self.run_context(ctx, "--continue-from", str(link), "--", "topic contains --continue-from text")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.calls.read_text())[:2], ["--continue-from", str(target)])

    def test_continuation_is_checked_as_given(self):
        # Resolving first would hide a link through a directory anybody may
        # write, and cut a trailing newline to name a sibling debate.
        ctx = self.prepare()
        target = Path(ctx["log_dir"]) / "debate-existing"
        target.mkdir(parents=True)
        open_dir = self.root / "open"
        open_dir.mkdir()
        open_dir.chmod(0o777)
        (open_dir / "link").symlink_to(target, target_is_directory=True)
        twin = Path(ctx["log_dir"]) / "debate-existing\n"
        twin.mkdir()
        for path, message in ((open_dir / "link", "unsafe log ancestor"),
                              (twin, "name ends in a newline")):
            with self.subTest(path=str(path)):
                result = self.run_context(ctx, "--continue-from", str(path), "--", "topic")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.calls.exists())
                self.assertFalse(Path(ctx["context_file"]).with_name("dispatch.started").exists())
        result = self.run_context(ctx, "--continue-from", str(self.root / "missing"), "--", "topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse((self.root / "missing").exists())

    def test_raw_directory_is_continuation_only(self):
        raw = self.root / "nonstandard parent"
        target = raw / "debate-existing"
        target.mkdir(parents=True)
        ctx = self.prepare("--view=none", "--log-dir=" + str(raw))
        self.assertEqual(self.run_context(ctx, "--", "topic").returncode, 2)
        result = self.run_context(ctx, "--continue-from", str(target), "--", "topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_context(ctx, "--read-receipt").returncode, 0)

    def test_a_team_directory_linked_after_preparation_is_not_dispatched(self):
        # Also what a context prepared by a version that accepted the link
        # looks like. The receipt would be refused after the debate (#445).
        ctx = self.prepare()
        team = Path(ctx["log_dir"])
        team.parent.mkdir(parents=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        team.symlink_to(elsewhere, target_is_directory=True)
        result = self.run_context(ctx, "--", "topic")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("team log directory is a link", result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertFalse(Path(ctx["context_file"]).with_name("dispatch.started").exists())

    def test_a_debate_in_a_linked_team_directory_continues_by_its_physical_path(self):
        archive = self.root / "archive"
        target = archive / "t2" / "debate-existing"
        target.mkdir(parents=True)
        base = self.root / "base"
        base.mkdir()
        (base / "t1").symlink_to(archive / "t2", target_is_directory=True)
        for args in (("--team=t2", "--log-base=" + str(archive)), ("--log-dir=" + str(archive / "t2"),)):
            with self.subTest(args=args):
                ctx = self.prepare("--view=none", *args)
                result = self.run_context(ctx, "--continue-from", str(base / "t1" / target.name), "--", "topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                result = self.run_context(ctx, "--read-receipt")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_linked_log_base_runs_and_its_receipt_is_read(self):
        logs = self.root / "real logs"
        logs.mkdir()
        (self.root / "linked").symlink_to(logs, target_is_directory=True)
        ctx = self.prepare("--view=none", "--team=t1", "--log-base=" + str(self.root / "linked"))
        self.assertEqual(ctx["log_dir"], str(logs / "t1"))
        result = self.run_context(ctx, "--", "topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_context(ctx, "--read-receipt")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_help_and_interrupted_dispatch_never_produce_success(self):
        for args, env in ((("--help",), {}), (("topic",), {"ENGINE_RC": "7"})):
            ctx = self.prepare()
            self.run_context(ctx, "--", *args, **env)
            self.assertEqual(self.run_context(ctx, "--read-receipt").returncode, 2)
        ctx = self.prepare()
        Path(ctx["context_file"]).with_name("dispatch.started").mkdir()
        self.assertEqual(self.run_context(ctx, "--read-receipt").returncode, 2)

    def test_context_permissions_and_symlink_are_rejected(self):
        ctx = self.prepare()
        path = Path(ctx["context_file"])
        path.chmod(0o644)
        self.assertEqual(self.run_context(ctx, "--", "topic").returncode, 2)
        path.chmod(0o600)
        other = path.with_name("saved.json")
        path.rename(other)
        path.symlink_to(other)
        self.assertEqual(self.run_context(ctx, "--", "topic").returncode, 2)

    def test_signals_wait_for_engine_cleanup_and_leave_no_success_status(self):
        for sig, expected in ((signal.SIGINT, 130), (signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with self.subTest(signal=sig):
                self.assert_signal_cleanup(sig, expected)

    def assert_signal_cleanup(self, sig, expected):
        ctx = self.prepare()
        pid_file = Path(str(self.calls) + ".pid")
        pid_file.unlink(missing_ok=True)
        run = subprocess.Popen([str(self.plugin / "bin/run-debate.sh"), "--host=claude", "--context", ctx["context_file"],
                                "--", "topic"], cwd=self.workspace, env=self.env | {"ENGINE_WAIT": "1"},
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 4
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(pid_file.exists())
        child = int(pid_file.read_text())
        run.send_signal(sig)
        out, err = run.communicate(timeout=5)
        self.assertEqual(run.returncode, expected, out + err)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)
        self.assertFalse(Path(ctx["context_file"]).with_name("dispatch-status.json").exists())

    def test_host_is_required_before_marking_dispatch(self):
        ctx = self.prepare()
        result = self.cli('run-debate.sh', '--context', ctx['context_file'], '--', 'topic')
        self.assertEqual(result.returncode, 2)
        self.assertIn('--host', result.stderr)
        self.assertFalse(Path(ctx['context_file']).with_name('dispatch.started').exists())

    def test_private_markers_do_not_change_engine_umask(self):
        ctx = self.prepare()
        result = process_group.run([str(self.plugin / 'bin/run-debate.sh'), '--host=claude',
                                    '--context', ctx['context_file'], '--', 'topic'],
                                   cwd=self.workspace, env=self.env, capture_output=True,
                                   text=True, umask=0o022, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((Path(ctx['log_dir']) / 'debate-fixture').stat().st_mode & 0o777, 0o755)
        self.assertEqual(Path(ctx['receipt']).stat().st_mode & 0o777, 0o600)
        self.assertEqual(Path(ctx['context_file']).with_name('dispatch-status.json').stat().st_mode & 0o777, 0o600)


class TerminalDetectionTests(ViewFixture):
    def test_terminal_capability_and_outer_client_selection(self):
        # Test the production selector with capability/client dependencies;
        # no installed terminal, app permission, or native GUI is needed.
        script = r'''
. "$1/lib/view.sh"
view_ghostty_supported() { [ "$GHOSTTY_AVAILABLE" = 1 ]; }
view_tmux() { printf '%s\n' "$CLIENT_TERMS"; }
view_select_terminal "$2"
'''
        cases = [
            ('auto', 'ghostty', '', '', '1', 'ghostty', 0),
            ('auto', 'ghostty', '', '', '0', 'terminal', 0),
            ('auto', 'tmux', 'fake', 'xterm-ghostty truecolor', '1', 'ghostty', 0),
            ('auto', 'tmux', 'fake', 'xterm-ghostty truecolor\nxterm-256color truecolor', '1', 'terminal', 0),
            ('auto', 'ghostty', 'fake', 'xterm-256color truecolor', '1', 'terminal', 0),
            ('ghostty', 'ghostty', '', '', '0', '', 1),
            ('terminal', 'ghostty', '', '', '1', 'terminal', 0),
        ]
        for requested, outer, tmux, clients, available, expected, rc in cases:
            with self.subTest(requested=requested, outer=outer, clients=clients, available=available):
                result = process_group.run(['bash', '-c', script, 'bash', str(self.plugin), requested],
                                           env=self.env | dict(TERM_PROGRAM=outer, TMUX=tmux,
                                                               CLIENT_TERMS=clients, GHOSTTY_AVAILABLE=available),
                                           capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)


class OpenViewTests(ViewFixture):
    def test_ghostty_login_wrapper_reaches_tmux_without_double_exec(self):
        # Replay Ghostty v1.3.1's macOS shell-command wrapper without opening
        # an app. Paths include spaces/apostrophes from ViewFixture.
        ctx = self.prepare('--view=tmux')
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        calls = self.launcher(attach=True)
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=ghostty')
        self.assertEqual(result.returncode, 0, result.stderr)
        script, command, cwd = json.loads(calls.read_text().splitlines()[0])
        self.assertTrue(script.endswith('open-ghostty.applescript'))
        recorded = self.root / 'wrapped-attach.json'
        fake = ROOT / 'tests/fake_tmux.py'
        tmux = self.tools / 'tmux'
        tmux.write_text(f'#!{sys.executable}\n' + f'''
import json,os,pathlib,sys
args=sys.argv[1:]
if len(args)>2 and args[2]=='attach-session':
 pathlib.Path({str(recorded)!r}).write_text(json.dumps(dict(args=args,tmux=os.environ.get('TMUX'),pane=os.environ.get('TMUX_PANE'))))
else:
 os.execv(sys.executable,[sys.executable,{str(fake)!r},*args])
''')
        tmux.chmod(0o755)
        wrapped = process_group.run(['/bin/bash', '--noprofile', '--norc', '-c', 'exec -l ' + command],
                                    cwd=cwd, env=self.env | dict(TMUX='outer-session', TMUX_PANE='%999'),
                                    text=True, capture_output=True, timeout=5)
        self.assertEqual(wrapped.returncode, 0, wrapped.stderr)
        self.assertEqual(json.loads(recorded.read_text()), dict(
            args=['-S', ctx['socket'], 'attach-session', '-t', '=' + ctx['session']],
            tmux=None, pane=None))

    def launcher(self, *, attach=False, delay=0, error='', rc=0):
        calls = self.root / 'launcher-calls.jsonl'
        path = self.tools / 'osascript'
        path.write_text(f'#!{sys.executable}\n' + f'''
import json,os,pathlib,sys,time
with open({str(calls)!r},'a') as f:f.write(json.dumps(sys.argv[1:])+'\\n')
time.sleep({delay!r})
if {attach!r}:
 path=pathlib.Path(os.environ['FAKE_TMUX_STATE']);state=json.loads(path.read_text());state['clients']='new-client\\n'
 temporary=path.with_suffix('.launch');temporary.write_text(json.dumps(state));os.replace(temporary,path)
print('test-owned-window')
print({error!r},file=sys.stderr)
sys.exit({rc!r})
''')
        path.chmod(0o755)
        return calls

    def test_manual_context_never_launches_terminal(self):
        self.tool("osascript", 'echo unexpected >&2; exit 99\n')
        ctx = self.prepare()
        result = self.cli("open-view.sh", "--context", ctx["context_file"])
        self.assertEqual(result.returncode, 2)
        out = json.loads(result.stdout)
        self.assertEqual(out["reason_code"], "no-view")
        self.assertIs(out["view_verified"], False)

    def test_existing_client_is_reused_without_window(self):
        ctx = self.prepare("--view=tmux")
        state = self.read_state()
        state["clients"] = "existing-client\n"
        self.state.write_text(json.dumps(state))
        self.tool("osascript", 'exit 99\n')
        result = self.cli("open-view.sh", "--context", ctx["context_file"])
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], "attached")
        self.assertIs(out["view_verified"], True)

    def test_jq_failing_after_geometry_output_is_a_changed_view(self):
        ctx = self.prepare("--view=tmux")
        state = self.read_state()
        state["clients"] = "existing-client\n"
        self.state.write_text(json.dumps(state))
        self.tool("osascript", 'exit 99\n')
        self.jq_failing_after_geometry_output()
        result = self.cli("open-view.sh", "--context", ctx["context_file"])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["reason_code"], "changed-view")
        self.assertIs(out["view_verified"], False)

    def test_jq_failing_after_context_cwd_output_is_rejected(self):
        ctx = self.prepare("--view=tmux")
        state = self.read_state()
        state["clients"] = "existing-client\n"
        self.state.write_text(json.dumps(state))
        self.tool("osascript", 'exit 99\n')
        self.jq_failing_after_output(".cwd")
        result = self.cli("open-view.sh", "--context", ctx["context_file"])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("invalid context", result.stderr)

    def test_jq_failing_after_open_view_field_output_is_rejected(self):
        # view_wait_ready reads .team and .log_dir from the record after open-view.sh
        # reads them from the context; the client check ends the run before .cwd.
        for query, code in ((".status", "setup-failed"), (".tmux_bin", "setup-failed"),
                            (".socket", "setup-failed"), (".session", "setup-failed"),
                            (".team", "setup-failed"), (".log_dir", "setup-failed"),
                            (".type", "changed-view")):
            with self.subTest(query=query):
                ctx = self.prepare("--view=tmux")
                state = self.read_state()
                state["clients"] = "existing-client\n"
                self.state.write_text(json.dumps(state))
                self.tool("osascript", 'exit 99\n')
                calls = self.jq_failing_nth(query, 1)
                result = self.cli("open-view.sh", "--context", ctx["context_file"])
                self.tools.joinpath("jq").unlink()
                self.assertGreaterEqual(calls(), 1)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                out = json.loads(result.stdout)
                self.assertEqual(out["reason_code"], code)
                self.assertTrue(out["reason"])
                self.assertEqual(out["user_message"], self.unverified_message(out["reason"]))
                self.assertIs(out["view_verified"], False)

    @staticmethod
    def unverified_message(reason):
        return ("Automatic window opening was not completed: " + reason + "\nThe prepared view "
                "could not be verified, so no attach command is given; prepare the view again.")

    def test_unverified_view_failure_does_not_offer_attach(self):
        # Each branch fails before open-view.sh has verified the view, so the message
        # must not say it "remains ready" or hand over the attach command (#378).
        fake = shlex.quote(str(ROOT / "tests/fake_tmux.py"))
        python = shlex.quote(sys.executable)

        def tmux_failing(pattern):
            # Compare each argument whole, so the socket path in `-S <path>` cannot match.
            self.tool("tmux", f'for a in "$@"; do [ "$a" = {shlex.quote(pattern)} ] && exit 1; done\n'
                      f'exec {python} {fake} "$@"\n')

        def window_option(ctx, name, value):
            state = self.read_state()
            win = next(v for v in state["windows"].values() if v.get("session") == ctx["session"])
            win["options"][name] = value
            self.state.write_text(json.dumps(state))

        def not_ready(ctx):
            state = self.read_state()
            for options in state.get("pane_options", {}).values():
                options.pop("@debate-view-ready", None)
            self.state.write_text(json.dumps(state))

        cases = (
            ("unreachable", lambda ctx: self.tool("tmux", "exit 1\n"),
             "setup-failed", "Cannot reach the prepared tmux view."),
            ("changed", lambda ctx: self.jq_failing_after_geometry_output(),
             "changed-view", "View identity or geometry changed; prepare it again."),
            ("owner lookup", lambda ctx: tmux_failing("@debate-view-owner"),
             "changed-view", "Cannot verify ownership."),
            ("unmanaged", lambda ctx: window_option(ctx, "@debate-view-owner", "someone-else"),
             "changed-view", "Unmanaged session."),
            ("not ready", not_ready,
             "not-ready", "Viewers are not ready; prepare the view again."),
            ("clients", lambda ctx: tmux_failing("list-clients"),
             "setup-failed", "Cannot inspect attached clients."),
        )
        initial = self.state.read_text()
        for name, setup, code, reason in cases:
            with self.subTest(name):
                self.tools.joinpath("jq").unlink(missing_ok=True)
                self.tool("tmux", f'exec {python} {fake} "$@"\n')
                self.state.write_text(initial)
                ctx = self.prepare("--view=tmux")
                self.tool("osascript", 'echo unexpected >&2; exit 99\n')
                setup(ctx)
                result = self.cli("open-view.sh", "--context", ctx["context_file"])
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                out = json.loads(result.stdout)
                self.assertEqual((out["status"], out["reason_code"], out["reason"]),
                                 ("open-failed", code, reason))
                self.assertEqual(out["user_message"], self.unverified_message(reason))
                self.assertIs(out["view_verified"], False)

    def test_jq_failing_after_launch_cwd_output_does_not_launch(self):
        ctx = self.prepare('--view=tmux')
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        launches = self.launcher(attach=True)
        calls = self.jq_failing_nth('.cwd', 2)
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=ghostty')
        self.assertEqual(calls(), 2)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['reason_code'], 'setup-failed')
        self.assertTrue(out['reason'])
        # The same reason_code as the unverified setup failures, after verification (#385).
        self.assertIs(out['view_verified'], True)
        self.assertFalse(launches.exists())

    def test_silent_launcher_failure_has_its_own_reason(self):
        ctx = self.prepare('--view=tmux')
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        # The stub writes only a newline to stderr, which $(cat) strips (#375).
        launches = self.launcher(rc=1)
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=ghostty')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual((out['status'], out['reason_code']), ('open-failed', 'open-failed'))
        self.assertEqual(out['reason'], 'the terminal launcher failed without an error message')
        self.assertIn(out['reason'], out['user_message'])
        self.assertIn(ctx['attach_command'], out['user_message'])
        self.assertEqual(len(launches.read_text().splitlines()), 1)

    def mktemp_failing_for(self, pattern):
        """A mktemp that fails when an argument matches the case pattern, else the real one."""
        real = shlex.quote(shutil.which('mktemp'))
        return self.tool('mktemp', f'for a in "$@"; do case "$a" in {pattern}) '
                         f"echo 'mktemp: boom' >&2; exit 1 ;; esac; done\nexec {real} \"$@\"\n")

    def rm_refusing_open_error(self):
        """An rm that refuses each open-error.* operand and removes the others, like a partial failure."""
        real = shlex.quote(shutil.which('rm'))
        return self.tool('rm', 'status=0\nfor a in "$@"; do case "$a" in -*) ;;\n'
                         "  */open-error.*) echo 'rm: boom' >&2; status=1 ;;\n"
                         f'  *) {real} -f -- "$a" || status=1 ;;\nesac; done\nexit "$status"\n')

    def ghostty_open(self, ctx):
        return self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=ghostty')

    def test_capture_file_failure_reports_setup_failed_and_leaves_nothing(self):
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        for name, pattern in (('open-error', '*/open-error.*'), ('open-output', '*/open-output.*'),
                              ('every call', '*')):
            with self.subTest(fails=name):
                ctx = self.prepare('--view=tmux')
                launches = self.launcher(rc=1)
                launches.unlink(missing_ok=True)
                context_dir = Path(ctx['context_file']).parent
                before = sorted(p.name for p in context_dir.iterdir())
                shim = self.mktemp_failing_for(pattern)
                try:
                    result = self.ghostty_open(ctx)
                finally:
                    shim.unlink()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                out = json.loads(result.stdout)
                self.assertEqual((out['status'], out['reason_code']), ('open-failed', 'setup-failed'))
                self.assertTrue(out['reason'])
                self.assertIn(ctx['attach_command'], out['user_message'])
                self.assertIn('mktemp: boom', result.stderr)
                self.assertFalse(launches.exists())
                self.assertEqual(sorted(p.name for p in context_dir.iterdir()), before)

    def test_capture_cleanup_failure_keeps_exit_2(self):
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        for name, code in (('second mktemp fails', 'setup-failed'), ('launcher fails', 'open-failed')):
            with self.subTest(case=name):
                ctx = self.prepare('--view=tmux')
                launches = self.launcher(rc=1, error='launcher boom')
                launches.unlink(missing_ok=True)
                context_dir = Path(ctx['context_file']).parent
                before = {p.name for p in context_dir.iterdir()}
                shims = [self.rm_refusing_open_error()]
                if code == 'setup-failed':
                    shims.append(self.mktemp_failing_for('*/open-output.*'))
                try:
                    result = self.ghostty_open(ctx)
                finally:
                    for shim in shims:
                        shim.unlink()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)['reason_code'], code)
                self.assertIn('rm: boom', result.stderr)
                left = {p.name for p in context_dir.iterdir()} - before
                self.assertEqual([n.split('.')[0] for n in left], ['open-error'], left)
                if code == 'setup-failed':
                    self.assertFalse(launches.exists())
                else:
                    self.assertEqual(len(launches.read_text().splitlines()), 1)

    def test_client_attaching_after_a_post_window_launcher_failure_is_found(self):
        # Both AppleScripts create the window before steps that can still fail (#380).
        # The first two list-clients after the launcher answer empty, every later one
        # answers the client, so the poll must retry: call order decides, not timing.
        ctx = self.prepare('--view=tmux')
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        calls = self.root / 'launcher-calls.jsonl'
        stub = self.tools / 'osascript'
        stub.write_text(f'#!{sys.executable}\n' + f'''
import fcntl,json,os,sys
with open({str(calls)!r},'a') as f:f.write(json.dumps(sys.argv[1:])+'\\n')
path=os.environ['FAKE_TMUX_STATE']
with open(path+'.lock','w') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX)
 with open(path) as f:state=json.load(f)
 state['clients_queue']=['','']
 state['clients']='late-client\\n'
 with open(path+'.launch','w') as f:json.dump(state,f)
 os.replace(path+'.launch',path)
print('execution error: window handle lookup failed (-1728)',file=sys.stderr)
sys.exit(1)
''')
        stub.chmod(0o755)
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=ghostty')
        out = json.loads(result.stdout)
        self.assertEqual((result.returncode, out['status'], out['reason_code']), (0, 'attached', ''),
                         result.stdout + result.stderr)
        self.assertEqual(len(calls.read_text().splitlines()), 1)
        self.assertEqual(self.read_state()['clients_queue'], [])

    LOST = ('\nThe prepared view could no longer be verified after the launch, '
            'so no attach command is given; prepare the view again.')

    def damaging_launcher(self, ctx, damage, rc, error):
        """An osascript stub that changes the view the way `damage` names, then exits.

        The state change is made under fake tmux's own lock, so no tmux call sees half of it."""
        fake = f'{shlex.quote(sys.executable)} {shlex.quote(str(ROOT / "tests/fake_tmux.py"))} "$@"'
        run_fake = f'exec {fake}\n'
        answered = shlex.quote(str(self.root / 'list-clients-answered'))
        # Compare each argument whole, so the socket path in `-S <path>` cannot match.
        shims = {
            'server gone': 'exit 1\n',
            'list-clients fails': 'for a in "$@"; do [ "$a" = list-clients ] && exit 1; done\n' + run_fake,
            # The first list-clients after the launch answers (empty), every later one fails.
            # The marker is written only once fake tmux has answered with status 0.
            'answers once, then fails': f'for a in "$@"; do [ "$a" = list-clients ] && '
                                        f'{{ [ -e {answered} ] && exit 1; {fake}; rc=$?; '
                                        f'[ "$rc" = 0 ] && : > {answered}; exit "$rc"; }}; done\n' + run_fake,
        }
        (self.root / 'list-clients-answered').unlink(missing_ok=True)
        stub = self.tools / 'osascript'
        stub.write_text(f'#!{sys.executable}\n' + f'''
import fcntl,json,os,pathlib,sys
damage,session,tools={damage!r},{ctx['session']!r},pathlib.Path({str(self.tools)!r})
shim={shims.get(damage)!r}
if shim is not None:(tools/'tmux').write_text('#!/bin/sh\\n'+shim)
path=os.environ['FAKE_TMUX_STATE']
with open(path+'.lock','w') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX)
 with open(path) as f:state=json.load(f)
 wid,win=next((k,v) for k,v in state['windows'].items() if v.get('session')==session)
 record=json.loads(win['options']['@debate-view'])
 if damage=='session gone':del state['windows'][wid]
 if damage in('re-prepared','replaced with a client'):
  record['nonce']='replacement-nonce'
  win['options']['@debate-view']=json.dumps(record)
  win['options']['@debate-view-complete']='replacement-nonce'
  for pane in(record['gen'],record['crit']):
   options=state['pane_options'][pane]
   ready=json.loads(options['@debate-view-ready']);ready['nonce']='replacement-nonce'
   options['@debate-view-ready']=json.dumps(ready)
 if damage=='replaced with a client':state['clients']='new-client\\n'
 if damage=='viewer died':state.setdefault('dead',{{}})[record['gen']]=1
 if damage=='one failed probe':
  state['fail']={{'list-clients':state.get('counts',{{}}).get('list-clients',0)+1}}
  state['clients']='late-client\\n'
 with open(path+'.launch','w') as f:json.dump(state,f)
 os.replace(path+'.launch',path)
print('test-owned-window')
print({error!r},file=sys.stderr)
sys.exit({rc!r})
''')
        stub.chmod(0o755)

    def test_view_lost_during_the_launch_is_not_reported_verified(self):
        # VIEW_OK is set before the launch; every result after it must check the view
        # again, or a view gone by then is reported verified and strict tmux dispatches (#407).
        self.tool('uname', 'echo Darwin\n')
        with (self.plugin / 'lib/view.sh').open('a') as f:
            f.write('\nview_ghostty_supported() { return 0; }\n')
        fake = shlex.quote(str(ROOT / 'tests/fake_tmux.py'))
        python = shlex.quote(sys.executable)
        pending = ('Window launch requested; tmux attachment is unconfirmed. Check the new '
                   'window before attempting another attachment.')
        consent = ('Automation consent may still be pending; the window may appear later. '
                   'Check the new window/client before attempting another attachment.')
        ok, boom, timeout = (0, ''), (1, 'launcher boom'), (1, 'AppleEvent timed out. (-1712)')
        # (launcher, damage, exit code, status, reason_code, view_verified)
        cases = (
            (ok, 'none', 0, 'launch-requested', 'attachment-unconfirmed', True),
            (boom, 'none', 2, 'open-failed', 'open-failed', True),
            (timeout, 'none', 0, 'launch-requested', 'automation-timeout', True),
            (ok, 'server gone', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (boom, 'server gone', 2, 'open-failed', 'open-failed', False),
            (timeout, 'server gone', 0, 'launch-requested', 'automation-timeout', False),
            (ok, 'session gone', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (ok, 're-prepared', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (ok, 'viewer died', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (ok, 'replaced with a client', 0, 'attached', '', False),
            (boom, 'replaced with a client', 0, 'attached', '', False),
            (ok, 'list-clients fails', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (ok, 'answers once, then fails', 0, 'launch-requested', 'attachment-unconfirmed', False),
            (ok, 'one failed probe', 0, 'attached', '', True),
        )
        initial = self.state.read_text()
        for (rc, error), damage, code, status, reason_code, verified in cases:
            with self.subTest(launcher=error or 'ok', damage=damage):
                self.tool('tmux', f'exec {python} {fake} "$@"\n')
                self.state.write_text(initial)
                ctx = self.prepare('--view=tmux')
                self.damaging_launcher(ctx, damage, rc, error)
                result = self.ghostty_open(ctx)
                out = json.loads(result.stdout)
                self.assertEqual((result.returncode, out['status'], out['reason_code']),
                                 (code, status, reason_code), result.stdout + result.stderr)
                self.assertIs(out['view_verified'], verified)
                # The probe-sequence rows must have gone through their transition.
                if damage == 'answers once, then fails':
                    # The marker exists only once a post-launch list-clients answered with status 0.
                    self.assertTrue((self.root / 'list-clients-answered').exists())
                if damage == 'one failed probe':
                    state = self.read_state()
                    self.assertGreater(state['counts']['list-clients'], state['fail']['list-clients'])
                attach = ctx['attach_command']
                if status == 'attached':
                    want = ('Live view is attached. Terminal client attachment verified.' if verified
                            else 'A terminal client attached, but the prepared view could no '
                            'longer be verified after the launch; prepare the view again.')
                elif status == 'open-failed':
                    want = ('Automatic window opening was not completed: ' + error
                            + '\nThe background view remains ready. In another terminal on the '
                            'same machine/user, run:\n' + attach) if verified \
                        else self.unverified_message(error)
                else:
                    want = (pending if reason_code == 'attachment-unconfirmed' else consent) \
                        + ('' if verified else self.LOST)
                self.assertEqual(out['user_message'], want)
                if not verified:
                    self.assertNotIn(attach, out['user_message'])

    def test_launch_cwd_is_read_after_the_client_and_host_checks(self):
        for env, status, code in (({}, 'attached', ''), ({'SSH_CONNECTION': 'remote'}, 'open-failed', 'unsupported-host')):
            with self.subTest(env=env):
                ctx = self.prepare('--view=tmux')
                state = self.read_state()
                state['clients'] = '' if env else 'existing-client\n'
                self.state.write_text(json.dumps(state))
                self.tool('osascript', 'exit 99\n')
                calls = self.jq_failing_nth('.cwd', 2)
                result = self.cli('open-view.sh', '--context', ctx['context_file'], **env)
                self.tools.joinpath('jq').unlink()
                self.assertEqual(calls(), 1)
                out = json.loads(result.stdout)
                self.assertEqual((out['status'], out['reason_code']), (status, code))
                self.assertIs(out['view_verified'], True)

    def test_remote_environment_only_returns_instructions(self):
        ctx = self.prepare("--view=tmux")
        result = self.cli("open-view.sh", "--context", ctx["context_file"], SSH_CONNECTION="remote")
        self.assertEqual(result.returncode, 2)
        out = json.loads(result.stdout)
        self.assertEqual(out["reason_code"], "unsupported-host")
        self.assertIs(out["view_verified"], True)
        # The view was verified before the host check, so it is still offered (#378).
        self.assertEqual(out["user_message"], "Automatic window opening was not completed: "
                         + out["reason"] + "\nThe background view remains ready. In another "
                         "terminal on the same machine/user, run:\n" + ctx["attach_command"])

    @unittest.skipUnless(sys.platform == "darwin", "macOS terminal availability")
    def test_automation_denial_is_distinct_and_args_are_quoted(self):
        calls = self.root / "osascript-args.json"
        stub = self.tools / "osascript"
        stub.write_text(f"#!{sys.executable}\nimport json,pathlib,sys\n"
                        f"pathlib.Path({str(calls)!r}).write_text(json.dumps(sys.argv[1:]))\n"
                        "print('Not authorized to send Apple events. (-1743)',file=sys.stderr)\n"
                        "sys.exit(1)\n")
        stub.chmod(0o755)
        ctx = self.prepare("--view=tmux")
        result = self.cli("open-view.sh", "--context", ctx["context_file"], "--terminal=terminal")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["reason_code"], "automation-denied")
        script, command, cwd = json.loads(calls.read_text())
        self.assertTrue(script.endswith("open-terminal.applescript"))
        self.assertEqual(cwd, str(self.workspace))
        self.assertEqual(shlex.split(command)[0], 'exec')
        self.assertEqual(shlex.split(command)[-1], "=" + ctx["session"])
        self.assertIn("-u TMUX -u TMUX_PANE", command)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS terminal availability')
    def test_launch_success_requires_attachment_and_avoids_reopening(self):
        calls = self.launcher(attach=True)
        ctx = self.prepare('--view=tmux')
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'attached')
        self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(len(calls.read_text().splitlines()), 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS terminal availability')
    def test_successful_launch_without_client_is_unconfirmed(self):
        self.launcher()
        ctx = self.prepare('--view=tmux')
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['status'], 'launch-requested')
        self.assertIs(out['view_verified'], True)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS terminal availability')
    def test_sandbox_denial_keeps_ready_view_and_reports_attach(self):
        self.launcher(error='Connection Invalid: com.apple.hiservices-xpcservice', rc=1)
        ctx = self.prepare('--view=tmux')
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(result.returncode, 2)
        data = json.loads(result.stdout)
        self.assertEqual(data['status'], 'open-failed')
        self.assertEqual(data['reason_code'], 'sandbox-denied')
        self.assertEqual(data['attach_command'], ctx['attach_command'])
        self.assertIs(data['view_verified'], True)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS terminal availability')
    def test_native_event_timeout_is_pending_not_failed_or_duplicate(self):
        calls = self.launcher(error='AppleEvent timed out. (-1712)', rc=1)
        ctx = self.prepare('--view=tmux')
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['status'], 'launch-requested')
        self.assertEqual(data['reason_code'], 'automation-timeout')
        self.assertIn('consent', data['reason'].lower())
        self.assertEqual(len(calls.read_text().splitlines()), 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS terminal availability')
    def test_slow_consent_is_not_killed_at_five_seconds(self):
        self.launcher(attach=True, delay=6)
        ctx = self.prepare('--view=tmux')
        result = self.cli('open-view.sh', '--context', ctx['context_file'], '--terminal=terminal')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'attached')


class RealEngineDispatchTests(ViewFixture):
    def test_both_host_pipelines_and_custom_root_continuation_use_receipts(self):
        stub = self.root / "recording provider"
        response = "Opening or critique.\n\nVerdict: STRENGTHEN\n"
        stub.write_text(f"#!{sys.executable}\n" + f'''
import json, pathlib, sys
args=sys.argv[1:]
if args == ['auth','status','--json']:
 print('{{"loggedIn":true,"authMethod":"fixture"}}');sys.exit(0)
sys.stdin.read()
response={response!r}
if '--output-last-message' in args:
 pathlib.Path(args[args.index('--output-last-message')+1]).write_text(response)
print(response)
''')
        stub.chmod(0o755)
        config = self.root / "models.json"
        config.write_text('{"models":{},"roles":{}}')
        self.env.update(AGY_CLI=str(stub), CODEX_CLI=str(stub), CLAUDE_CLI=str(stub),
                        AGENT_TEAM_MODELS_CONFIG=str(config))
        for host in ("claude", "codex", "agy"):
            with self.subTest(host=host):
                base = self.root / (host + " custom logs")
                ctx = self.prepare("--view=none", "--team=" + host, "--log-base=" + str(base))
                result = self.cli("run-debate.sh", "--host=" + host, "--context", ctx["context_file"],
                                  "--", "-n", "2", "self-contained fixture topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = self.cli("run-debate.sh", "--read-receipt", "--context", ctx["context_file"])
                self.assertEqual(receipt.returncode, 0, receipt.stderr)
                data = json.loads(receipt.stdout)
                self.assertEqual(data["critic_round"], 2)
                self.assertEqual(Path(data["debate_dir"]).parent, base / host)
                again = self.prepare("--view=none", "--team=" + host, "--log-base=" + str(base))
                result = self.cli("run-debate.sh", "--host=" + host, "--context", again["context_file"],
                                  "--continue-from", data["debate_dir"], "--", "-n", "2", "self-contained fixture topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                receipt = self.cli("run-debate.sh", "--read-receipt", "--context", again["context_file"])
                self.assertEqual(receipt.returncode, 0, receipt.stderr)
                self.assertEqual(json.loads(receipt.stdout)["debate_dir"], data["debate_dir"])
                self.assertEqual(json.loads(receipt.stdout)["critic_round"], 4)


class RealTmuxFixture(ViewFixture):
    def setUp(self):
        super().setUp()
        self.tool("tmux", f"exec {shlex.quote(REAL_TMUX)} -f /dev/null \"$@\"\n")
        self.socket = self.root / ("tmux-" + str(os.getuid())) / "default"
        self.viewers = set()
        self.addCleanup(self.stop_server)

    def tmux(self, *args):
        return process_group.run([REAL_TMUX, "-S", str(self.socket), *args],
                                 capture_output=True, text=True, timeout=5)

    def prepare(self, *args, **env):
        ctx = super().prepare(*args, **env)
        # Every pane runs its viewer as the pane's own process, the leader of its group.
        # Noted while the server answers, so teardown need not ask a server that may be gone.
        panes = self.tmux("list-panes", "-a", "-F", "#{pane_pid}")
        self.assertEqual(panes.returncode, 0, panes)
        self.viewers.update(int(pid) for pid in panes.stdout.split())
        return ctx

    def live_viewers(self):
        """The (pid, command) rows of the noted PIDs that are still a viewer from this fixture."""
        if not self.viewers:
            return []
        listed = process_group.run(["ps", "-ww", "-o", "pid=", "-o", "args=", "-p", ",".join(map(str, sorted(self.viewers)))],
                                   capture_output=True, text=True, timeout=10)
        # ps exits 1, printing nothing, when none of the PIDs exists. Anything else failed.
        none_left = listed.returncode == 1 and not (listed.stdout + listed.stderr).strip()
        self.assertTrue(listed.returncode == 0 or none_left, listed)
        rows = []
        for line in listed.stdout.splitlines():
            pid, _, command = line.strip().partition(" ")
            # A reused PID would name some other command.
            if str(self.plugin) in command and "tail-role.sh" in command:
                rows.append((int(pid), command.strip()))
        return rows

    def stop_server(self):
        problems = []
        try:
            stopped = process_group.run([REAL_TMUX, "-S", str(self.socket), "kill-server"],
                                        capture_output=True, text=True, timeout=5)
            if self.viewers and stopped.returncode:
                problems.append(f"kill-server failed: {stopped}")
        except subprocess.TimeoutExpired as error:
            problems.append(f"kill-server timed out: {error}")
        # Each viewer has lost its terminal and must end on its own. One that does not can
        # hold a core until someone notices, so it fails the test and is killed here.
        deadline = time.monotonic() + 10
        while True:
            left = self.live_viewers()
            if not left or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        for pid, _ in left:
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if left:
            problems.append(f"viewers outlived their tmux server and were killed: {left}")
        self.assertEqual(problems, [])


@unittest.skipUnless(REAL_TMUX, "tmux is not installed")
class RealViewTests(RealTmuxFixture):
    def test_real_two_role_output_reuse_and_dead_viewer_recovery(self):
        ctx = self.prepare("--view=tmux", AGENT_TEAM="real-test")
        run = Path(ctx["log_dir"]) / "debate-fixture"
        run.mkdir(parents=True)
        (run.parent / "latest-debate").symlink_to(run.name)
        # Use the actual selection publisher (schema and atomicity are its job).
        script = '. "$1/lib/selection.sh"; debate_selection_publish "$2" "$3"'
        subprocess.run(["bash", "-c", script, "bash", str(self.plugin), ctx["log_dir"], str(run)],
                       env=self.env, check=True, capture_output=True)
        (run / "stream-gen.log").write_text("GEN-205-SAME-DIRECTORY\n")
        (run / "stream-crit.log").write_text("CRIT-205-SAME-DIRECTORY\n")
        panes = self.tmux("list-panes", "-t", "=" + ctx["session"], "-F", "#{pane_id}").stdout.splitlines()
        self.assertEqual(len(panes), 2)
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            captures = [self.tmux("capture-pane", "-p", "-t", pane).stdout for pane in panes]
            if "GEN-205-SAME-DIRECTORY" in captures[0] and "CRIT-205-SAME-DIRECTORY" in captures[1]:
                break
            time.sleep(0.2)
        self.assertIn("GEN-205-SAME-DIRECTORY", captures[0])
        self.assertIn("CRIT-205-SAME-DIRECTORY", captures[1])
        again = self.prepare("--view=tmux", AGENT_TEAM="real-test")
        self.assertEqual(ctx["session"], again["session"])
        self.assertEqual(self.tmux("list-panes", "-t", "=" + ctx["session"], "-F", "#{pane_id}").stdout.splitlines(), panes)
        self.tmux("send-keys", "-t", panes[0], "q")
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if self.tmux("display-message", "-p", "-t", panes[0], "#{pane_dead}").stdout.strip() == "1": break
            time.sleep(0.1)
        self.prepare("--view=tmux", AGENT_TEAM="real-test")
        self.assertEqual(self.tmux("display-message", "-p", "-t", panes[0], "#{pane_dead}").stdout.strip(), "0")


@unittest.skipUnless(REAL_TMUX, "tmux is not installed")
class PruneViewTests(RealTmuxFixture):
    """Issue #216: `team-3pane.sh --prune` reports, never removes."""

    def setUp(self):
        super().setUp()
        real_date = shutil.which("date", path=os.environ["PATH"])
        self.tool("date", '[ "$1" = +%s ] && [ -n "${FAKE_NOW:-}" ] && { echo "$FAKE_NOW"; exit 0; }\n'
                          f'exec {shlex.quote(real_date)} "$@"\n')

    def view(self, team="prune-test"):
        ctx = self.prepare("--view=tmux", AGENT_TEAM=team)
        self.assertEqual(ctx["status"], "ready-detached")
        return ctx

    def later(self, session):
        out = self.tmux("display-message", "-p", "-t", "=" + session + ":", "#{window_activity}").stdout
        return str(int(out) + 7200)

    def prune(self, *args, rc=0, **env):
        result = self.cli("team-3pane.sh", *(args or ("--prune",)), **env)
        self.assertEqual(result.returncode, rc, result.stdout + result.stderr)
        return result

    def rows(self, result):
        rows = {}
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) == 4 and fields[0] in ("keep", "remove"):
                rows[fields[1]] = (fields[0], fields[3])
        return rows

    def kept(self, session, **env):
        action, reason = self.rows(self.prune(FAKE_NOW=self.later(session), **env))[session]
        self.assertEqual(action, "keep")
        return reason

    def test_recent_view_is_kept_then_reported_with_a_command_removing_only_it(self):
        session = self.view()["session"]
        self.tmux("new-session", "-d", "-s", "mine", "exec /bin/sleep 600")
        self.assertEqual(self.rows(self.prune()),
                         {session: ("keep", "recently active (within 60 min)")})
        result = self.prune(FAKE_NOW=self.later(session))
        self.assertEqual(self.rows(result),
                         {session: ("remove", "idle for over 60 min, no client, no debate lock")})
        sid = self.tmux("display-message", "-p", "-t", "=" + session + ":", "#{session_id}").stdout.strip()
        quote = lambda text: "'" + text.replace("'", "'\\''") + "'"
        expected = "  %s -S %s kill-session -t %s" % (
            quote(str(self.tools / "tmux")), quote(str(self.socket)), quote(sid))
        commands = [l for l in result.stdout.splitlines() if "kill-session" in l]
        self.assertEqual(commands, [expected])
        self.assertNotIn("stops it", result.stdout)
        self.assertEqual(self.tmux("has-session", "-t", "=" + session).returncode, 0)
        # The name is taken by another session before the command runs: the
        # command still removes the verified session, by id, and only it.
        self.assertEqual(self.tmux("rename-session", "-t", sid, "debate-view-moved").returncode, 0)
        self.assertEqual(self.tmux("new-session", "-d", "-s", session, "exec /bin/sleep 600").returncode, 0)
        process_group.run(shlex.split(commands[0]), env=self.env, check=True, timeout=5)
        self.assertNotEqual(self.tmux("has-session", "-t", sid).returncode, 0)
        self.assertEqual(self.tmux("has-session", "-t", "=" + session).returncode, 0)
        self.assertEqual(self.tmux("has-session", "-t", "=mine").returncode, 0)

    def test_last_sessions_note_needs_every_session_removable(self):
        session = self.view()["session"]
        result = self.prune(FAKE_NOW=self.later(session))
        self.assertIn("These are the only sessions on this server; removing them all stops it", result.stdout)

    def test_attached_client_keeps_the_view(self):
        session = self.view()["session"]
        client = subprocess.Popen([REAL_TMUX, "-S", str(self.socket), "-C", "attach", "-t", "=" + session],
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def reap():
            client.stdin.close()
            client.terminate()
            client.wait(timeout=5)
        self.addCleanup(reap)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self.tmux("list-clients", "-t", "=" + session).stdout:
            time.sleep(0.1)
        self.assertTrue(self.tmux("list-clients", "-t", "=" + session).stdout)
        self.assertEqual(self.kept(session), "a client is attached")

    def test_failglob_from_bash_env_does_not_abort_a_log_dir_without_runs(self):
        ctx = self.view()
        Path(ctx["log_dir"]).mkdir(parents=True, exist_ok=True)
        self.assertEqual(list(Path(ctx["log_dir"]).glob("debate-*")), [])
        bash_env = self.root / "bash-env-failglob"
        bash_env.write_text("shopt -s failglob\n")
        result = self.prune(FAKE_NOW=self.later(ctx["session"]), BASH_ENV=str(bash_env))
        self.assertEqual(self.rows(result),
                         {ctx["session"]: ("remove", "idle for over 60 min, no client, no debate lock")})

    def test_debate_writer_lock_keeps_the_view(self):
        ctx = self.view()
        run = Path(ctx["log_dir"]) / "debate-20261121-000000"
        run.mkdir(parents=True)
        (run / ".lock").symlink_to("host=x pid=1 started=x run=1")
        self.assertEqual(self.kept(ctx["session"]),
                         "a debate holds or left a writer lock: %s" % (run / ".lock"))
        with self.subTest("noglob inherited through SHELLOPTS"):
            self.assertEqual(self.kept(ctx["session"], SHELLOPTS="noglob"),
                             "a debate holds or left a writer lock: %s" % (run / ".lock"))
        bash_env = self.root / "bash-env"
        bash_env.write_text("GLOBIGNORE='*debate-*'\n")
        with self.subTest("GLOBIGNORE set by a BASH_ENV file"):
            self.assertEqual(self.kept(ctx["session"], BASH_ENV=str(bash_env)),
                             "a debate holds or left a writer lock: %s" % (run / ".lock"))
        (run / ".lock").unlink()
        odd = Path(ctx["log_dir"]) / "debate-a\tb"
        odd.mkdir()
        (odd / ".lock").symlink_to("held")
        with self.subTest("control character in the lock path stays in one field"):
            self.assertEqual(self.kept(ctx["session"]),
                             "a debate holds or left a writer lock: %s/debate-a?b/.lock" % ctx["log_dir"])

    def test_jq_failing_after_output_keeps_the_view(self):
        session = self.view()["session"]
        real_jq = shutil.which("jq")
        self.tool("jq", 'case "$*" in "-r .type") %s "$@"; exit 1 ;; esac\nexec %s "$@"\n'
                  % (shlex.quote(real_jq), shlex.quote(real_jq)))
        self.assertEqual(self.kept(session),
                         "incomplete or modified: its view record is missing or not a detached view")

    @unittest.skipIf(os.geteuid() == 0, "root bypasses directory permissions")
    def test_uninspectable_log_tree_keeps_the_view(self):
        ctx = self.view()
        log_dir = Path(ctx["log_dir"])
        run = log_dir / "debate-20261121-000000"
        run.mkdir(parents=True)
        (run / ".lock").symlink_to("held")
        reason = "cannot inspect its log directory for a debate lock: %s" % log_dir
        # Search-only (0300) hides names from a glob but still answers a probe of
        # a known name; both are refused, as the plan requires read and search.
        for path, mode in ((run, 0o000), (run, 0o300), (log_dir, 0o300)):
            with self.subTest(path=path.name, mode=oct(mode)):
                path.chmod(mode)
                try:
                    self.assertEqual(self.kept(ctx["session"]), reason)
                finally:
                    path.chmod(0o700)
        (run / ".lock").unlink()
        hidden = self.root / "hidden"
        (hidden / "run").mkdir(parents=True)
        (log_dir / "debate-link").symlink_to(hidden / "run")
        hidden.chmod(0o000)
        try:
            with self.subTest("entry that does not resolve"):
                self.assertEqual(self.kept(ctx["session"]), reason)
        finally:
            hidden.chmod(0o700)

    def test_foreign_and_modified_views_are_kept(self):
        session = self.view()["session"]   # also creates the private socket directory
        self.assertEqual(self.tmux("new-session", "-d", "-s", "debate-view-foreign", "exec /bin/sleep 600").returncode, 0)
        self.assertEqual(self.tmux("new-session", "-d", "-s", "debate-view-with space", "exec /bin/sleep 600").returncode, 0)
        foreign = self.tmux("display-message", "-p", "-t", "=debate-view-foreign:", "#{session_id}").stdout.strip()
        result = self.prune()
        rows = self.rows(result)
        activity = [l.split("\t")[2] for l in result.stdout.splitlines() if l.startswith("keep\tdebate-view-foreign\t")]
        self.assertEqual(len(activity), 1)
        self.assertNotEqual(activity[0], "-")   # shown even for a session kept by an early check
        self.assertEqual(rows["debate-view-foreign"], ("keep", "foreign or untagged session"))
        self.assertEqual(rows["debate-view-with space"], ("keep", "foreign or untagged session"))
        self.assertIn("list-panes -s -t '%s'" % foreign, result.stdout)
        self.tmux("split-window", "-d", "-t", "=" + session + ":", "exec /bin/sleep 600")
        self.assertEqual(self.kept(session), "modified: its panes are not the recorded viewers")

    def test_renamed_view_is_kept(self):
        session = self.view()["session"]
        self.tmux("rename-session", "-t", "=" + session, "debate-view-renamed")
        later = self.later("debate-view-renamed")
        self.assertEqual(self.rows(self.prune(FAKE_NOW=later))["debate-view-renamed"],
                         ("keep", "modified: its name does not match its record"))

    def test_replaced_viewer_panes_are_kept(self):
        ctx = self.view()
        session = ctx["session"]
        record = json.loads(self.tmux("show-options", "-wqv", "-t", "=" + session + ":", "@debate-view").stdout)
        gen = record["gen"]
        replacements = {
            "live other command": "exec /bin/sleep 600",
            "live command carrying the nonce": "exec env DEBATE_VIEW_NONCE=%s /bin/sleep 600 gen" % shlex.quote(record["nonce"]),
            "short-lived command, pane kept dead": "exit 0",
        }
        start = self.tmux("display-message", "-p", "-t", gen, "#{pane_start_command}").stdout.strip()
        original = start[1:-1].replace('\\\\', '\\').replace('\\$', '$').replace('\\"', '"')
        team = "AGENT_TEAM='prune-test'"
        self.assertIn(team, original)
        # Shown by tmux as prune-\test: decoding every escape would read it as prune-test.
        replacements["team with a tab where the record has a t"] = original.replace(team, "AGENT_TEAM='prune-\test'")
        quote = lambda text: "'" + text.replace("'", "'\\''") + "'"
        tail = quote(str(self.plugin / "lib" / ".." / "bin" / "tail-role.sh"))
        self.assertIn(tail, original)
        # Preparation always writes an absolute viewer path; a relative one is not its own.
        replacements["relative viewer path"] = original.replace(tail, "'rel/bin/tail-role.sh'")
        for label, command in replacements.items():
            with self.subTest(label):
                self.assertEqual(self.tmux("respawn-pane", "-k", "-t", gen, command).returncode, 0)
                if command == "exit 0":
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and self.tmux(
                            "display-message", "-p", "-t", gen, "#{pane_dead}").stdout.strip() != "1":
                        time.sleep(0.1)
                    self.assertEqual(self.tmux("display-message", "-p", "-t", gen, "#{pane_dead}").stdout.strip(), "1")
                self.assertEqual(self.kept(session), "modified: pane %s does not run this view's gen viewer" % gen)
        bash_env = self.root / "bash-env-nocasematch"
        bash_env.write_text("shopt -s nocasematch\n")
        upper = original.replace(tail, "'/tmp/other/bin/TAIL-ROLE.SH'")
        with self.subTest("uppercase viewer path under a nocasematch from BASH_ENV"):
            self.assertEqual(self.tmux("respawn-pane", "-k", "-t", gen, upper).returncode, 0)
            self.assertEqual(self.kept(session, BASH_ENV=str(bash_env)),
                             "modified: pane %s does not run this view's gen viewer" % gen)

    def test_record_naming_another_log_dir_under_the_same_base_is_kept(self):
        ctx = self.view()
        session = ctx["session"]
        log_dir = Path(ctx["log_dir"])
        run = log_dir / "debate-20261130-000000"
        run.mkdir(parents=True)
        (run / ".lock").symlink_to("host=x pid=1 started=x run=1")
        record = json.loads(self.tmux("show-options", "-wqv", "-t", "=" + session + ":", "@debate-view").stdout)
        moved = str(log_dir.parent / "elsewhere")
        record["log_dir"] = moved
        self.assertEqual(self.tmux("set-option", "-w", "-t", "=" + session + ":", "@debate-view",
                                   json.dumps(record)).returncode, 0)
        digest = subprocess.run(["cksum"], input=moved, capture_output=True, text=True).stdout.split()[0]
        renamed = "debate-view-%s-%s" % (record["team"], digest)
        self.assertEqual(self.tmux("rename-session", "-t", "=" + session, renamed).returncode, 0)
        self.assertEqual(self.rows(self.prune(FAKE_NOW=self.later(renamed)))[renamed],
                         ("keep", "modified: its record names a log directory that is not <log base>/<team>"))

    def test_window_linked_elsewhere_keeps_the_view(self):
        session = self.view()["session"]
        self.tmux("new-session", "-d", "-s", "mine", "exec /bin/sleep 600")
        self.assertEqual(self.tmux("link-window", "-s", "=" + session + ":", "-t", "=mine:5").returncode, 0)
        self.assertEqual(self.kept(session), "its window is linked into another session")

    def test_invoking_session_is_kept(self):
        ctx = self.view()
        session = ctx["session"]
        record = json.loads(self.tmux("show-options", "-wqv", "-t", "=" + session + ":", "@debate-view").stdout)
        sid = self.tmux("display-message", "-p", "-t", "=" + session + ":", "#{session_id}").stdout.strip()
        # A newer session, so tmux's own default choice would not be the view.
        self.tmux("new-session", "-d", "-s", "mine", "exec /bin/sleep 600")
        tmux_env = "%s,%d,%s" % (self.socket, os.getpid(), sid.lstrip("$"))
        self.assertEqual(self.kept(session, TMUX=tmux_env, TMUX_PANE=record["gen"]),
                         "this is the session running --prune")
        for pane in ("%999", ""):
            with self.subTest(TMUX_PANE=pane):
                result = self.prune(rc=1, TMUX=tmux_env, TMUX_PANE=pane)
                self.assertIn("cannot identify the tmux session running --prune", result.stderr)
                self.assertNotIn("kill-session", result.stdout)

    def test_no_server_is_nothing_and_unknown_states_are_errors(self):
        uid = str(os.getuid())
        fresh = self.root / "fresh"
        result = self.prune(TMUX_TMPDIR=str(fresh))
        self.assertFalse(fresh.exists())
        self.assertEqual(result.stdout, "no tmux server at %s/tmux-%s/default; nothing to prune\n" % (fresh, uid))
        stale = self.root / "stale" / ("tmux-" + uid)
        stale.mkdir(parents=True, mode=0o700)
        import socket as socket_module
        sock = socket_module.socket(socket_module.AF_UNIX)
        sock.bind(str(stale / "default"))
        sock.close()
        result = self.prune(TMUX_TMPDIR=str(self.root / "stale"))
        self.assertEqual(result.stdout, "no tmux server at %s/default; nothing to prune\n" % stale)
        for label, make in (("regular file", lambda p: p.write_text("")),
                            ("dangling link", lambda p: p.symlink_to(p.parent / "nowhere"))):
            with self.subTest(label):
                base = self.root / label.replace(" ", "-")
                parent = base / ("tmux-" + uid)
                parent.mkdir(parents=True, mode=0o700)
                make(parent / "default")
                result = self.prune(TMUX_TMPDIR=str(base), rc=1)
                self.assertIn("cannot list the sessions on", result.stderr)
        for args in (("--prune=apply",), ("--prune", "--view=tmux"), ("-n", "x", "--prune")):
            with self.subTest(args=args):
                self.assertIn("usage: team-3pane.sh --prune", self.prune(*args, rc=2).stderr)


if __name__ == "__main__":
    unittest.main()
