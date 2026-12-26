"""The Python that ralph-trio's scripts start imports nothing from the project they run in."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import git_isolation
import process_group

ROOT = Path(__file__).resolve().parents[1]
DROPPED = ("AGENT_TEAM", "BASH_ENV", "CLAUDE_", "DEV_TRIO_", "HERDR_", "PYTHON", "RALPH_", "TMUX")


class PythonIsolationTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="ralph-python-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.addCleanup(os.umask, os.umask(0o022))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.marker = self.root / "imported"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED)}
        self.env.update(HOME=str(self.root), AGENT_TEAM="x", RALPH_LOG_DIR=str(self.root / "log"),
                        RALPH_TRIO_WORKSPACE=str(self.root / "ws"), DEV_TRIO_BIN=str(ROOT / "dev-trio/bin"))
        subprocess.run(["git", "init", "-q"], cwd=self.repo, env=self.env, check=True)
        for name in ("json", "re", "datetime", "planted_control"):
            (self.repo / f"{name}.py").write_text(
                f"open({str(self.marker)!r}, 'a').write({name + chr(10)!r})\nraise ImportError({name!r})\n")
        # The control: a plain `python3 -` does import from the project.
        self.run_in(["python3", "-"], input="import planted_control\n")
        self.assertIn("planted_control", self.marker.read_text().splitlines())
        self.marker.unlink()

    def run_in(self, command, input="", **env):
        return process_group.run([str(part) for part in command], cwd=self.repo, env=self.env | env,
                                 input=input, text=True, capture_output=True, timeout=30)

    def test_stop_hook(self):
        (self.repo / "PROMPT.md").write_text("the prompt\n")
        (self.repo / "fix_plan.md").write_text("the plan\n")
        result = self.run_in([ROOT / "ralph-trio/bin/stop-hook.sh"], input="{}",
                             RALPH_PROMPT="PROMPT.md", RALPH_FIX_PLAN="fix_plan.md")
        self.assertFalse(self.marker.exists(), "a module of the project was imported")
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["decision"], "block")
        self.assertIn("the prompt", response["reason"])

    def test_meta_cutoff(self):
        # The repository has no commit, so the run ends right after the cutoff,
        # before any reviewer starts.
        result = self.run_in([ROOT / "ralph-trio/bin/ralph-meta.sh", "--since", "1 hour ago"])
        self.assertFalse(self.marker.exists(), "a module of the project was imported")
        self.assertIn("ralph-meta: git log failed", result.stderr)


if __name__ == "__main__":
    unittest.main()
