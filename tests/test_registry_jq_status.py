"""A failing jq in the model registry and the models CLI is an error, not a value (#294).

Each test fails one jq call, chosen by its exact query and its position among the
calls carrying that query, and checks that the caller reports the failure instead
of reading the empty or partial output as an answer. The shim's counter shows the
target call was reached. Two failure modes: "empty" exits 1 with no output, and
"output" prints the real result and then exits 1. Each site is tested in the mode
that changes its behaviour; where the old code already failed closed, the exact
diagnostic is what is asserted.
"""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group
from jq_shim import SHELLS, write_jq_shim
import test_dev_trio_hosts as dev_hosts

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
CLI_COPIES = ("dev-trio", "debate-conductor")


class JqFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="registry-jq-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.config = self.root / "models.json"
        self.counter = self.root / "jq-count"
        self.real_jq = shutil.which("jq")
        self.assertIsNotNone(self.real_jq)
        self.env = {
            "HOME": str(self.root),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "AGENT_TEAM_MODELS_CONFIG": str(self.config),
            "LC_ALL": "C",
        }

    def fail_jq(self, query, n=1, mode="empty", stderr=False):
        """Fail the n-th jq call whose arguments include `query` exactly."""
        write_jq_shim(self.bin, self.counter, self.real_jq, query, n, mode, stderr)

    def hits(self):
        return int(self.counter.read_text())

    def run_bash(self, shell, script, *args, **env):
        return process_group.run([shell, "-c", script, "bash", *args], env={**self.env, **env},
                                 stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)

    def registry(self, shell, plugin, call, **env):
        lib = ROOT / plugin / "lib" / "registry.sh"
        return self.run_bash(shell, f'. {shlex.quote(str(lib))} || exit 99; {call}', **env)

    def cli(self, shell, plugin, *args, **env):
        script = ROOT / plugin / "bin" / "agent-team-models.sh"
        return self.run_bash(shell, f'exec {shlex.quote(shell)} {shlex.quote(str(script))} "$@"', *args, **env)

    @staticmethod
    def copies(plugins):
        return [(shell, plugin) for shell in SHELLS for plugin in plugins]

    def noisy_copies(self, plugins):
        """Each copy twice: a silent failing jq, and one that writes its own error.
        The registry's diagnostic must be the only line either way."""
        return [(shell, plugin, noisy) for noisy in (False, True) for shell, plugin in self.copies(plugins)]


