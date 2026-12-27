"""A model that takes its prompt as an argument gets an empty stdin (#548).

Its CLI used to inherit the caller's stdin, so a CLI that also reads stdin
waited on a terminal, or on a pipe nobody closes. The stdin given here holds
some bytes and stays open. The stub records one read of it: a byte means the
caller's stdin came through, an error means a closed descriptor.
"""

import json
import os
from pathlib import Path
import pty
import shlex
import shutil
import subprocess
import sys
import tempfile
import tty
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))
STUB = """\
#!{python} -I
import json, os, sys
try:
    stdin = os.read(0, 1).decode()
except OSError as error:
    stdin = repr(error)
with open({calls!r}, "a") as calls:
    calls.write(json.dumps({{"stdin": stdin, "template": sys.argv[1], "prompt": sys.argv[-1],
                            "stdbuf": "STDBUF_SHIM" in os.environ}}) + "\\n")
answer = "## Verdict\\nSHIP: fine\\n\\n## Findings\\nNone\\n"
if sys.argv[1] == "--final":
    open(sys.argv[2], "w").write(answer)
print(answer)
"""


class ArgvModelStdinTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        temp = tempfile.TemporaryDirectory(prefix="argv-model-stdin-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.calls = self.root / "calls"
        stub = self.executable("stub-cli", STUB.format(python=sys.executable, calls=str(self.calls)))
        config = self.root / "models.json"
        config.write_text(json.dumps({"models": {"argv-model": {
            "command": str(stub), "args": ["-p", "{prompt}"],
            "final_args": ["--final", "{final}", "{prompt}"],
        }, "plain-model": {"command": str(stub), "args": ["-p", "{prompt}"]}}, "roles": {}}))
        self.env = {"HOME": str(self.root), "PATH": os.environ["PATH"], "LC_ALL": "C",
                    "TMPDIR": str(self.root), "AGENT_TEAM_MODELS_CONFIG": str(config),
                    **git_isolation.ENV}

    def executable(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
        return path

    def run_on(self, terminal, command, **env):
        """Run command on a stdin that holds bytes and stays open; return the stub's records."""
        self.calls.unlink(missing_ok=True)
        ours, theirs = pty.openpty() if terminal else reversed(os.pipe())
        try:
            if terminal:
                # No echo: on macOS a child cannot exit while echoed bytes wait to be read.
                tty.setraw(theirs)
            os.write(ours, b"SENTINEL\n")
            result = process_group.run(command, cwd=self.root, env=self.env | env, stdin=theirs,
                                       text=True, capture_output=True, timeout=60)
        finally:
            os.close(ours)
            os.close(theirs)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.calls.exists(), "the model was not started: " + result.stderr)
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def test_every_registry_copy_with_and_without_stdbuf(self):
        # A private tools directory, so the host's own stdbuf cannot be picked.
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("bash", "cat", "env", "iconv", "jq", "tr", "wc"):
            (tools / name).symlink_to(shutil.which(name))
        self.executable("shim/gnustdbuf", '#!/bin/sh\nshift\nSTDBUF_SHIM=1 exec "$@"\n')
        paths = {False: str(tools), True: f"{self.root / 'shim'}{os.pathsep}{tools}"}
        final = shlex.quote(str(self.root / "final"))
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                lib = shlex.quote(str(ROOT / plugin / "lib/registry.sh"))
                for call, template in (("registry_run argv-model hello", "-p"),
                                       (f"registry_run_native argv-model hello {final}", "--final")):
                    for stdbuf, path in paths.items():
                        with self.subTest(shell=shell, plugin=plugin, call=call, stdbuf=stdbuf):
                            calls = self.run_on(False, [shell, "-c", f"set -euo pipefail; . {lib}; {call}"],
                                                PATH=path)
                            self.assertEqual(calls, [{"stdin": "", "template": template,
                                                      "prompt": "hello", "stdbuf": stdbuf}])

    def test_every_entry_point(self):
        # On a pipe the researcher and the generator read stdin themselves, as
        # context, so only a terminal reaches their model.
        work = self.root / "work"
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        (work / "file").write_text("change\n")
        prompt = self.root / "PROMPT.md"
        prompt.write_text("PROMPT-MARKER\n")
        plan = self.root / "fix_plan.md"
        plan.write_text("\n")
        cases = {
            "ask-reviewer": (False, "dev-trio/bin/ask-reviewer.sh"),
            "ask-critic": (False, "debate-conductor/lib/ask-critic.sh"),
            "ask-researcher": (True, "dev-trio/bin/ask-researcher.sh"),
            "ask-generator": (True, "debate-conductor/lib/ask-generator.sh"),
            "ralph-solo": (False, "ralph-trio/bin/ralph-solo.sh"),
        }
        for name, (terminal, script) in cases.items():
            for model in ("plain-model", "argv-model"):
                args = (["--worker-model", model, "--max-iter", "1", "--prompt", str(prompt),
                         "--fix-plan", str(plan)] if name == "ralph-solo" else ["--model", model, "PROMPT-MARKER"])
                with self.subTest(name, model=model):
                    calls = self.run_on(terminal, ["bash", "-c", 'cd "$1" && shift && exec "$@"', "_",
                                                   str(work), str(ROOT / script), *args])
                    self.assertEqual([call["stdin"] for call in calls], [""])
                    self.assertIn("PROMPT-MARKER", calls[0]["prompt"])


if __name__ == "__main__":
    unittest.main()
