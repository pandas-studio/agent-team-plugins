"""The checks before a worktree merge see the whole change, and never log a secret (#486).

`pre_merge_validate` runs here on real repositories: one commit on the iteration branch,
compared with the commit the branch started from. RunnerTests drive the four loops.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group
from utf8_locale import utf8_locale

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ("ralph-trio", "spec-trio")
VALUE = b"abcdefghijklmnopqrstuvwx"
SECRET = b"api_key = " + VALUE + b"\n"
SCAN, SPACE = "suspected secret added", "git diff --check"
DROPPED = ("AGENT_TEAM", "AGY_", "BASHOPTS", "BASH_ENV", "CLAUDE_", "CODER_", "CODEX_", "DEBATE_", "DEV_TRIO_",
           "GIT_", "LANG", "LC_", "MANIFEST_", "PLANNER_", "RALPH_", "REGISTRY_", "RESEARCHER_", "REVIEWER_",
           "SPEC_TRIO_", "TMUX", "WORKER_")


class RepoCase(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="pre-merge-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED)}
        self.env.update(git_isolation.ENV, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"),
                        LC_ALL="C", TMUX="")

    def git(self, repo, *args):
        r = process_group.run(["git", "-C", repo, *args], env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.decode().strip()

    def write(self, repo, files):
        for name, data in files.items():
            path = os.path.join(os.fsencode(repo), os.fsencode(name))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)

    def commit(self, repo, files, message="change"):
        self.write(repo, files)
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-q", "--allow-empty", "-m", message)

    def repo(self, base=None):
        repo = Path(tempfile.mkdtemp(dir=self.root))
        self.git(repo, "init", "-q", "-b", "main")
        for key, value in {"user.name": "Fixture", "user.email": "fixture@example.com", "commit.gpgSign": "false",
                           "core.hooksPath": "/dev/null", "core.excludesFile": "/dev/null",
                           "maintenance.auto": "false"}.items():
            self.git(repo, "config", key, value)
        self.commit(repo, base or {"base.txt": b"base\n"}, "base")
        return repo

    def shim(self, name, text):
        path = Path(tempfile.mkdtemp(dir=self.root)) / name
        path.write_text(text)
        path.chmod(0o755)
        return path.parent


class ValidateTests(RepoCase):
    def validate(self, plugin, repo, base, cap=10000, **env):
        script = '. "$PLUGIN_ROOT/lib/common.sh"; set -uo pipefail; pre_merge_validate "$@"'
        return process_group.run(["bash", "-c", script, "test", repo, base, "it", str(cap)],
                                 cwd=self.root, env=self.env | {"PLUGIN_ROOT": str(ROOT / plugin)} | env,
                                 stdin=subprocess.DEVNULL, capture_output=True, timeout=60)

    def check(self, files, reasons, *, base=None, config=(), change=None, shown=(), cap=10000, locales=None, **env):
        """The change is refused for exactly REASONS (none: allowed), the output holds every
        text in SHOWN, and the secret value is never in it."""
        repo = self.repo(base)
        start = self.git(repo, "rev-parse", "HEAD")
        self.git(repo, "checkout", "-q", "-b", "it")
        for key, value in config:
            self.git(repo, "config", key, value)
        if change:
            change(repo)
        self.commit(repo, files)
        for plugin in PLUGINS:
            for locale in locales or (utf8_locale(), "C"):
                with self.subTest(plugin=plugin, locale=locale):
                    r = self.validate(plugin, repo, start, cap, **{"LC_ALL": locale} | env)
                    self.assertEqual(r.returncode, 1 if reasons else 0, r.stderr)
                    failures = re.findall(rb"validate FAIL: (.*)", r.stderr)
                    self.assertEqual(len(failures), len(reasons), r.stderr)
                    for reason, failure in zip(reasons, failures):
                        self.assertIn(reason.encode(), failure)
                    for text in shown:
                        self.assertIn(text.encode(), r.stderr)
                    self.assertNotIn(VALUE.lower(), (r.stdout + r.stderr).lower())

    def test_a_secret_is_named_by_file_line_and_key(self):
        self.check({"a/b c.txt": b"ok\nok\nPASSWORD:" + VALUE.upper() + b"\n"}, [SCAN], shown=["    a/b c.txt:3: password\n"])
        self.check({"설정.txt": SECRET}, [SCAN], shown=["    설정.txt:1: api_key\n"])

    def test_bytes_on_the_line_do_not_hide_a_secret(self):
        for data in (b"x\xe9 " + SECRET, SECRET[:-1] + b" \xe9\n", b"caf\xe9\n" + SECRET, b"caf\xc3\xa9 " + SECRET,
                     b"x\r " + SECRET, SECRET[:-1], b"++ " + SECRET, b"> " + SECRET + b"+++ b/x\n@@ -1 +1 @@\n"):
            with self.subTest(data=data):
                self.check({"f": data}, [SCAN])

    def test_unicode_spaces_separate_in_every_locale(self):
        for space in "\u0085\u00a0\u1680\u2000\u2003\u2007\u200a\u2028\u2029\u202f\u205f\u3000":
            with self.subTest(space=hex(ord(space))):
                self.check({"f": f"x\ny{space}password{space}={space}".encode() + VALUE + b"\n"}, [SCAN], locales=["C"])
        self.check({"f": b"x\xe9 password\xe3\x80\x80=\xc2\xa0" + VALUE + b"\n"}, [SCAN])

    def test_what_is_not_a_secret_passes(self):
        for data in (b"ok\n", b"password=abcdefghijklmno\n", "password=한".encode() + VALUE + b"\n",
                     b"password\0=" + VALUE + b"\n"):
            with self.subTest(data=data):
                self.check({"f": data}, [])
        self.check({"password=" + VALUE.decode(): b"ok\n"}, [])   # a name, not an added line

    def test_only_added_lines_count(self):
        self.check({"f": b"ok\n"}, [], base={"f": SECRET})
        # Old whitespace errors and an old secret in a file that only moved.
        moved = {"f": b"x \ty \n" + SECRET}
        self.check({}, [], base=moved, change=lambda repo: self.git(repo, "mv", "f", "g"))

    def test_line_numbers_follow_the_hunk(self):
        old = [b"%d\n" % i for i in range(1, 41)]
        new = old[:4] + [b"new\n"] + old[5:29] + [b"safe\n", SECRET] + old[30:]
        for env in ({}, {"GIT_DIFF_OPTS": "--unified=1"}):
            with self.subTest(env=env):
                self.check({"f": b"".join(new)}, [SCAN], base={"f": b"".join(old)}, shown=["    f:31: api_key\n"], **env)

    def test_files_git_calls_binary_are_read(self):
        self.check({"f": SECRET + b"\0\n"}, [SCAN])
        self.check({".gitattributes": b"*.env -diff\n", "x.env": SECRET}, [SCAN], shown=["x.env:1: api_key"])

    def test_diff_settings_do_not_decide(self):
        for config in (("color.diff", "always"), ("diff.external", "true"), ("diff.noprefix", "true"),
                       ("diff.context", "9")):
            with self.subTest(config=config):
                self.check({"f": SECRET}, [SCAN], config=[config], shown=["    f:1: api_key\n"])
        for config in (("diff.x.textconv", "true"), ("diff.x.command", "true")):
            with self.subTest(config=config):
                self.check({".gitattributes": b"* diff=x\n", "f": SECRET}, [SCAN], config=[config])
        self.check({"f": SECRET}, [SCAN], GIT_EXTERNAL_DIFF="true")

    def test_the_value_stays_out_of_every_message(self):
        value = VALUE.decode()
        self.check({"f": SECRET[:-1] + b"   \n"}, [SPACE, SCAN], shown=["    f:1: trailing whitespace."])
        self.check({"f": SECRET[:-1] + b" \xe9 \n"}, [SPACE, SCAN], config=[("color.ui", "always")])
        # git quotes an invalid attribute name on stderr.
        self.check({".gitattributes": b"* password:" + VALUE + b"\n"}, [SCAN])
        for name in ("password=" + value, "password\t=" + value):
            with self.subTest(name=name):
                self.check({name: SECRET[:-1] + b" \n"}, [SPACE, SCAN],
                           shown=["    (line withheld)\n", "    (file name withheld):1: api_key\n"])

    def test_five_lines_are_shown(self):
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "it")
        self.commit(repo, {"f": b"\0\n" + SECRET * 50000})
        for plugin in PLUGINS:
            r = self.validate(plugin, repo, "main")
            self.assertEqual((r.returncode, r.stderr.count(b": api_key\n")), (1, 5), r.stderr[:500])

    def test_the_size_cap(self):
        lines = b"line\n" * 50
        self.check({"f": lines}, [], cap=100)
        self.check({"f": lines}, ["cap=20"], cap=20)
        self.check({"f": lines}, ["cap=20"], cap=20, config=[("diff.external", "true")])

    def test_a_file_named_head(self):
        self.check({"f": b"ok\n"}, [], base={"HEAD": b"x\n"})
        self.check({"f": SECRET}, [SCAN], base={"HEAD": b"x\n"})

    def test_a_check_that_cannot_run_refuses(self):
        real = shutil.which("git", path=self.env["PATH"])
        measure, scan = b"could not measure the diff", b"the secret scan could not run"
        broken = {tool: (self.shim(tool, "#!/bin/sh\ncat >/dev/null\nexit 1\n"), reasons)
                  for tool, reasons in {"awk": [scan], "tr": [measure, scan], "wc": [measure]}.items()}
        for name, found, reasons in (("branch", "symbolic-ref", [b"worktree is on"]),
                                     ("base", "merge-base", [b"no common commit"]),
                                     ("check", "--check", [SPACE.encode()]),
                                     ("diff", "diff", [SPACE.encode(), measure]),
                                     ("scan", "diff-tree", [scan])):
            # The right output and then a failure: only the status tells.
            broken[name] = (self.shim("git", f'#!/bin/sh\nfor a; do [ "$a" != {found} ] || {{ "{real}" "$@"; exit 1; }}; '
                                             f'done\nexec "{real}" "$@"\n'), reasons)
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "it")
        self.commit(repo, {"f": b"ok\n"})
        for plugin in PLUGINS:
            self.assertEqual(self.validate(plugin, repo, "main").returncode, 0)
            for base, cap, reason in (("no-such-base", 100, b"no common commit"), ("main", "x", b"cap=x"),
                                      ("main", "9" * 30, b"cap=999")):
                r = self.validate(plugin, repo, base, cap)
                self.assertEqual((r.returncode, r.stderr.count(b"validate FAIL")), (1, 1), r.stderr)
                self.assertIn(reason, r.stderr)
            for name, (directory, reasons) in broken.items():
                with self.subTest(plugin=plugin, broken=name):
                    r = self.validate(plugin, repo, "main", PATH=f"{directory}{os.pathsep}{self.env['PATH']}")
                    self.assertEqual(r.returncode, 1, r.stderr)
                    failures = re.findall(rb"validate FAIL: (.*)", r.stderr)
                    self.assertEqual(len(failures), len(reasons), r.stderr)
                    for reason, failure in zip(reasons, failures):
                        self.assertIn(reason, failure)


class RunnerTests(RepoCase):
    """From a detached HEAD the base used to be the name HEAD, which inside the worktree is
    its own tip: an empty diff, and every check passed."""

    CODER = """#!/usr/bin/env bash