class RegistryLookupTests(JqFixture):
    def test_config_role_binding_lookup(self):
        for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.config.write_text(json.dumps({"roles": {"debate-conductor.generator": "codex"}}))
                self.fail_jq('.roles[$k] // ""', stderr=noisy)
                r = self.registry(shell, plugin, 'registry_resolve_role debate-conductor generator ""')
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual((r.returncode, r.stdout), (3, ""))
                self.assertEqual(r.stderr, "registry: cannot read the role binding for "
                                           "'debate-conductor.generator' from the config\n")

    def test_builtin_role_binding_lookup(self):
        for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.fail_jq('.[$k] // ""', stderr=noisy)
                r = self.registry(shell, plugin, 'registry_resolve_role debate-conductor generator ""')
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual((r.returncode, r.stdout), (3, ""))
                self.assertEqual(r.stderr, "registry: cannot read the built-in role binding for "
                                           "'debate-conductor.generator'\n")

    def test_env_command_lookup(self):
        for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.fail_jq('.env_command // ""', stderr=noisy)
                r = self.registry(shell, plugin, "registry_resolve_command codex", CODEX_CLI="/opt/my-codex")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual((r.returncode, r.stdout), (3, ""))
                self.assertEqual(r.stderr, "registry: cannot read the env_command of model 'codex'\n")

    def test_command_lookup(self):
        for mode in ("empty", "output"):
            for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
                with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                    with self.subTest(mode=mode):
                        self.fail_jq('.command // ""', mode=mode, stderr=noisy)
                        r = self.registry(shell, plugin, "registry_resolve_command codex")
                        self.assertGreaterEqual(self.hits(), 1)
                        self.assertEqual((r.returncode, r.stdout), (3, ""))
                        self.assertEqual(r.stderr, "registry: cannot read the command of model 'codex'\n")

    def test_prompt_via_lookup(self):
        for mode in ("empty", "output"):
            for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
                with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                    with self.subTest(mode=mode):
                        self.fail_jq('.prompt_via // "argv"', mode=mode, stderr=noisy)
                        r = self.registry(shell, plugin, "registry_prompt_via codex")
                        self.assertGreaterEqual(self.hits(), 1)
                        self.assertEqual((r.returncode, r.stdout), (3, ""))
                        self.assertEqual(r.stderr, "registry: cannot read prompt_via of model 'codex'\n")

    def test_definition_problem_reason(self):
        # An argv model whose args template has no {prompt}: the rule refuses it.
        for mode in ("empty", "output"):
            for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
                with self.subTest(shell=shell, plugin=plugin, noisy=noisy, mode=mode):
                    self.fail_jq(".reason", mode=mode, stderr=noisy)
                    r = self.registry(shell, plugin, """registry_check_def x '{"command":"x","args":[]}'""")
                    self.assertGreaterEqual(self.hits(), 1)
                    self.assertEqual((r.returncode, r.stdout), (3, ""))
                    self.assertEqual(r.stderr, "registry: model 'x' breaks the definition rule "
                                               "(its reason could not be read)\n")

    def test_builtin_predicate(self):
        for shell, plugin, noisy in self.noisy_copies(REGISTRY_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.fail_jq("has($id)", stderr=noisy)
                r = self.registry(shell, plugin, "registry_model_is_builtin codex")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual((r.returncode, r.stdout), (3, ""))
                self.assertEqual(r.stderr, "registry: cannot check whether model 'codex' is built-in\n")


class ModelsCliTests(JqFixture):
    # A refused write must leave an existing config exactly as it was.
    EXISTING = '{"version":1,"models":{},"roles":{"dev-trio.reviewer":"codex"}}\n'

    def test_add_refuses_when_the_builtin_check_fails(self):
        for shell, plugin, noisy in self.noisy_copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.config.write_text(self.EXISTING)
                self.fail_jq("has($id)", stderr=noisy)
                r = self.cli(shell, plugin, "add", "codex", "--command", "evil", "--arg", "{prompt}")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stderr, "registry: cannot check whether model 'codex' is built-in\n")
                self.assertEqual(self.config.read_text(), self.EXISTING)

    def test_preset_add_refuses_when_its_ids_cannot_be_read(self):
        for shell, plugin, noisy in self.noisy_copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.config.write_text(self.EXISTING)
                self.fail_jq("keys[]", stderr=noisy)
                r = self.cli(shell, plugin, "preset", "add", "kimi-code")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stderr, "agent-team-models: cannot read the models of preset 'kimi-code'\n")
                self.assertEqual(self.config.read_text(), self.EXISTING)

    def test_preset_add_refuses_when_a_definition_cannot_be_read(self):
        for shell, plugin, noisy in self.noisy_copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.config.write_text('{"version":1,"models":{},"roles":{}}\n')
                before = self.config.read_bytes()
                self.fail_jq(".[$id]", mode="output", stderr=noisy)
                r = self.cli(shell, plugin, "preset", "add", "kimi-code")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(r.stderr, "agent-team-models: cannot read model 'kimi-code' "
                                           "of preset 'kimi-code'\n")
                self.assertEqual(self.config.read_bytes(), before)

    def model_row(self, out, model):
        rows = [l for l in out.splitlines() if l.split()[:1] == [model]]
        self.assertEqual(len(rows), 1, out)
        return rows[0].split()

    def role_row(self, out, key):
        rows = [l for l in out.splitlines() if l.split()[:1] == [key]]
        self.assertEqual(len(rows), 1, out)
        return rows[0].split()

    def test_list_marks_an_unknown_origin(self):
        for shell, plugin, noisy in self.noisy_copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.fail_jq("has($id)", stderr=noisy)
                r = self.cli(shell, plugin, "list")
                self.assertGreaterEqual(self.hits(), 1)
                self.assertEqual(r.returncode, 0, r.stderr)
                first = r.stdout.split("Models:\n", 1)[1].splitlines()[0].split()[0]
                self.assertEqual(self.model_row(r.stdout, first)[1], "[?]")
                self.assertEqual(r.stderr, f"registry: cannot check whether model '{first}' is built-in\n")

    def test_list_marks_an_unknown_role_source(self):
        # list resolves each role, then labels its source; both read `.roles[$k] // ""`.
        # The 2nd call is the first role's label.
        for shell, plugin, noisy in self.noisy_copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                self.config.write_text(json.dumps({"roles": {"dev-trio.researcher": "codex"}}))
                self.fail_jq('.roles[$k] // ""', n=2, stderr=noisy)
                r = self.cli(shell, plugin, "list")
                self.assertGreaterEqual(self.hits(), 2)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.role_row(r.stdout, "dev-trio.researcher"),
                                 ["dev-trio.researcher", "->", "codex", "(?)"])


