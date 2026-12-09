"""A model command is looked up and probed as an executable, never as a shell function (#370).

A bare command (or env_command / *_CLI value) equal to the name of a function the
wrapper's shell holds — every registry_*, dev_trio_* and debate_conductor_* one —
used to pass the preflight with no executable on PATH, and the Claude login probe
ran the function. registry.sh's launch is covered by
runtime/tests/test_registry_differential.py and the resume launch by
tests/test_dev_trio_hosts.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))

# (plugin, check function, PM host variable, message prefix)
HOSTS = (
    ("dev-trio", "dev_trio_check_cli", "DEV_TRIO_PM_HOST", "dev-trio"),
    ("debate-conductor", "debate_conductor_check_cli", "DEBATE_CONDUCTOR_PM_HOST", "debate-conductor"),
)

CHECK = r'''
. "$1/lib/registry.sh"
. "$1/lib/host.sh"
fn370() { echo FUNCTION-RAN; }
claude() { printf '%s\n' '{"loggedIn":true}'; }
rc=0; REGISTRY_CMD_OVERRIDE="$3" "$2" "$4" || rc=$?
echo "rc=$rc"
'''


@unittest.skipUnless(shutil.which("jq"), "registry.sh needs jq")
class CommandLookupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        (self.bin / "noexec370").write_text("#!/bin/sh\n:\n")
        # A logged-out Claude: the executable the login probe must reach.
        claude = self.bin / "claude"
        claude.write_text('#!/bin/sh\nprintf \'%s\\n\' \'{"loggedIn":false}\'\nexit 1\n')
        claude.chmod(0o755)
        self.env = {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.root),
                    "TMPDIR": str(self.root), "AGENT_TEAM_MODELS_CONFIG": str(self.root / "absent.json")}

    def tearDown(self):
        self._tmp.cleanup()

    def check(self, shell, plugin, function, host_var, override, model):
        return subprocess.run([shell, "-c", CHECK, "_", str(ROOT / plugin), function, override, model],
                              capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                              env=self.env | {host_var: "codex"})

    def test_check_cli_refuses_a_function_or_a_non_executable_file(self):
        for shell in SHELLS:
            for plugin, function, host_var, prefix in HOSTS:
                for name in ("fn370", "noexec370"):
                    with self.subTest(shell=shell, plugin=plugin, command=name):
                        result = self.check(shell, plugin, function, host_var, name, "codex")
                        self.assertEqual(result.stdout, "rc=2\n", result.stderr)
                        self.assertEqual(result.stderr, f"{prefix}: CLI not found: {name} (model=codex)\n")

    def test_the_login_probe_runs_the_executable_not_a_function(self):
        for shell in SHELLS:
            for plugin, function, host_var, prefix in HOSTS:
                with self.subTest(shell=shell, plugin=plugin):
                    result = self.check(shell, plugin, function, host_var, "claude", "claude")
                    self.assertEqual(result.stdout, "rc=2\n", result.stderr)
                    self.assertIn(f"{prefix}: Claude login unverified in this environment "
                                  "(auth status: loggedIn=false, rc=1", result.stderr)

    def test_agent_team_models_doctor_reports_a_function_named_command_missing(self):
        # registry_list_model_ids is a function of agent-team-models.sh's own shell.
        for plugin in ("dev-trio", "debate-conductor"):
            with self.subTest(plugin=plugin):
                result = subprocess.run([str(ROOT / plugin / "bin" / "agent-team-models.sh"), "doctor"],
                                        capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                                        env=self.env | {"CODEX_CLI": "registry_list_model_ids"})
                lines = [line for line in result.stdout.splitlines() if line.lstrip().startswith("[")
                         and " codex -> " in line]
                self.assertEqual(lines, ["  [warn] codex -> registry_list_model_ids "
                                         "(not on PATH; set its env override or install it)"], result.stdout)

    def test_dev_trio_doctor_reports_a_function_named_reviewer_cli_missing(self):
        # Default mode: --smoke-only skips the role check.
        result = subprocess.run([str(ROOT / "dev-trio" / "bin" / "dev-trio-doctor.sh")],
                                capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL,
                                env=self.env | {"DEV_TRIO_PM_HOST": "claude", "DEV_TRIO_REVIEWER_MODEL": "codex",
                                                "REVIEWER_CLI": "registry_list_model_ids"})
        lines = [line for line in (result.stdout + result.stderr).splitlines() if "reviewer -> " in line]
        self.assertEqual(len(lines), 1, result.stdout + result.stderr)
        self.assertIn("reviewer -> codex: registry_list_model_ids missing; live invocation unavailable", lines[0])


if __name__ == "__main__":
    unittest.main()