prompt=$(cat)
case "$prompt" in '# Role: Ralph Planner'*|'# Role: Spec-driven Planner'*) echo '<allowed-paths>f</allowed-paths>'; exit 0 ;; esac
cp "$FIXTURE" f && git add f && git commit -qm coder
echo done
"""
    REVIEWER = """#!/usr/bin/env bash
cat >/dev/null
while [ $# -gt 0 ]; do [ "$1" != --output-last-message ] || printf '## Verdict\\nSHIP — ok\\n## What I checked\\n- f\\n' > "$2"; shift; done
echo done
"""
    DEBATE = """#!/usr/bin/env bash
. "$DEBATE_LIB/debate-result.sh"
cp "$FIXTURE" f && git add f && git commit -qm debate
dir="$DEBATE_LOG_DIR/$AGENT_TEAM/debate-486-$$"
mkdir -p "$dir"
printf '## Verdict\\nVerdict: STRENGTHEN\\n' > "$dir/round-2-crit.md"
debate_receipt_write "$DEBATE_RECEIPT" "$dir" 2 2 round-2-crit.md
"""

    def loop(self, driver, fixture, hook=None, args=()):
        repo = self.repo({"BACKLOG.md": b"- [ ] \xc2\xa75.1 task\n", "PROMPT.md": b"prompt\n",
                          "spec.md": "# Spec\n## §5 Test criteria\n### §5.1 task\n".encode()})
        if hook:
            hooks = self.shim("post-checkout", hook)
            self.git(repo, "config", "core.hooksPath", str(hooks))
        self.git(repo, "-c", "core.hooksPath=/dev/null", "checkout", "-q", "--detach")
        head = self.git(repo, "rev-parse", "HEAD")
        data = self.root / "fixture"
        data.write_bytes(fixture)
        coder = self.shim("coder", self.CODER) / "coder"
        # debate.sh is looked up with its library beside bin/.
        debate = Path(tempfile.mkdtemp(dir=self.root))
        (debate / "bin").mkdir()
        (debate / "lib").symlink_to(ROOT / "debate-conductor/lib")
        (debate / "bin/debate.sh").write_text(self.DEBATE)
        (debate / "bin/debate.sh").chmod(0o755)
        state = Path(tempfile.mkdtemp(dir=self.root))
        env = self.env | {
            "PATH": os.pathsep.join([str(debate / "bin"), str(ROOT / "dev-trio/bin"), self.env["PATH"]]),
            "AGENT_TEAM": f"pmv{os.getpid()}", "AGENT_TEAM_MODELS_CONFIG": str(self.root / "no-models.json"),
            "DEV_TRIO_AGY_HOME": str(self.root / "agy"), "DEV_TRIO_REVIEWER_MODEL": "codex",
            "WORKER_CLI": str(coder), "CLAUDE_CLI": str(coder), "CODEX_CLI": str(self.shim("codex", self.REVIEWER) / "codex"),
            "RALPH_TRIO_WORKSPACE": str(state), "SPEC_TRIO_WORKSPACE": str(state), "DEBATE_LOG_DIR": str(state / "debate"),
            "DEBATE_LIB": str(debate / "lib"), "FIXTURE": str(data)}
        backlog = ["--backlog", "BACKLOG.md"]
        needed = {"ralph-solo": ["--prompt", "PROMPT.md", "--test-cmd", "true"],
                "ralph-trio": [*backlog, "--no-research"], "ralph-debate": backlog,
                "spec-trio": [*backlog, "--spec", "spec.md", "--no-research", "--test-cmd", "true"]}[driver]
        plugin = "spec-trio" if driver == "spec-trio" else "ralph-trio"
        r = process_group.run([ROOT / plugin / "bin" / f"{driver}.sh", *needed, "--max-iter", "1", "--worktree", *args],
                              cwd=repo, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        logs = b"".join(p.read_bytes() for p in state.rglob("*.log") if p.is_file())
        return r, logs, self.git(repo, "rev-parse", "HEAD") != head

    def test_a_detached_head_is_checked(self):
        for driver in ("ralph-solo", "ralph-trio", "ralph-debate", "spec-trio"):
            with self.subTest(driver=driver):
                r, logs, merged = self.loop(driver, b"ok\n")
                self.assertTrue(merged, r.stderr[-2000:])
                self.assertIn(b"validate: ok", logs)
                r, logs, merged = self.loop(driver, SECRET)
                self.assertFalse(merged, r.stderr[-2000:])
                self.assertIn(b"validate: BLOCKED", logs)
                self.assertIn(b"    f:1: api_key\n", logs)
                self.assertNotIn(VALUE, logs)

    def test_a_commit_made_by_a_checkout_hook_is_checked(self):
        # Only the new worktree is on a branch; the checkout the loop started in is detached.
        hook = ('#!/bin/sh\ngit symbolic-ref -q HEAD >/dev/null || exit 0\n'
                f"printf '%s\\n' '{SECRET.decode().strip()}' > generated && git add generated && git commit -qm hook\n")
        r, logs, merged = self.loop("ralph-solo", b"ok\n", hook)
        self.assertFalse(merged, r.stderr[-2000:])
        self.assertIn(b"    generated:1: api_key\n", logs)

    def test_a_cap_that_is_no_number_stops_before_any_work(self):
        for driver in ("ralph-solo", "ralph-trio", "ralph-debate", "spec-trio"):
            for cap in ("x", "", "-1"):
                with self.subTest(driver=driver, cap=cap):
                    r, logs, merged = self.loop(driver, b"ok\n", args=["--max-diff-lines", cap])
                    self.assertEqual((r.returncode, merged, logs), (2, False, b""), r.stderr[-2000:])
                    self.assertIn(b"invalid --max-diff-lines", r.stderr)


if __name__ == "__main__":
    unittest.main()
