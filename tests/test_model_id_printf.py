"""registry.sh and agent-team-models print a model id as written under xpg_echo (#416).

With xpg_echo on, echo rewrites a backslash escape in its argument, and `\\c`
ends the output there: an id like `m416\\c` printed with echo loses the rest of
the line and its newline. A caller turns xpg_echo on with an exported
BASHOPTS (bash 4.1 and later); `bash -O xpg_echo` does the same in every bash,
3.2 included, so these tests run the library and the CLI that way.

Each case compares whole lines: a line cut at `\\c` is missing, and the output
must end in a newline.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group
from jq_shim import write_jq_shim

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
CLI_COPIES = ("dev-trio", "debate-conductor")
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))

M = "m416\\c"   # a configured model
U = "u416\\c"   # an unknown model
# The definition rule's reason for an argv model whose args have no {prompt}.
NO_PROMPT = ("takes its prompt as an argument (prompt_via \"argv\") but its args template has no {prompt}, "
             "so the CLI would never see the prompt; add {prompt} where the prompt belongs, "
             "or use prompt_via \"stdin\"")


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="model-id-printf-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.config = self.root / "models.json"
        self.env = {
            "HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}",
            "AGENT_TEAM_MODELS_CONFIG": str(self.config), "LC_ALL": "C",
        }

    def write_config(self, models, roles=None):
        self.config.write_text(json.dumps({"models": models, "roles": roles or {}}))

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
        return path

    def run_bash(self, shell, argv):
        return process_group.run([shell, "-O", "xpg_echo", *argv], env=self.env, stdin=subprocess.DEVNULL,
                                 text=True, capture_output=True, timeout=30)

    def lib(self, shell, plugin, call, extra=()):
        libs = [ROOT / plugin / "lib" / "registry.sh", *(ROOT / plugin / "lib" / e for e in extra)]
        src = "".join(f". {shlex.quote(str(p))} || exit 99; " for p in libs)
        return self.run_bash(shell, ["-c", src + call])

    def cli(self, shell, plugin, *args):
        return self.run_bash(shell, [str(ROOT / plugin / "bin" / "agent-team-models.sh"), *args])

    def assert_lines(self, text, *lines):
        self.assertTrue(text.endswith("\n"), f"output does not end in a newline: {text!r}")
        got = text.splitlines()
        for line in lines:
            self.assertIn(line, got, f"missing whole line {line!r} in {text!r}")


class RegistryTests(Fixture):
    def each(self):
        return [(shell, plugin) for shell in SHELLS for plugin in REGISTRY_COPIES]

    def test_unknown_model(self):
        self.write_config({})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                for call in ("registry_prompt_via", "registry_check_model", "registry_resolve_command"):
                    r = self.lib(shell, plugin, f"{call} {shlex.quote(U)}")
                    self.assertEqual(r.returncode, 3, (call, r.stderr))
                    self.assert_lines(r.stderr, f"registry: unknown model '{U}'")

    def test_bad_prompt_via(self):
        self.write_config({M: {"command": "x", "prompt_via": "bad\\c", "args": []}})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.lib(shell, plugin, f"registry_prompt_via {shlex.quote(M)}")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assert_lines(r.stderr,
                                  f"registry: model '{M}' has prompt_via 'bad\\c'; use \"argv\" or \"stdin\"")

    def test_definition_reason_and_invalid_definition(self):
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.lib(shell, plugin, f"""registry_check_def {shlex.quote(M)} '{{"command":"x","args":[]}}'""")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertEqual(r.stderr, f"registry: model '{M}' {NO_PROMPT}\n")
                r = self.lib(shell, plugin, f"registry_check_def {shlex.quote(M)} 'not json'")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assert_lines(r.stderr, f"registry: model '{M}' has a definition that is not valid JSON")

    def test_no_command(self):
        # The definition rule refuses an empty command, not an absent one.
        self.write_config({M: {"prompt_via": "stdin", "args": []}})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.lib(shell, plugin, f"registry_resolve_command {shlex.quote(M)}")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertEqual(r.stderr, f"registry: model '{M}' has no command\n")

    def test_native_run_without_a_final_file(self):
        self.write_config({M: {"command": "x", "prompt_via": "stdin", "args": [],
                               "final_args": ["--final", "{final}"]}})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.lib(shell, plugin, f"registry_run_native {shlex.quote(M)} P")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assertEqual(r.stderr, f"registry: a native-capture run of model '{M}' needs a final file; "
                                 "nothing was started\n")

    def test_reserved_env_command(self):
        self.write_config({M: {"command": "x", "env_command": "_REGISTRY_ENV_NAMES",
                               "prompt_via": "stdin", "args": []}})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                # The name is reserved only once a wrapper has taken its entry snapshot.
                r = self.lib(shell, plugin, "_REGISTRY_ENV_NAMES=(); _REGISTRY_ENV_VALUES=(); "
                             f"registry_resolve_command {shlex.quote(M)}")
                self.assertEqual(r.returncode, 3, r.stderr)
                self.assert_lines(r.stderr, f"registry: model '{M}' has env_command _REGISTRY_ENV_NAMES, a name "
                                  "the wrapper's entry snapshot of the environment reserves; name another variable")

    def test_no_answer(self):
        blank = self.stub("blank-cli", "cat >/dev/null\necho ' '\n")
        silent = self.stub("silent-cli", "cat >/dev/null\n")
        self.write_config({
            M: {"command": str(blank), "prompt_via": "stdin", "args": []},
            "n416\\c": {"command": str(silent), "prompt_via": "stdin", "args": [],
                        "final_args": ["--final", "{final}"]},
        })
        missing = self.root / "answer"
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.lib(shell, plugin, f"registry_run_answer {shlex.quote(M)} question")
                self.assertEqual(r.returncode, 5, r.stderr)
                self.assert_lines(r.stderr, f"registry: model '{M}' exited 0 with no answer — treating as failure (rc=5)")
                r = self.lib(shell, plugin, f"registry_run_answer 'n416\\c' question {shlex.quote(str(missing))} native")
                self.assertEqual(r.returncode, 5, r.stderr)
                self.assert_lines(r.stderr, f"registry: model 'n416\\c' exited 0 without leaving an answer at {missing} "
                                  "— treating as failure (rc=5)")


class HostTests(Fixture):
    def test_dev_trio_cli_not_found(self):
        # debate-conductor's copy of this line is covered by 75-env-command.sh row P1.
        self.write_config({M: {"command": "/opt/x416\\cbin", "prompt_via": "stdin", "args": []}})
        self.env["DEV_TRIO_PM_HOST"] = "codex"
        for shell in SHELLS:
            with self.subTest(shell=shell):
                r = self.lib(shell, "dev-trio", f"dev_trio_check_cli {shlex.quote(M)}", extra=("host.sh",))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stderr, f"dev-trio: CLI not found: /opt/x416\\cbin (model={M})\n")


class JqFailureTests(Fixture):
    """The diagnostics that follow a failed jq read, with the read failed by a shim."""

    def setUp(self):
        super().setUp()
        self.counter = self.root / "jq-count"
        self.write_config({M: {"command": "x", "prompt_via": "stdin", "args": []}})

    def check(self, match, call, want):
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin, call=call):
                    write_jq_shim(self.bin, self.counter, shutil.which("jq"), match)
                    r = self.lib(shell, plugin, call)
                    self.assertGreaterEqual(int(self.counter.read_text()), 1, "the shim failed no call")
                    self.assertEqual(r.returncode, 3, r.stderr)
                    self.assertEqual(r.stderr, want)

    def test_prompt_via(self):
        self.check('.prompt_via // "argv"', f"registry_prompt_via {shlex.quote(M)}",
                   f"registry: cannot read prompt_via of model '{M}'\n")

    def test_builtin_predicate(self):
        self.check("has($id)", f"registry_model_is_builtin {shlex.quote(M)}",
                   f"registry: cannot check whether model '{M}' is built-in\n")

    def test_env_command(self):
        self.check('.env_command // ""', f"registry_resolve_command {shlex.quote(M)}",
                   f"registry: cannot read the env_command of model '{M}'\n")

    def test_command(self):
        self.check('.command // ""', f"registry_resolve_command {shlex.quote(M)}",
                   f"registry: cannot read the command of model '{M}'\n")

    def test_template_and_capture_mode(self):
        query = ("((.[$f] // []) | length) > 0", "final_args")
        self.check(query, f"registry_has_final {shlex.quote(M)}",
                   f"registry: cannot read the final_args of model '{M}'\n")
        answer = shlex.quote(str(self.root / "answer"))
        self.check(query, f"registry_run_answer {shlex.quote(M)} P {answer}",
                   f"registry: cannot read the final_args of model '{M}'\n"
                   f"registry_run_answer: cannot tell where model '{M}' would leave its answer; nothing was started\n")


class CliTests(Fixture):
    def each(self):
        return [(shell, plugin) for shell in SHELLS for plugin in CLI_COPIES]

    def test_show(self):
        self.write_config({M: {"command": "/opt/x416\\cbin", "prompt_via": "stdin", "args": []}})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.cli(shell, plugin, "show", U)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assert_lines(r.stderr, f"agent-team-models: unknown model '{U}' (run: agent-team-models list)")
                r = self.cli(shell, plugin, "show", M)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, "resolved binary: /opt/x416\\cbin")

    def test_doctor(self):
        ok = self.stub("ok416\\cbin", "exit 0\n")
        self.write_config({
            M: {"command": "/opt/x416\\cbin", "prompt_via": "stdin", "args": []},
            "ok416\\c": {"command": str(ok), "prompt_via": "stdin", "args": []},
            "bad416\\c": {"command": "x", "args": []},
            "nc416\\c": {"prompt_via": "stdin", "args": []},
        }, roles={"debate-conductor.generator": U, "dev-trio.reviewer": "ok416\\c"})
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                r = self.cli(shell, plugin, "doctor")
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assert_lines(r.stdout,
                                  f"  [FAIL] bad416\\c: model 'bad416\\c' {NO_PROMPT}",
                                  "  [FAIL] nc416\\c has no resolvable command",
                                  f"  [warn] {M} -> /opt/x416\\cbin (not on PATH; set its env override or install it)",
                                  f"  [ok]   ok416\\c -> {ok} ({ok})",
                                  "  [ok]   dev-trio.reviewer -> ok416\\c (config)",
                                  f"  [FAIL] debate-conductor.generator -> {U} (config) — no such model")

    def test_add_edit_set_role_remove(self):
        n = "n416\\c"
        for shell, plugin in self.each():
            with self.subTest(shell=shell, plugin=plugin):
                self.write_config({})
                r = self.cli(shell, plugin, "add", n, "--command", "x", "--stdin", "--arg", "-p")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, f"model '{n}' added")
                r = self.cli(shell, plugin, "edit", n, "--command", "y")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, f"model '{n}' updated")
                r = self.cli(shell, plugin, "set-role", "debate-conductor.generator", U)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assert_lines(r.stderr, f"agent-team-models: unknown model '{U}' (run: agent-team-models list)")
                r = self.cli(shell, plugin, "set-role", "debate-conductor.generator", n)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, f"role 'debate-conductor.generator' -> '{n}'")
                r = self.cli(shell, plugin, "remove", n)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assert_lines(r.stderr, f"agent-team-models: '{n}' is in use by role(s):")
                r = self.cli(shell, plugin, "remove", n, "--force", "--fallback", U)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assert_lines(r.stderr, f"agent-team-models: fallback model '{U}' does not exist")
                r = self.cli(shell, plugin, "remove", n, "--force", "--fallback", "codex")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, f"model '{n}' removed; reassigned role(s) to 'codex':")
                r = self.cli(shell, plugin, "add", n, "--command", "x", "--stdin", "--arg", "-p")
                self.assertEqual(r.returncode, 0, r.stderr)
                r = self.cli(shell, plugin, "remove", n)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assert_lines(r.stdout, f"model '{n}' removed")


if __name__ == "__main__":
    unittest.main()
