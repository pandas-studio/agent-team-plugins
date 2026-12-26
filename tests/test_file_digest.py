"""A file's digest does not depend on the file's name (#535).

GNU sha256sum and shasum print a backslash before the digest when the file name they
are given holds a backslash. The helpers read the file on stdin, so no name reaches the
tool. The macOS sha256sum does not do it, so each case runs with a PATH that holds one
digest tool, a stub that follows the GNU rule.
"""

import hashlib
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
DIGEST_TOOLS = ("sha256sum", "shasum")
HELPERS = [(plugin, "lib/manifest.sh", "_manifest_sha256") for plugin in ("dev-trio", "ralph-trio", "spec-trio")] + [
    (plugin, "lib/common.sh", "sha256_file") for plugin in ("ralph-trio", "spec-trio")]

# STUB_FAIL and STUB_ALTER name the call that fails without a message, or prints another digest.
STUB = r'''#!/usr/bin/env python3
import hashlib, os, sys
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.environ["STUB_LOG"], "a+") as log:
    log.write(name + " " + repr(args) + "\n")
    log.seek(0)
    call = str(len(log.readlines()))
if name == "shasum":
    if args[:2] != ["-a", "256"]:
        sys.exit("shasum: expected -a 256")
    args = args[2:]
if any(a.startswith("-") and a != "-" for a in args):
    sys.exit(name + ": unknown option")
if call == os.environ.get("STUB_FAIL"):
    sys.exit(1)
for a in args or ["-"]:
    data = sys.stdin.buffer.read() if a == "-" else open(a, "rb").read()
    if call == os.environ.get("STUB_ALTER"):
        data += b"altered"
    escaped = a.replace("\\", "\\\\")
    print(("\\" if escaped != a else "") + hashlib.sha256(data).hexdigest() + "  " + escaped)
'''


def shells():
    return tuple(dict.fromkeys(s for s in ("/bin/bash", os.path.abspath(shutil.which("bash"))) if os.path.exists(s)))


class FileDigestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="file-digest-bin-")
        cls.addClassCleanup(tmp.cleanup)
        # Everything the scripts can need, except a digest tool of the host's.
        cls.tools = Path(tmp.name).resolve() / "tools"
        cls.tools.mkdir()
        (cls.tools / "python3").symlink_to(sys.executable)
        for tool in ("bash", "git", "jq"):
            (cls.tools / tool).symlink_to(os.path.abspath(shutil.which(tool)))
        for folder in ("/usr/bin", "/bin"):
            for entry in os.scandir(folder):
                link = cls.tools / entry.name
                if entry.name not in DIGEST_TOOLS and not link.is_symlink():
                    link.symlink_to(entry.path)
        cls.path = {}
        for tool in DIGEST_TOOLS:
            folder = Path(tmp.name).resolve() / tool
            folder.mkdir()
            (folder / tool).write_text(STUB)
            (folder / tool).chmod(0o755)
            cls.path[tool] = f"{folder}:{cls.tools}"

    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="file-digest-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.log = self.root / "stub.log"
        # An allowlist, as in test_xpg_echo.py.
        self.env = {k: os.environ[k] for k in ("LANG", "USER", "LOGNAME") if k in os.environ}
        self.env.update(git_isolation.ENV, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"),
                        TMPDIR=str(self.root), TMUX="", STUB_LOG=str(self.log), AGENT_TEAM="x")

    def run_in(self, tool, argv, cwd=None, **env):
        self.log.unlink(missing_ok=True)
        return process_group.run([str(a) for a in argv], cwd=cwd or self.root, input="",
                                 env=self.env | {"PATH": self.path[tool]} | env,
                                 capture_output=True, text=True, timeout=120)

    def helper(self, tool, shell, plugin, lib, function, name, option="+o"):
        script = 'set +e; . "$PLUGIN_ROOT/$1"; set +e; set "$4" pipefail; "$2" "$3"'
        return self.run_in(tool, [shell, "-c", script, "_", lib, function, name, option],
                           PLUGIN_ROOT=str(ROOT / plugin))

    def test_a_digest_is_the_same_under_any_name(self):
        for name in ("plain", r"a\qb", "-n"):
            (self.root / name).write_text("text\n")
            for tool in DIGEST_TOOLS:
                for shell in shells():
                    for plugin, lib, function in HELPERS:
                        with self.subTest(name=name, tool=tool, shell=shell, plugin=plugin, function=function):
                            r = self.helper(tool, shell, plugin, lib, function, name)
                            self.assertEqual((r.returncode, r.stdout),
                                             (0, hashlib.sha256(b"text\n").hexdigest() + "\n"), r.stderr)
                            self.assertEqual([line.split()[0] for line in self.log.read_text().splitlines()], [tool])

    def test_a_missing_file_has_no_digest(self):
        for tool in DIGEST_TOOLS:
            for shell in shells():
                for plugin, lib, function in HELPERS:
                    for option, status in (("+o", 0), ("-o", 1)):
                        with self.subTest(tool=tool, shell=shell, plugin=plugin, function=function, option=option):
                            r = self.helper(tool, shell, plugin, lib, function, "missing", option)
                            expected = (status, "") if function == "_manifest_sha256" else (1, "\n")
                            self.assertEqual((r.returncode, r.stdout), expected, r.stderr)

    def test_the_stop_hook_restarts_once_from_a_digest_with_the_backslash(self):
        work = self.root / r"p\q"
        work.mkdir()
        (work / "PROMPT.md").write_text("prompt\n")
        (work / "fix_plan.md").write_text("plan\n")
        state = self.root / "ws/state/x"
        state.mkdir(parents=True)
        clean = hashlib.sha256(b"prompt\n").hexdigest()
        (state / "prompt.sha256").write_text(f"\\{clean}\n")
        (state / "iter").write_text("3\n")

        def stop():
            return self.run_in("shasum", [ROOT / "ralph-trio/bin/stop-hook.sh"], RALPH_PROMPT=str(work / "PROMPT.md"),
                               RALPH_FIX_PLAN=str(work / "fix_plan.md"), RALPH_TRIO_WORKSPACE=str(self.root / "ws"))
        r = stop()
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.assertIn("hash changed mid-session", r.stderr)
        self.assertEqual((state / "iter").read_text(), "0\n")
        self.assertFalse((state / "prompt.sha256").exists())
        r = stop()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["decision"], "block")
        self.assertEqual((state / "iter").read_text(), "1\n")
        self.assertEqual((state / "prompt.sha256").read_text(), clean + "\n")

    def spec_trio(self, tool="sha256sum", workspace="ws", unreadable=None, **env):
        repo = Path(tempfile.mkdtemp(prefix="repo-", dir=self.root))
        (repo / "BACKLOG.md").write_text("- [ ] task\n")
        (repo / "spec.md").write_text("# spec\n")
        for args in (("init", "-q"), ("add", "."),
                     ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "seed")):
            r = self.run_in(tool, [*GIT, *args], cwd=repo)
            self.assertEqual(r.returncode, 0, r.stderr)
        if unreadable:
            (repo / unreadable).chmod(0)
        r = self.run_in(tool, [ROOT / "spec-trio/bin/spec-trio.sh", "--spec", "spec.md", "--backlog", "BACKLOG.md",
                               "--max-iter", "1", "--dry-run"], cwd=repo,
                        SPEC_TRIO_WORKSPACE=str(self.root / workspace), **env)
        return repo, r

    def test_spec_trio_runs_in_a_workspace_with_a_backslash(self):
        # Only the workspace: with the spec under such a path too, both digests had the backslash.
        for tool in DIGEST_TOOLS:
            with self.subTest(tool=tool):
                repo, r = self.spec_trio(tool, workspace=tool + r"\qb")
                self.assertNotIn("\\", str(repo))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(list((self.root / (tool + r"\qb")).glob("log/x/contract-*/spec.md")), r.stderr)

    @unittest.skipIf(os.geteuid() == 0, "root reads a file of mode 000")
    def test_spec_trio_names_an_input_it_cannot_read(self):
        for name, label in (("spec.md", "spec"), ("BACKLOG.md", "backlog")):
            with self.subTest(name=name):
                repo, r = self.spec_trio(unreadable=name)
                self.assertEqual((r.returncode, r.stderr), (1, f"cannot fingerprint the {label}: {repo / name}\n"))

    def test_spec_trio_says_what_is_wrong_with_the_snapshot(self):
        # The snapshot is the second file it hashes.
        _, r = self.spec_trio(STUB_FAIL="2")
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stderr, r"\Acannot fingerprint the spec snapshot: /.*/contract-\w+/spec\.md\n\Z")
        repo, r = self.spec_trio(STUB_ALTER="2")
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stderr, r"\Athe spec snapshot does not match the spec as first read: /.*/contract-\w+/spec\.md /.*\n\Z")
        self.assertTrue(r.stderr.endswith(f" {repo / 'spec.md'}\n"), r.stderr)


if __name__ == "__main__":
    unittest.main()
