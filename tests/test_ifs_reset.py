"""The five wrappers restore bash's default IFS before anything else runs (#455).

A fresh bash never imports IFS from the environment, but a BASH_ENV file runs
before the script and can set it. Each wrapper's first commands are its `set`
line, a subshell probe that refuses a readonly IFS, and the reset. The
behavioral tests for each wrapper's own lists live with that wrapper's tests;
this module pins the order and the refusal for all five.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRAPPERS = {
    "dev-trio/bin/ask-reviewer.sh": "ask-reviewer",
    "dev-trio/bin/ask-researcher.sh": "ask-researcher",
    "ralph-trio/bin/ralph-debate.sh": "ralph-debate",
    "ralph-trio/bin/ralph-meta.sh": "ralph-meta",
    "spec-trio/bin/spec-trio.sh": "spec-trio",
}
RESET = "IFS=$' \\t\\n'"


def probe(name):
    return (f'( IFS=x ) 2>/dev/null || {{ echo "{name}: IFS is readonly; '
            'refusing to run" >&2; exit 2; }')


def shells():
    found = ("/bin/bash", shutil.which("bash"))
    return tuple(dict.fromkeys(s for s in found if s and os.path.exists(s)))


class IfsResetTests(unittest.TestCase):
    def test_set_probe_and_reset_come_first(self):
        for path, name in WRAPPERS.items():
            with self.subTest(path=path):
                lines = (ROOT / path).read_text().splitlines()
                self.assertTrue(lines[0].startswith("#!"), lines[0])
                code = [line for line in lines[1:]
                        if line.strip() and not line.lstrip().startswith("#")]
                self.assertRegex(code[0], r"^set -e?uo pipefail$")
                self.assertEqual(code[1:3], [probe(name), RESET])

    def test_a_readonly_ifs_is_refused_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            readonly = Path(tmp) / "readonly.bash_env"
            readonly.write_text("readonly IFS=\n")
            env = {k: v for k, v in os.environ.items() if k != "BASH_ENV"}
            for shell in shells():
                for path, name in WRAPPERS.items():
                    with self.subTest(shell=shell, path=path):
                        result = subprocess.run(
                            [shell, str(ROOT / path), "--help"], cwd=tmp,
                            env=env | {"BASH_ENV": str(readonly)}, stdin=subprocess.DEVNULL,
                            text=True, capture_output=True, timeout=20)
                        self.assertEqual(
                            (result.returncode, result.stdout, result.stderr),
                            (2, "", f"{name}: IFS is readonly; refusing to run\n"))
                        # The probe itself refuses nothing without the file.
                        result = subprocess.run(
                            [shell, str(ROOT / path), "--help"], cwd=tmp, env=env,
                            stdin=subprocess.DEVNULL, text=True, capture_output=True,
                            timeout=20)
                        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
