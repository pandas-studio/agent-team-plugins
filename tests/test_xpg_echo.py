"""Text the trio scripts did not write is printed as it is, not as echo reads it (#435, #498).

With xpg_echo on, echo rewrites a backslash escape and `\\c` ends the output. A
caller turns it on with a BASH_ENV file, or an exported BASHOPTS on bash 4.1 and
later. The scripts turn it off for themselves. The functions of lib/common.sh that
return a task, a fix plan excerpt or a path use printf, so they hold for any caller
that sources them; echo would also print an excerpt or a workspace that is only an
option, such as `-n`, as nothing, in every bash.
"""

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
import test_ifs_reset

ROOT = Path(__file__).resolve().parents[1]
IFS_RESET = "IFS=$' \\t\\n'"
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false")


def shells():
    found = ("/bin/bash", shutil.which("bash"))
    return tuple(dict.fromkeys(s for s in found if s and os.path.exists(s)))


def scripts():
    """The tracked bash files under both plugins' bin/, and the two dev-trio wrappers."""
    return ["dev-trio/bin/ask-reviewer.sh", "dev-trio/bin/ask-researcher.sh"] + [
        path for path in test_ifs_reset.bin_scripts() if path.startswith(("ralph-trio/", "spec-trio/"))]


class XpgEchoTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="xpg-echo-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.on = self.root / "xpg-on.sh"
        self.on.write_text("shopt -s xpg_echo\n")
        # An allowlist: SHELLOPTS, an exported function or a GIT_* date of the host's
        # could change what a script does or what the fixture commits.
        self.env = {k: os.environ[k] for k in ("PATH", "LANG", "USER", "LOGNAME") if k in os.environ}
        self.env.update(git_isolation.ENV, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"),
                        TMPDIR=str(self.root), TMUX="")

    def run_in(self, argv, cwd=None, **env):
        return process_group.run([str(a) for a in argv], cwd=cwd or self.root, env=self.env | env,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)

    def repo(self, name="repo"):
        repo = self.root / name
        repo.mkdir()
        for args in (("init", "-q"), ("config", "user.name", "t"), ("config", "user.email", "t@example.invalid"),
                     ("commit", "-q", "--allow-empty", "-m", r"ralph: fix C:\cache path")):
            r = self.run_in([*GIT, *args], cwd=repo)
            self.assertEqual(r.returncode, 0, r.stderr)
        (repo / "BACKLOG.md").write_text("- [ ] task\n")
        (repo / "PROMPT.md").write_text("prompt\n")
        (repo / "spec.md").write_text("# spec\n")
        return repo

    def test_the_fixture_turns_xpg_echo_on(self):
        for shell in shells():
            r = self.run_in([shell, "-c", r"echo 'a\cb'"], BASH_ENV=str(self.on))
            self.assertEqual(r.stdout, "a", shell)

    def test_every_script_turns_it_off_right_after_the_ifs_reset(self):
        self.assertGreaterEqual(len(scripts()), 12)
        for path in scripts():
            with self.subTest(path=path):
                code = [line for line in (ROOT / path).read_text().splitlines()
                        if line.strip() and not line.lstrip().startswith("#")]
                self.assertEqual(code[code.index(IFS_RESET) + 1], "shopt -u xpg_echo")

    def test_pop_top_task_returns_the_whole_task(self):
        script = '. "$PLUGIN_ROOT/lib/common.sh"; set +e; pop_top_task "$1"; printf "rc=%s\\n" "$?"'
        backlog = self.root / "BACKLOG.md"
        for plugin in ("ralph-trio", "spec-trio"):
            for task in (r"fix C:\cache path", r"\cache fix", r"a\tb\nc\\d", "-n"):
                for shell in shells():
                    for option in ("+O", "-O"):
                        with self.subTest(plugin=plugin, task=task, shell=shell, option=option):
                            backlog.write_text(f"- [ ] {task}\n- [ ] next\n")
                            r = self.run_in([shell, option, "xpg_echo", "-c", script, "_", backlog],
                                            PLUGIN_ROOT=str(ROOT / plugin))
                            self.assertEqual(r.stdout, f"{task}\nrc=0\n", r.stderr)
                            self.assertEqual(backlog.read_text(), f"- [x] {task}\n- [ ] next\n")

    def test_the_fix_plan_excerpt_is_whole(self):
        script = '. "$PLUGIN_ROOT/lib/common.sh"; build_fix_plan_excerpt "$1"'
        plan = self.root / "fix_plan.md"
        for plugin in ("ralph-trio", "spec-trio"):
            for body in ("see C:\\cache\nlast\\tline", "-n", "-e"):
                for shell in shells():
                    for option in ("+O", "-O"):
                        with self.subTest(plugin=plugin, body=body, shell=shell, option=option):
                            plan.write_text(body + "\n")
                            r = self.run_in([shell, option, "xpg_echo", "-c", script, "_", plan],
                                            PLUGIN_ROOT=str(ROOT / plugin))
                            self.assertEqual((r.returncode, r.stdout), (0, body + "\n"), r.stderr)

    def test_a_workspace_path_is_returned_whole(self):
        script = '. "$PLUGIN_ROOT/lib/common.sh"; "$1"'
        for plugin, function, name in (("ralph-trio", "ralph_workspace_root", "RALPH_TRIO_WORKSPACE"),
                                       ("spec-trio", "ralph_workspace_root", "RALPH_TRIO_WORKSPACE"),
                                       ("spec-trio", "spec_workspace_root", "SPEC_TRIO_WORKSPACE")):
            for path in (r"w\cs", "-n"):
                for shell in shells():
                    with self.subTest(plugin=plugin, function=function, path=path, shell=shell):
                        r = self.run_in([shell, "-O", "xpg_echo", "-c", script, "_", function],
                                        PLUGIN_ROOT=str(ROOT / plugin), **{name: path})
                        self.assertEqual((r.returncode, r.stdout), (0, path + "\n"), r.stderr)
        for plugin, functions in (("ralph-trio", ("init_log_dir", "ralph_state_dir")),
                                  ("spec-trio", ("init_log_dir", "ralph_state_dir", "spec_init_log_dir"))):
            for function in functions:
                with self.subTest(plugin=plugin, function=function):
                    work = str(self.root / r"d\ce")
                    r = self.run_in(["/bin/bash", "-O", "xpg_echo", "-c", script, "_", function], TEAM="x",
                                    PLUGIN_ROOT=str(ROOT / plugin), RALPH_TRIO_WORKSPACE=work, SPEC_TRIO_WORKSPACE=work)
                    kind = "state" if function == "ralph_state_dir" else "log"
                    self.assertEqual(r.stdout, f"{work}/{kind}/x\n", r.stderr)

    def test_a_driver_names_its_summary_log_whole(self):
        repo = self.repo()
        for script, args in (
                ("ralph-trio/bin/ralph-solo.sh", ("--prompt", "PROMPT.md")),
                ("ralph-trio/bin/ralph-trio.sh", ("--backlog", "BACKLOG.md")),
                ("ralph-trio/bin/ralph-debate.sh", ("--backlog", "BACKLOG.md"))):
            with self.subTest(script=script):
                work = tempfile.mkdtemp(prefix=r"a\tb\cd", dir=self.root)
                r = self.run_in([ROOT / script, *args, "--max-iter", "1", "--dry-run"], cwd=repo, AGENT_TEAM="x",
                                BASH_ENV=str(self.on), RALPH_TRIO_WORKSPACE=work, SPEC_TRIO_WORKSPACE=work)
                self.assertEqual(r.returncode, 0, r.stderr)
                named = [line[len("summary: "):] for line in r.stderr.splitlines() if line.startswith("summary: ")]
                self.assertEqual(len(named), 1, r.stderr)
                self.assertTrue(named[0].startswith(work + "/"), named)
                self.assertTrue(Path(named[0]).is_file(), named)

    def test_the_audit_brief_is_whole(self):
        repo = self.repo()
        stubs = self.root / "bin"
        stubs.mkdir()
        (stubs / "ask-reviewer.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
        (stubs / "ask-reviewer.sh").chmod(0o755)
        (self.root / "lib").mkdir()
        (self.root / "lib/review-result.sh").write_text((ROOT / "dev-trio/lib/review-result.sh").read_text())
        work = self.root / r"w\cs"
        r = self.run_in([ROOT / "ralph-trio/bin/ralph-meta.sh", "--since", "1 hour ago", "--variant", r"v\cw"],
                        cwd=repo, AGENT_TEAM="x", BASH_ENV=str(self.on), DEV_TRIO_BIN=str(stubs),
                        RALPH_TRIO_WORKSPACE=str(work))
        logs = list(work.glob("log/x/ralph-meta-*[0-9].log"))
        self.assertEqual(len(logs), 1, r.stderr)
        brief = logs[0].read_text().splitlines()
        self.assertIn(r"Variant filter: v\cw", brief)
        commit = brief[brief.index("## Ralph commits in this window") + 1]
        self.assertRegex(commit, r"^- [0-9a-f]+ ralph: fix C:\\cache path$")
        self.assertIn(f"(no ralph logs found in {work}/log/x since 1 hour ago)", brief)
        self.assertIn(f"summary:  {logs[0]}", r.stderr.splitlines())

    def test_spec_trio_names_a_missing_backlog_whole(self):
        # Not a run with such a workspace: spec-trio stops there without a message, because
        # sha256sum and shasum put a backslash before the digest of a file so named.
        r = self.run_in([ROOT / "spec-trio/bin/spec-trio.sh", "--spec", "spec.md", "--backlog", r"no\csuch.md",
                         "--max-iter", "1", "--dry-run"], cwd=self.repo(), AGENT_TEAM="x", BASH_ENV=str(self.on))
        self.assertEqual((r.returncode, r.stderr), (2, "BACKLOG not found: no\\csuch.md\n"))

    def test_spec_coverage_names_a_missing_spec_whole(self):
        r = self.run_in([ROOT / "spec-trio/bin/spec-coverage.sh", "--spec", r"no\csuch.md"], BASH_ENV=str(self.on))
        self.assertEqual((r.returncode, r.stderr), (2, "spec not found: no\\csuch.md\n"))


if __name__ == "__main__":
    unittest.main()