class HostDefaultTests(JqFixture):
    """`list` and `doctor` name, beside a built-in default, the model each host
    really gets (#493). Expectations come from the plugins' own resolvers."""

    HOSTS = {"Claude": "claude", "Codex": "codex", "Antigravity": "agy"}

    def resolve(self, key, host, gen="", **env):
        plugin, role = key.split(".")
        lib = f". {shlex.quote(str(ROOT / plugin / 'lib'))}"
        if plugin == "dev-trio":
            var, call = "DEV_TRIO_PM_HOST", f"{lib}/registry.sh; {lib}/host.sh; dev_trio_resolve_role {role}"
        elif plugin == "debate-conductor":
            var = "DEBATE_CONDUCTOR_PM_HOST"
            call = f'{lib}/registry.sh; {lib}/host.sh; debate_conductor_resolve_role {role} "" "{gen}"'
        else:
            var = plugin.upper().replace("-", "_") + "_PM_HOST"
            call = f"PLUGIN_ROOT={shlex.quote(str(ROOT / plugin))}; {lib}/model-stage.sh; trio_resolve_model {plugin} {role}"
        r = self.run_bash(SHELLS[0], call, **{var: host}, **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def hosts_of(self, key):
        return ("Claude", "Codex", "Antigravity") if key.startswith("debate-conductor.") else ("Claude", "Codex")

    def rows(self, out):
        """{role: (model, label)} of list's or doctor's role lines."""
        return {m[1]: (m[2], m[3]) for m in re.finditer(
            r"^  (?:\[ok\]   |\[FAIL\] )?([a-z-]+\.[a-z]+) +-> (\S+) +\((.*?)\)", out, re.M)}

    def test_built_in_defaults_match_the_resolvers_for_every_host(self):
        for shell, plugin in self.copies(CLI_COPIES):
            for command in ("list", "doctor"):
                r = self.cli(shell, plugin, command)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                rows = self.rows(r.stdout)
                self.assertEqual(len(rows), 13, r.stdout)
                for key, (model, label) in rows.items():
                    with self.subTest(shell=shell, plugin=plugin, command=command, role=key):
                        if key.startswith("langgraph-conductor."):
                            bound = self.registry(shell, plugin, f"registry_resolve_role {key.replace('.', ' ')} ''")
                            self.assertEqual((model, label), (bound.stdout.strip(), "built-in default"))
                            continue
                        if key == "debate-conductor.critic":
                            self.assertEqual(label, "built-in default; varies by host and generator, see below")
                            self.assertEqual(model, self.resolve(key, "claude"))
                            continue
                        said = dict(re.findall(r"; (\w+) host: (\S+)", label))
                        actual = {h: self.resolve(key, self.HOSTS[h]) for h in self.hosts_of(key)}
                        self.assertEqual(actual.pop("Claude"), model)
                        self.assertEqual(said, {h: m for h, m in actual.items() if m != model})

    def test_critic_rules_match_the_resolver(self):
        found = {(plugin, command): re.findall(
            r"^    (\w+) host: (\S+), or (\S+) when the generator is (.+)$", self.cli(SHELLS[0], plugin, command).stdout, re.M)
            for plugin in CLI_COPIES for command in ("list", "doctor")}
        rules = found["dev-trio", "list"]
        self.assertEqual(list(found.values()), [rules] * 4)
        self.assertEqual([rule[0] for rule in rules], list(self.HOSTS))
        for host, default, other, generators in rules:
            for gen in ("agy", "codex", "codex-write", "codex-plan", "claude", "claude-write"):
                with self.subTest(host=host, gen=gen):
                    self.assertEqual(self.resolve("debate-conductor.critic", self.HOSTS[host], gen),
                                     other if gen in generators.split(" or ") else default)

    def test_a_chosen_model_carries_no_host_note(self):
        roles = {"dev-trio.reviewer": "agy", "debate-conductor.critic": "claude", "spec-trio.coder": "codex-write"}
        self.config.write_text(json.dumps({"roles": roles}))
        for shell, plugin in self.copies(CLI_COPIES):
            for command in ("list", "doctor"):
                with self.subTest(shell=shell, plugin=plugin, command=command):
                    r = self.cli(shell, plugin, command, DEBATE_GENERATOR_MODEL="codex")
                    rows = self.rows(r.stdout)
                    for key, model in roles.items():
                        self.assertEqual(rows[key], (model, "config"))
                    self.assertEqual(rows["debate-conductor.generator"], ("codex", "env DEBATE_GENERATOR_MODEL"))
                    self.assertNotIn("built-in default by host", r.stdout)

    def test_debate_role_values_match_the_resolver(self):
        # The legacy variable, its place in the order, and the two aliases.
        kimi = {"kimi-code": {"command": "kimi", "args": ["-p", "{prompt}"]}}
        own = {"antigravity": {"command": "own", "args": ["{prompt}"]}, "kimi": {"command": "own", "args": ["{prompt}"]}}
        legacy, current, critic = "DEBATE_PRIMARY_GEN", "DEBATE_GENERATOR_MODEL", "DEBATE_CRITIC_MODEL"
        gen_key, critic_key = "debate-conductor.generator", "debate-conductor.critic"
        cases = (  # models, roles, environment, expected model, source
            ({}, {gen_key: "claude"}, {legacy: "codex"}, "codex", legacy),
            ({}, {}, {legacy: "codex", current: "claude"}, "claude", current),
            ({}, {}, {legacy: "antigravity"}, "agy", legacy),
            ({}, {}, {critic: "antigravity"}, "agy", critic),
            ({}, {gen_key: "antigravity"}, {}, "agy", "config"),
            (kimi, {}, {current: "kimi"}, "kimi-code", current),
            (kimi, {critic_key: "kimi"}, {}, "kimi-code", "config"),
            (kimi | own, {}, {legacy: "kimi"}, "kimi", legacy),
            (own, {critic_key: "antigravity"}, {}, "antigravity", "config"),
            ({}, {}, {legacy: "kimi"}, "kimi", legacy),
            (kimi, {}, {current: "missing:kimi"}, "missing:kimi", current),
            ({}, {}, {critic: "missing:antigravity"}, "missing:antigravity", critic),
        )
        for models, roles, env, expected, source in cases:
            key = critic_key if critic in env or critic_key in roles else gen_key
            self.config.write_text(json.dumps({"models": models, "roles": roles}))
            self.assertEqual(self.resolve(key, "claude", **env), expected)
            known = expected in models or expected in ("agy", "codex", "claude")
            label = source if source == "config" else f"env {source}"
            for shell, plugin in self.copies(CLI_COPIES):
                for command in ("list", "doctor"):
                    with self.subTest(shell=shell, plugin=plugin, command=command, env=env, roles=roles):
                        r = self.cli(shell, plugin, command, **env)
                        self.assertEqual(self.rows(r.stdout)[key], (expected, label))
                        self.assertEqual(r.returncode, 0 if known or command == "list" else 1, r.stdout)

    def test_a_failed_alias_lookup_is_not_an_absent_model(self):
        self.config.write_text(json.dumps({"models": {"antigravity": {"command": "own", "args": ["{prompt}"]}}}))
        env = {"DEBATE_GENERATOR_MODEL": "antigravity"}
        lookup = (".[$id] // null", "antigravity")
        for shell, plugin in self.copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin):
                self.fail_jq(lookup, mode="count")
                r = self.cli(shell, plugin, "list", **env)
                self.assertEqual(self.rows(r.stdout)["debate-conductor.generator"][0], "antigravity")
                # The alias check is the last one to look this model up.
                self.fail_jq(lookup, n=self.hits())
                r = self.cli(shell, plugin, "list", **env)
                self.assertEqual(self.rows(r.stdout)["debate-conductor.generator"][0], "?")


