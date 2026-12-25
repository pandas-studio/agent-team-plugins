"""A folder that a ralph-trio or spec-trio run creates for its records stays out of Git.

What counts is what `git add -A` takes in a repository without any ignore rule for it.
A folder that was there before gets no rule: `*` would hide the user's own files.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group

ROOT = Path(__file__).resolve().parents[1]
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false")
# plugin, function, the folder under the workspace
FUNCTIONS = (("ralph-trio", "init_log_dir", "log"), ("ralph-trio", "ralph_state_dir", "state"),
             ("spec-trio", "init_log_dir", "log"), ("spec-trio", "ralph_state_dir", "state"),
             ("spec-trio", "spec_init_log_dir", "log"))
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))


class RunDirGitignoreTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="run-dir-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: os.environ[k] for k in ("PATH", "LANG", "USER", "LOGNAME") if k in os.environ}
        self.env.update(git_isolation.ENV, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"),
                        TMPDIR=str(self.root), TMUX="", AGENT_TEAM="x", TEAM="x")

    def run_in(self, argv, cwd, stdin="", **env):
        return process_group.run([str(a) for a in argv], cwd=cwd, env=self.env | env, input=stdin,
                                 capture_output=True, text=True, timeout=120)

    def repo(self, name):
        repo = self.root / name
        repo.mkdir()
        for file, text in (("BACKLOG.md", "- [ ] (§1) task\n"), ("PROMPT.md", "prompt\n"), ("fix_plan.md", ""),
                           ("spec.md", "# Spec\n## §1 Goals\nstub\n")):
            (repo / file).write_text(text)
        for args in (("init", "-q"), ("config", "user.name", "t"), ("config", "user.email", "t@example.invalid"),
                     ("add", "-A"), ("commit", "-qm", "seed")):
            result = self.run_in([*GIT, *args], repo)
            self.assertEqual(result.returncode, 0, result.stderr)
        return repo

    def added(self, repo):
        """The files that `git add -A` takes besides those of the seed commit."""
        self.assertEqual(self.run_in([*GIT, "add", "-A"], repo).returncode, 0)
        listed = self.run_in([*GIT, "diff", "--cached", "--name-only", "--diff-filter=A"], repo)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        return listed.stdout.splitlines()

    def call(self, shell, plugin, function, workspace, before=""):
        script = f'. "$PLUGIN_ROOT/lib/common.sh"; {before}\n"$1"'
        return self.run_in([shell, "-c", script, "caller.sh", function], self.root, PLUGIN_ROOT=str(ROOT / plugin),
                           RALPH_TRIO_WORKSPACE=str(workspace), SPEC_TRIO_WORKSPACE=str(workspace))

    def test_a_run_leaves_nothing_for_git_to_add(self):
        drivers = (("ralph-trio", "ralph-solo.sh", ("--prompt", "PROMPT.md")),
                   ("ralph-trio", "ralph-trio.sh", ("--backlog", "BACKLOG.md")),
                   ("ralph-trio", "ralph-debate.sh", ("--backlog", "BACKLOG.md")),
                   ("spec-trio", "spec-trio.sh", ("--backlog", "BACKLOG.md", "--spec", "spec.md",
                                                  "--test-cmd", "true")))
        for plugin, script, args in drivers:
            with self.subTest(script=script):
                repo = self.repo(script)
                result = self.run_in([ROOT / plugin / "bin" / script, *args, "--max-iter", "1", "--dry-run"], repo)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(list((repo / f".{plugin}/log/x").glob("*.log")), result.stderr)
                self.assertEqual(self.added(repo), [])

    def test_the_stop_hook_leaves_nothing_for_git_to_add(self):
        repo = self.repo("hook")
        result = self.run_in([ROOT / "ralph-trio/bin/stop-hook.sh"], repo,
                             stdin=json.dumps({"hook_event_name": "Stop", "stop_hook_active": False}),
                             RALPH_PROMPT=str(repo / "PROMPT.md"), RALPH_FIX_PLAN=str(repo / "fix_plan.md"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((repo / ".ralph-trio/state/x/iter").is_file(), result.stderr)
        self.assertEqual(self.added(repo), [])

    def test_a_new_folder_gets_the_file_and_an_old_one_does_not(self):
        for shell in SHELLS:
            for plugin, function, kind in FUNCTIONS:
                with self.subTest(shell=shell, plugin=plugin, function=function):
                    workspace = Path(tempfile.mkdtemp(prefix="my work ", dir=self.root))
                    folder = workspace / kind / "x"
                    for _ in range(2):  # the second call finds the folder there
                        result = self.call(shell, plugin, function, workspace)
                        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, f"{folder}\n", ""))
                        self.assertEqual((folder / ".gitignore").read_bytes(), b"*\n")
                    self.assertEqual((folder / ".gitignore").stat().st_mode & 0o777, 0o600)
                    self.assertEqual([p.name for p in workspace.iterdir()], [kind])
                    (folder / ".gitignore").unlink()
                    result = self.call(shell, plugin, function, workspace)
                    self.assertEqual((result.returncode, result.stderr, list(folder.iterdir())), (0, "", []))

    def test_a_linked_folder_is_left_alone(self):
        for plugin, function, kind in FUNCTIONS:
            with self.subTest(plugin=plugin, function=function):
                workspace = Path(tempfile.mkdtemp(dir=self.root))
                source = Path(tempfile.mkdtemp(dir=self.root))
                (workspace / kind).mkdir()
                (workspace / kind / "x").symlink_to(source)
                self.assertEqual(self.call("/bin/bash", plugin, function, workspace).returncode, 0)
                self.assertEqual(list(source.iterdir()), [])

    def test_a_folder_with_files_is_never_taken_for_a_new_one(self):
        for plugin, function, kind in FUNCTIONS:
            for workspace, before in (("missing/..", ""), (".", "readonly existed=0"), (".", "")):
                with self.subTest(plugin=plugin, function=function, workspace=workspace, before=before):
                    cwd = Path(tempfile.mkdtemp(dir=self.root))
                    folder = cwd / kind / "x"
                    folder.mkdir(parents=True)
                    (folder / "mine").write_text("x")
                    script = f'{before}\n. "$PLUGIN_ROOT/lib/common.sh"; "$1"'
                    result = self.run_in(["/bin/bash", "-c", script, "_", function], cwd, PLUGIN_ROOT=str(ROOT / plugin),
                                         RALPH_TRIO_WORKSPACE=workspace, SPEC_TRIO_WORKSPACE=workspace)
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                    self.assertEqual([p.name for p in folder.iterdir()], ["mine"])

    def test_runs_that_start_together_write_one_file(self):
        script = '. "$PLUGIN_ROOT/lib/common.sh"; for i in 1 2 3 4 5 6 7 8; do init_log_dir & done; wait'
        for _ in range(10):
            workspace = Path(tempfile.mkdtemp(dir=self.root))
            result = self.run_in(["/bin/bash", "-c", script], self.root, PLUGIN_ROOT=str(ROOT / "ralph-trio"),
                                 RALPH_TRIO_WORKSPACE=str(workspace))
            self.assertEqual((result.stdout, result.stderr), (f"{workspace}/log/x\n" * 8, ""))
            self.assertEqual((workspace / "log/x/.gitignore").read_bytes(), b"*\n")

    def test_a_merge_does_not_replace_an_ignored_transcript(self):
        for plugin in ("ralph-trio", "spec-trio"):
            with self.subTest(plugin=plugin):
                repo = self.repo(f"merge-{plugin}")

                def call(*args):
                    return self.run_in(["/bin/bash", "-c", '. "$PLUGIN_ROOT/lib/common.sh"; "$@"', "_", *args], repo,
                                       PLUGIN_ROOT=str(ROOT / plugin), LC_ALL="C")

                made = call("with_worktree", "1", "HEAD")
                self.assertEqual(made.returncode, 0, made.stderr)
                tree = Path(made.stdout.strip())
                self.addCleanup(shutil.rmtree, tree, ignore_errors=True)
                for root, text in ((repo, "original"), (tree, "other")):
                    (root / "logs").mkdir()
                    (root / "logs/run.log").write_text(text)
                (repo / "logs/.gitignore").write_text("*\n")
                for args in (("add", "-A"), ("commit", "-qm", "logs")):
                    self.assertEqual(self.run_in([*GIT, *args], tree).returncode, 0)
                merged = call("merge_or_discard_worktree", tree, "1", "1", repo)
                self.assertEqual(merged.returncode, 1, merged.stderr)
                self.assertIn("would be overwritten", merged.stderr)
                self.assertEqual((repo / "logs/run.log").read_text(), "original")
                self.assertTrue(tree.is_dir())

    def test_a_file_that_cannot_be_written_is_a_warning(self):
        # printf fails only where it writes the rule, as on a full disk.
        full = 'printf() { if [ "$1" = "*\\\\n" ]; then return 1; fi; builtin printf "$@"; }'
        for shell in SHELLS:
            for plugin, function, kind in FUNCTIONS:
                with self.subTest(shell=shell, plugin=plugin, function=function):
                    workspace = Path(tempfile.mkdtemp(dir=self.root))
                    result = self.call(shell, plugin, function, workspace, full)
                    self.assertEqual((result.returncode, result.stdout), (0, f"{workspace / kind / 'x'}\n"))
                    self.assertRegex(result.stderr, r"\Acaller\.sh: could not write .*/x/\.gitignore; "
                                                    r"Git may list the files of this run\n\Z")

    def test_the_documented_launchd_folder_is_kept_out_of_git(self):
        readme = (ROOT / "ralph-trio/README.md").read_text(encoding="utf-8")
        lines = [line for line in readme.splitlines() if line.startswith(("LOGS=", '[ -d "$LOGS" ]'))]
        self.assertEqual(len(lines), 2)
        for name in ("bash", "zsh"):
            if not shutil.which(name):
                continue
            with self.subTest(shell=name):
                repo = self.repo(f"launchd-{name}")
                for _ in range(2):  # the second time the folder is there
                    result = self.run_in([shutil.which(name), "-c", "\n".join(['REPO="$PWD"', *lines])], repo)
                    self.assertEqual((result.returncode, result.stderr), (0, ""))
                logs = repo / ".ralph-trio/log/overnight"
                (logs / "launchd.stdout.log").write_text("x")
                self.assertEqual(self.added(repo), [])
                self.assertEqual(logs.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
