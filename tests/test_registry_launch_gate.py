"""registry_run starts no CLI once its caller has recorded a signal (#425).

A caller that records a signal instead of exiting on it stores the status in
`_REGISTRY_ABORT_RC[1]`; the registry checks that slot right before the launch.
The environment cannot fill the slot: an inherited variable of that name is
slot 0, and stays what it was for an `env_command` that names it.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))
CALL = 'st=0; registry_run {} p || st=$?; echo "rc=$st"'


class LaunchGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="registry-launch-gate-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.marker = self.root / "started"
        self.stubs = {}
        for name in ("stub-cli", "override-cli"):
            stub = self.root / name
            stub.write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' {name} >> {shlex.quote(str(self.marker))}\n"
                "cat >/dev/null\n"
                "echo answer\n")
            stub.chmod(0o755)
            self.stubs[name] = str(stub)
        config = self.root / "models.json"
        stub = self.stubs["stub-cli"]
        config.write_text(json.dumps({"models": {
            "stdin-model": {"command": stub, "args": [], "prompt_via": "stdin"},
            "argv-model": {"command": stub, "args": ["{prompt}"]},
            "env-model": {"command": stub, "env_command": "_REGISTRY_ABORT_RC",
                          "args": [], "prompt_via": "stdin"},
        }, "roles": {}}))
        self.env = {"HOME": str(self.root), "PATH": os.environ["PATH"], "LC_ALL": "C",
                    "AGENT_TEAM_MODELS_CONFIG": str(config)}

    def run_lib(self, shell, plugin, body, **env):
        """Source one copy under errexit, nounset and pipefail, as the callers do."""
        self.marker.unlink(missing_ok=True)
        lib = shlex.quote(str(ROOT / plugin / "lib" / "registry.sh"))
        script = f"set -euo pipefail; LIB={lib}; . \"$LIB\" || exit 99; {body}"
        return process_group.run([shell, "-c", script], env={**self.env, **env},
                                 stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)

    def started(self):
        return self.marker.read_text().splitlines() if self.marker.exists() else []

    def for_each_copy(self, check):
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    check(shell, plugin)

    def test_a_recorded_status_starts_nothing_and_is_returned(self):
        def check(shell, plugin):
            for model in ("stdin-model", "argv-model"):
                for recorded, rc in (("143", 143), ("130", 130), ("129", 129), ("1", 1),
                                     ("256", 1), ("1000", 1), ("01", 1), ("x", 1)):
                    r = self.run_lib(shell, plugin, f"_REGISTRY_ABORT_RC[1]={recorded}; " + CALL.format(model))
                    self.assertEqual((r.stdout, self.started()), (f"rc={rc}\n", []), (model, recorded))
                    self.assertEqual(r.stderr, f"registry: a signal arrived before model '{model}' "
                                               f"started; nothing was started (rc {recorded})\n")
        self.for_each_copy(check)

    def test_no_recorded_status_runs_as_before(self):
        def check(shell, plugin):
            for setup in ("", "_REGISTRY_ABORT_RC[1]=0;", "_REGISTRY_ABORT_RC[1]=;"):
                for model in ("stdin-model", "argv-model"):
                    r = self.run_lib(shell, plugin, f"{setup} " + CALL.format(model))
                    self.assertEqual((r.stdout, r.stderr, self.started()),
                                     ("answer\nrc=0\n", "", ["stub-cli"]), (setup, model))
        self.for_each_copy(check)

    def test_the_environment_cannot_record_a_status(self):
        def check(shell, plugin):
            r = self.run_lib(shell, plugin, CALL.format("stdin-model"), _REGISTRY_ABORT_RC="130")
            self.assertEqual((r.stdout, r.stderr, self.started()), ("answer\nrc=0\n", "", ["stub-cli"]))
        self.for_each_copy(check)

    def test_sourcing_again_keeps_a_recorded_status(self):
        def check(shell, plugin):
            r = self.run_lib(shell, plugin, '_REGISTRY_ABORT_RC[1]=143; . "$LIB" || exit 99; '
                                            + CALL.format("stdin-model"))
            self.assertEqual((r.stdout, self.started()), ("rc=143\n", []))
        self.for_each_copy(check)

    def test_an_env_command_naming_the_variable_still_reads_the_inherited_value(self):
        # A direct caller (no entry snapshot) reads env_command live: the
        # override in the environment runs, as it did before the gate existed.
        def check(shell, plugin):
            r = self.run_lib(shell, plugin, CALL.format("env-model"),
                             _REGISTRY_ABORT_RC=self.stubs["override-cli"])
            self.assertEqual((r.stdout, r.stderr, self.started()), ("answer\nrc=0\n", "", ["override-cli"]))
        self.for_each_copy(check)

    def test_a_caller_readonly_variable_does_not_change_the_check(self):
        # A local in the check would inherit a caller's readonly variable of its
        # name and keep that value; caller names that a local of the check
        # could plausibly use are made readonly here.
        def check(shell, plugin):
            r = self.run_lib(shell, plugin, "readonly rc=0 status=0 recorded=0 slot=0; "
                                            "_REGISTRY_ABORT_RC[1]=143; " + CALL.format("stdin-model"))
            self.assertEqual((r.stdout, self.started()), ("rc=143\n", []))
            r = self.run_lib(shell, plugin, "readonly rc=143 status=143 recorded=143 slot=143; "
                                            + CALL.format("stdin-model"))
            self.assertEqual((r.stdout, r.stderr, self.started()), ("answer\nrc=0\n", "", ["stub-cli"]))
        self.for_each_copy(check)


if __name__ == "__main__":
    unittest.main()