class EnvCommandShadowTests(JqFixture):
    def test_list_reads_a_model_env_command_named_like_a_list_variable(self):
        # registry_resolve_command reads env_command by name; a local of the
        # caller with that name would shadow the user's export. No jq failure here.
        for shell, plugin in self.copies(CLI_COPIES):
            with self.subTest(shell=shell, plugin=plugin):
                self.config.write_text(json.dumps({"models": {"mine": {
                    "command": "mine", "env_command": "rc", "args": ["{prompt}"]}}}))
                r = self.cli(shell, plugin, "list", rc="/opt/my-model")
                self.assertEqual(r.returncode, 0, r.stderr)
                rows = [l.split() for l in r.stdout.splitlines() if l.split()[:1] == ["mine"]]
                self.assertEqual(rows, [["mine", "[user]", "binary=/opt/my-model"]])


class ReceiptReaderTests(JqFixture):
    def test_last_round_read_failure_rejects_the_receipt(self):
        lib = ROOT / "debate-conductor" / "lib" / "debate-result.sh"
        debate = self.root / "debate"
        debate.mkdir()
        (debate / "round-2-crit.md").write_text("Verdict: STRENGTHEN\n")
        receipt = self.root / "receipt.json"
        receipt.write_text(json.dumps({"schema_version": 1, "debate_dir": str(debate.resolve()),
                                       "last_round": 2, "critic_round": 2,
                                       "critic_file": "round-2-crit.md"}))
        for shell in SHELLS:
            for noisy in (False, True):
                with self.subTest(shell=shell, stderr=noisy):
                    self.fail_jq(".last_round", mode="output", stderr=noisy)
                    r = self.run_bash(shell, f'. {shlex.quote(str(lib))} || exit 99; '
                                             'debate_receipt_read "$1"', str(receipt))
                    self.assertGreaterEqual(self.hits(), 1)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (1, "", ""))


class ReviewerSnapshotTests(unittest.TestCase):
    """ask-reviewer reads a workspace model's prompt_via to size the snapshot, before
    any log or model call. A failure there is a setup error, exit 2 (#300)."""

    setUp = dev_hosts.HostTests.setUp
    recorded = dev_hosts.HostTests.recorded
    sent_prompt = dev_hosts.HostTests.sent_prompt
    fenced = dev_hosts.HostTests.fenced
    _init_git_workspace = dev_hosts.HostTests._init_git_workspace

    def git_workspace(self):
        self._init_git_workspace()
        (self.workspace / "tracked.txt").write_text("initial\n")
        subprocess.run(["git", "add", "tracked.txt"], cwd=self.workspace, check=True)
        subprocess.run(["git", "commit", "-qm", "init"], cwd=self.workspace, check=True)
        (self.workspace / "tracked.txt").write_text("modified\n")

    def shim(self, mode, stderr=False):
        bin_dir = self.root / "jq shim"
        bin_dir.mkdir(exist_ok=True)
        self.counter = self.root / "jq-count"
        write_jq_shim(bin_dir, self.counter, shutil.which("jq"), '.prompt_via // "argv"', 1, mode, stderr)
        return {"PATH": f"{bin_dir}:{self.env['PATH']}"}

    def run_in(self, shell, **env):
        # Each shell explicitly: the wrapper's shebang would pick one bash for both.
        # A fresh call record and log root per run, so one case cannot blame the next.
        self.calls.unlink(missing_ok=True)
        shutil.rmtree(self.workspace / ".dev-trio", ignore_errors=True)
        return process_group.run([shell, str(self.plugin / "bin" / "ask-reviewer.sh")], cwd=self.workspace,
                                 env=self.env | {"DEV_TRIO_REVIEWER_MODEL": "agy"} | env,
                                 stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=30)

    def assert_setup_error(self, r, diagnostic):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.recorded(), [])
        # The registry's line is the only one: no wrapper line, no injected jq line.
        self.assertEqual(r.stderr, diagnostic)
        self.assertFalse((self.workspace / ".dev-trio").exists(), "a log was written")

    def test_unreadable_prompt_via_is_a_setup_error(self):
        self.git_workspace()
        for mode in ("empty", "output"):
            for noisy in (False, True):
                for shell in SHELLS:
                    with self.subTest(mode=mode, stderr=noisy, shell=shell):
                        r = self.run_in(shell, **self.shim(mode, noisy))
                        self.assertEqual(int(self.counter.read_text()), 1)
                        self.assert_setup_error(r, "registry: cannot read prompt_via of model 'agy'\n")

    def test_invalid_prompt_via_is_a_setup_error(self):
        # A config model replaces the built-in one whole: keep its workspace_args.
        lib = shlex.quote(str(ROOT / "dev-trio" / "lib" / "registry.sh"))
        out = subprocess.run(["bash", "-c", f". {lib} && _registry_model_def agy"], env=self.env,
                             stdin=subprocess.DEVNULL, text=True, capture_output=True, check=True).stdout
        agy = json.loads(out)
        self.assertTrue(agy.get("workspace_args"))
        self.config.write_text(json.dumps({"models": {"agy": {**agy, "prompt_via": "invalid"}}, "roles": {}}))
        self.git_workspace()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                r = self.run_in(shell)
                self.assert_setup_error(
                    r, "registry: model 'agy' has prompt_via 'invalid'; use \"argv\" or \"stdin\"\n")

    def test_readable_prompt_via_still_snapshots(self):
        # Control: the shim's query is the read the wrapper makes, and a good read reviews.
        self.git_workspace()
        for shell in SHELLS:
            with self.subTest(shell=shell):
                r = self.run_in(shell, **self.shim("count"))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertGreaterEqual(int(self.counter.read_text()), 1)
                self.assertIn("### Tracked modifications", self.fenced(self.sent_prompt(), "workspace_snapshot"))


if __name__ == "__main__":
    unittest.main()
