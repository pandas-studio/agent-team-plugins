"""Exercise debate-conductor host defaults with recording CLIs, never providers."""

import importlib.util
import json
import os
import pickle
import signal
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jq_shim import SHELLS, write_jq_shim
import process_group

PLUGIN = Path(__file__).resolve().parents[1] / "debate-conductor"
VERDICT = "## Verdict\nSTRENGTHEN - position is sound.\n\nVerdict: STRENGTHEN\n"


class DebateHostTests(unittest.TestCase):
    def setUp(self):
        # Fixtures make their directories with the process umask, and the log
        # directory checks (#373) refuse a group-writable one, so a caller's
        # umask 002 would fail every run. Tests of another umask set their own.
        self.addCleanup(os.umask, os.umask(0o022))
        temporary = tempfile.TemporaryDirectory(prefix="debate conductor ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.plugin = self.root / "installed plugin"
        shutil.copytree(PLUGIN, self.plugin)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.calls = self.root / "calls.jsonl"
        self.config = self.root / "models.json"
        self.config.write_text('{"models":{},"roles":{}}')
        self.stub = self.root / "record cli"
        self.stub.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            # agy, claude and codex read the prompt from stdin (#102, #147); it is
            # recorded after a '<stdin>' marker. run_cli gives the wrappers an
            # empty, closed stdin, so an argv model reads nothing here.
            "data = '' if sys.stdin.isatty() else sys.stdin.read()\n"
            "if data:\n"
            "    args = args + ['<stdin>', data]\n"
            "with open(os.environ['STUB_CALLS'], 'a') as f:\n"
            "    f.write(json.dumps(args)+'\\n')\n"
            # Whether this process holds fd 8 (a role wrapper's log) or fd 9 (the
            # answer side's raw diagnostics), when asked. Both are probed before
            # either record is opened, so a record's own descriptor is never seen.
            "held = {}\n"
            "for fd in (8, 9):\n"
            "    try:\n"
            "        os.fstat(fd); held[fd] = 'open'\n"
            "    except OSError:\n"
            "        held[fd] = 'closed'\n"
            "for fd in (8, 9):\n"
            "    if os.environ.get(f'STUB_FD{fd}'):\n"
            "        with open(os.environ[f'STUB_FD{fd}'], 'a') as f:\n"
            "            f.write(held[fd] + '\\n')\n"
            "if args == ['auth','status','--json']:\n"
            "    print(os.environ['STUB_AUTH'])\n"
            "    sys.exit(int(os.environ.get('STUB_AUTH_RC','0')))\n"
            "if '--output-last-message' in args:\n"
            "    with open(args[args.index('--output-last-message') + 1], 'w') as f:\n"
            "        f.write(os.environ['STUB_RESPONSE'])\n"
            "print(os.environ['STUB_RESPONSE'])\n"
            "sys.exit(int(os.environ.get('STUB_RC','0')))\n"
        )
        self.stub.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("DEBATE_", "AGENT_TEAM", "ANTHROPIC_", "CLAUDE_", "CODEX_",
             "CRITIC_", "GENERATOR_", "AGY_", "STUB_"))}
        self.env.update(
            AGENT_TEAM="host-test", TMUX="", AGENT_TEAM_MODELS_CONFIG=str(self.config),
            CLAUDE_CLI=str(self.stub), CODEX_CLI=str(self.stub), AGY_CLI=str(self.stub),
            STUB_CALLS=str(self.calls), STUB_RESPONSE=VERDICT,
            STUB_AUTH=json.dumps(dict(loggedIn=True, authMethod="fixture")),
        )

    def run_cli(self, script, *args, **env):
        before = self.config.read_bytes()
        executable = self.plugin / "bin" / script
        if not executable.exists():
            executable = self.plugin / "lib" / script
        result = process_group.run(
            [str(executable), *args], cwd=self.workspace,
            env=self.env | env, input="", text=True, capture_output=True, timeout=20,
        )
        self.assertEqual(self.config.read_bytes(), before, "wrapper changed role config")
        return result

    def recorded(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def latest_debate(self):
        return (self.workspace / ".debate-conductor/log/host-test/latest-debate").resolve()

    def test_default_debate_ends_with_a_second_critic_round_for_all_hosts(self):
        for host in ('claude', 'codex', 'agy'):
            with self.subTest(host=host):
                receipt = self.root / f'default-{host}.json'
                result = self.run_cli('debate.sh', 'default rounds fixture',
                                      DEBATE_CONDUCTOR_PM_HOST=host, DEBATE_RECEIPT=str(receipt))
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(receipt.read_text())
                self.assertEqual((data['last_round'], data['critic_round'], data['critic_file']),
                                 (4, 4, 'round-4-crit.md'))
                ledger = Path(data['debate_dir']) / 'index.jsonl'
                ended = [e for line in ledger.read_text().splitlines()
                         if (e := json.loads(line)).get('t') == 'end' and e['rc'] == 0]
                self.assertEqual([(e['round'], e['role']) for e in ended],
                                 [(1, 'gen'), (2, 'crit'), (3, 'gen'), (4, 'crit')])

    def test_explicit_quick_rounds_and_convergence_cap_override_normal_default(self):
        for args, expected, response in (
            (('-n', '2'), 2, VERDICT),
            (('--until-converged',), 6, 'Verdict: RECONSIDER\n'),
        ):
            with self.subTest(args=args):
                receipt = self.root / f'override-{expected}.json'
                result = self.run_cli('debate.sh', *args, 'round override fixture',
                                      DEBATE_RECEIPT=str(receipt), STUB_RESPONSE=response)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(receipt.read_text())
                self.assertEqual(data['last_round'], expected)
                self.assertEqual(data['critic_round'], expected)

    def test_legacy_critic_default_uses_codex_without_claude_auth(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.recorded()
        self.assertEqual(calls[0][:4], ["--input-format", "text", "--output-format", "text"])
        self.assertEqual(calls[0][-2], "<stdin>")
        self.assertEqual(calls[1][0], "exec")
        critic = self.workspace / ".debate-conductor/log/host-test/latest-debate/round-2-crit.md"
        self.assertIn("crit codex", critic.read_text())

    def test_codex_pm_critic_default_uses_claude_and_auth_preflight(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.recorded()
        self.assertEqual(calls[0], ["auth", "status", "--json"])
        self.assertEqual(calls[1][:4], ["--input-format", "text", "--output-format", "text"])
        self.assertEqual(calls[1][-2], "<stdin>")
        self.assertEqual(calls[2], ["auth", "status", "--json"])
        self.assertEqual(calls[3][0], "-p")
        critic = self.workspace / ".debate-conductor/log/host-test/latest-debate/round-2-crit.md"
        self.assertIn("crit claude", critic.read_text())
        self.assertIn("PM host: Codex", result.stdout)
        metadata = json.loads((self.latest_debate() / "models.json").read_text())
        self.assertEqual(metadata["pm_host"], "codex")
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "claude")
        self.assertFalse(metadata["rotate"])
        self.assertEqual(metadata["sources"]["generator"], "current-resolution")
        self.assertEqual(metadata["sources"]["critic"], "current-resolution")

    def test_config_overrides_codex_host_default(self):
        self.config.write_text('{"roles":{"debate-conductor.critic":"codex"}}')
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded()[1][0], "exec")
        critic = self.workspace / ".debate-conductor/log/host-test/latest-debate/round-2-crit.md"
        self.assertIn("crit codex", critic.read_text())

    def dispatch(self, *args, runner=()):
        prepared = self.run_cli("team-3pane.sh", "--view=none")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        context = json.loads(prepared.stdout)["context_file"]
        result = self.run_cli("run-debate.sh", "--host=claude", "--context", context, *runner, "--", *args)
        if result.returncode:
            return result, None
        read = self.run_cli("run-debate.sh", "--read-receipt", "--context", context)
        self.assertEqual(read.returncode, 0, read.stderr)
        return result, json.loads(read.stdout)

    def prompts(self):
        return [call[call.index("<stdin>") + 1] for call in self.recorded() if "<stdin>" in call]

    def test_a_topic_after_the_engine_separator_may_start_with_a_dash(self):
        # Through the real runner and engine: a new debate, then a continuation (#307).
        for topic in ("--help", "--", "-topic with 'quotes' and spaces"):
            with self.subTest(topic=topic):
                self.calls.unlink(missing_ok=True)
                result, receipt = self.dispatch("-n", "2", "--gen=codex", "--crit=claude", "--", topic)
                self.assertEqual(result.returncode, 0, result.stderr)
                debate = Path(receipt["debate_dir"])
                self.assertEqual(receipt["last_round"], 2)
                self.assertEqual((debate / "topic.txt").read_text(), topic + "\n")
                models = json.loads((debate / "models.json").read_text())
                self.assertEqual((models["generator"], models["critic"]), ("codex", "claude"))
                result, receipt = self.dispatch("-n", "1", "--", topic, runner=("--continue-from", str(debate)))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((receipt["debate_dir"], receipt["last_round"]), (str(debate), 3))
                prompts = self.prompts()
                self.assertEqual(len(prompts), 3)
                for prompt in prompts:
                    self.assertIn(f"Topic: {topic}. ", prompt)

    def test_a_context_file_may_start_with_a_dash(self):
        # cat would read the first name as options and the second as stdin.
        for name in ("-notes.md", "-"):
            (self.workspace / name).write_text(f"context body of {name}\n")
            for args in (("--", "topic", name), ("--context=" + name, "--", "-topic"), ("--context", name, "topic")):
                with self.subTest(name=name, args=args):
                    self.calls.unlink(missing_ok=True)
                    result, receipt = self.dispatch("-n", "1", *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual((Path(receipt["debate_dir"]) / "context.md").read_text(),
                                     f"context body of {name}\n")
                    self.assertIn(f"context body of {name}", self.prompts()[0])

    def test_the_engine_separator_keeps_the_argument_errors(self):
        for args, message in ((("--", "-topic", "-context", "-third"), "extra arg: -third"),
                              (("topic", "--", "context", "--rotate"), "extra arg: --rotate"),
                              (("--", "", "notes.md"), "empty topic or context file after --"),
                              (("--", "topic", "", "notes.md"), "empty topic or context file after --"),
                              (("-n", "1", "--"), "Usage: ")):
            with self.subTest(args=args):
                result, _ = self.dispatch(*args)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertTrue(result.stderr.startswith(message), result.stderr)
                self.assertEqual(self.recorded(), [])

    def test_the_library_says_that_the_engine_ends_options(self):
        # ralph-debate trusts this answer instead of probing debate.sh.
        lib = self.plugin / "lib/debate-result.sh"
        answer = process_group.run(
            ["bash", "-c", '. "$1"; declare -F debate_accepts_end_of_options && debate_accepts_end_of_options',
             "bash", str(lib)], env=self.env, input="", text=True, capture_output=True, timeout=20)
        self.assertEqual((answer.returncode, answer.stdout), (0, "debate_accepts_end_of_options\n"), answer.stderr)
        engine = self.run_cli("debate.sh", "--", "")
        self.assertEqual(engine.returncode, 2, engine.stdout)
        self.assertIn("empty topic or context file after --", engine.stderr)
        self.assertEqual(self.recorded(), [])

    def test_documented_dispatches_end_the_options_before_the_topic(self):
        commands = {}
        for path in [*self.plugin.glob("*-skills/*/SKILL.md"), self.plugin / "lib/view-workflow.md"]:
            for line in path.read_text().splitlines():
                if "run-debate.sh" in line and "--host=" in line and " -- " in line:
                    commands.setdefault(str(path.relative_to(self.plugin)), []).append(line)
        self.assertEqual({path: len(lines) for path, lines in commands.items()}, {
            "claude-skills/run/SKILL.md": 4, "claude-skills/continue/SKILL.md": 1,
            "codex-skills/run/SKILL.md": 1, "codex-skills/continue/SKILL.md": 1,
            "agy-skills/run/SKILL.md": 1, "agy-skills/continue/SKILL.md": 1,
            "lib/view-workflow.md": 2})
        for path, lines in commands.items():
            for line in lines:
                with self.subTest(path=path, line=line):
                    parts = line.split(" -- ")
                    self.assertEqual(len(parts), 3)
                    self.assertRegex(parts[1], r"^(-n |--until-converged)")
                    self.assertRegex(parts[2], r"^'<(topic|read topic-file|the user)")

    def test_agy_pm_dispatch_and_continue_keep_external_roles(self):
        prepared = self.run_cli("team-3pane.sh", "--view=none")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        context = json.loads(prepared.stdout)["context_file"]
        result = self.run_cli("run-debate.sh", "--host=agy", "--context", context,
                              "--", "external roles fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PM host: Antigravity", result.stdout)
        read = self.run_cli("run-debate.sh", "--read-receipt", "--context", context)
        self.assertEqual(read.returncode, 0, read.stderr)
        receipt = json.loads(read.stdout)
        debate = Path(receipt["debate_dir"])
        metadata = json.loads((debate / "models.json").read_text())
        self.assertEqual((metadata["pm_host"], metadata["generator"], metadata["critic"]),
                         ("agy", "claude", "codex"))
        self.assertEqual(receipt["critic_round"], 4)
        calls = self.recorded()
        self.assertEqual(calls[0], ["auth", "status", "--json"])
        self.assertEqual([c[0] for c in calls if c[:2] != ["auth", "status"]],
                         ["-p", "exec", "-p", "exec"])
        # Host changes must not silently change a saved pair on continuation.
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2",
                              "external roles fixture", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gen claude", (debate / "round-5-gen.md").read_text())
        self.assertIn("crit codex", (debate / "round-6-crit.md").read_text())

    def test_agy_pm_unverified_login_does_not_start_or_move_selection(self):
        result = self.run_cli("debate.sh", "unverified login fixture",
                              DEBATE_CONDUCTOR_PM_HOST="agy", STUB_AUTH='{"loggedIn":false}',
                              STUB_AUTH_RC="1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("Claude login unverified", result.stderr)
        self.assertIn("stop and check claude auth status in your own terminal", result.stderr)
        self.assertNotIn("rerun this same command once with host approval", result.stderr)
        self.assertEqual(self.recorded(), [["auth", "status", "--json"]])
        self.assertFalse((self.workspace / ".debate-conductor/log/host-test/latest-debate").exists())

    def test_agy_role_overrides_preserve_distinct_defaults(self):
        result = self.run_cli("debate.sh", "-n", "2", "--gen=codex", "role override",
                              DEBATE_CONDUCTOR_PM_HOST="agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        metadata = json.loads((self.latest_debate() / "models.json").read_text())
        self.assertEqual((metadata["generator"], metadata["critic"]), ("codex", "claude"))

    def test_doctor_smoke_ignores_user_model_config_and_env(self):
        self.config.write_text('{"roles":{"debate-conductor.critic":"codex"}}')
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("tmux", "agy", "codex", "claude"):
            tool = tools / name
            tool.write_text("#!/usr/bin/env sh\nexit 0\n")
            tool.chmod(0o755)

        result = process_group.run(
            [str(self.plugin / "bin" / "debate-conductor-doctor.sh")],
            cwd=self.workspace,
            env=self.env | {
                "PATH": str(tools) + os.pathsep + self.env["PATH"],
                "DEBATE_CONDUCTOR_PM_HOST": "codex",
                "DEBATE_GENERATOR_MODEL": "codex",
                "DEBATE_PRIMARY_GEN": "codex",
                "DEBATE_CRITIC_MODEL": "agy",
            },
            input="",
            text=True,
            capture_output=True,
            # The doctor runs five stub debates: ~16 s alone, more under a full suite.
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Codex PM host", result.stdout)

    def test_doctor_generator_stub_checks_text_flags(self):
        doctor = (self.plugin / "bin" / "debate-conductor-doctor.sh").read_text()
        stub = doctor.split('cat > "$STUB_GEN" <<\'STUB\'\n', 1)[1].split("\nSTUB\n", 1)[0]
        script = self.root / "doctor-generator-stub.sh"
        script.write_text(stub + "\n")
        flags = ["--input-format", "text", "--output-format", "text"]
        valid = process_group.run(["bash", str(script), *flags], input="draft", text=True,
                                  capture_output=True, timeout=5)
        self.assertEqual(valid.returncode, 0, valid.stderr)
        invalid = process_group.run(["bash", str(script), *flags[:-1], "json"], input="draft",
                                    text=True, capture_output=True, timeout=5)
        self.assertEqual(invalid.returncode, 2, invalid.stdout + invalid.stderr)
        self.assertIn("expected stdin text flags", invalid.stderr)

    def test_role_env_overrides_config(self):
        self.config.write_text('{"roles":{"debate-conductor.critic":"codex"}}')
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex",
                              DEBATE_CRITIC_MODEL="claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded()[0], ["auth", "status", "--json"])
        self.assertEqual(self.recorded()[2], ["auth", "status", "--json"])
        critic = self.workspace / ".debate-conductor/log/host-test/latest-debate/round-2-crit.md"
        self.assertIn("crit claude", critic.read_text())

    def test_cli_flag_overrides_codex_host_default(self):
        result = self.run_cli("debate.sh", "-n", "2", "--primary-crit", "codex",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.recorded()[1][0], "exec")

    def test_one_round_run_skips_unscheduled_critic_preflight(self):
        result = self.run_cli("debate.sh", "-n", "1", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex",
                              CRITIC_CLI="/missing/unused-critic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.latest_debate() / "round-2-crit.md").exists())
        self.assertNotIn(["auth", "status", "--json"], self.recorded())

    def test_unknown_model_does_not_retarget_latest_debate(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()

        result = self.run_cli("debate.sh", "-n", "2", "--primary-gen", "typo", "bad topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.latest_debate(), first_dir)

    def test_continue_preserves_started_models_across_pm_hosts(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["critic"], "codex")
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("crit codex", (first_dir / "round-4-crit.md").read_text())
        self.assertNotIn(["auth", "status", "--json"], self.recorded())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["pm_host"], "codex")
        self.assertEqual(metadata["critic"], "codex")
        self.assertEqual(metadata["sources"]["generator"], "current-resolution")
        self.assertEqual(metadata["sources"]["critic"], "current-resolution")

    def role_logs(self, log_dir):
        return sorted(p.name for p in Path(log_dir).glob("*.log")
                      if p.name.startswith(("gen-", "crit-")) and not p.is_symlink())

    def assert_round_pair_logged(self, log_dir, before):
        """One new generator log and one new critic log, each behind its own link."""
        new = sorted(set(self.role_logs(log_dir)) - set(before))
        self.assertEqual([n.split("-")[0] for n in new], ["crit", "gen"], new)
        self.assertEqual(os.readlink(Path(log_dir) / "latest-crit.log"), new[0])
        self.assertEqual(os.readlink(Path(log_dir) / "latest-gen.log"), new[1])
        return self.role_logs(log_dir)

    def test_continue_keeps_role_logs_with_the_debate_whatever_team_the_caller_is_in(self):
        log_root = self.workspace / ".debate-conductor/log"
        # Started where no team is named: the team is "default".
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", AGENT_TEAM="", HERDR_ENV="")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = (log_root / "default/latest-debate").resolve()
        before = self.assert_round_pair_logged(log_root / "default", [])
        for label, env in (
            ("herdr tab", dict(AGENT_TEAM="", HERDR_ENV="1", HERDR_TAB_ID="w6:t2")),
            ("another team", dict(AGENT_TEAM="elsewhere", HERDR_ENV="")),
        ):
            with self.subTest(caller=label):
                result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                                      "fixture topic", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                before = self.assert_round_pair_logged(log_root / "default", before)
                self.assertEqual(sorted(p.name for p in log_root.iterdir()), ["default"])

    def _untracked(self):
        return subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"],
                              cwd=self.workspace, check=True, capture_output=True,
                              text=True).stdout.splitlines()

    def test_a_debate_leaves_nothing_for_git_to_add(self):
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        for root in (None, self.workspace / "my logs"):
            with self.subTest(root=root):
                extra = {} if root is None else {"DEBATE_LOG_DIR": str(root)}
                result = self.run_cli("debate.sh", "-n", "2", "fixture topic", AGENT_TEAM="fresh", **extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                logs = (root or self.workspace / ".debate-conductor/log") / "fresh"
                self.assertTrue((logs / "latest-debate/round-2-crit.md").is_file())
                self.assertEqual(self._untracked(), [])
                self.assertEqual((logs / ".gitignore").read_bytes(), b"*\n")
                self.assertEqual((logs / ".gitignore").stat().st_mode & 0o777, 0o600)

    def test_a_role_wrapper_on_its_own_leaves_nothing_for_git_to_add(self):
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        for script in ("ask-generator.sh", "ask-critic.sh"):
            with self.subTest(script=script):
                team = script.partition(".")[0]
                result = process_group.run(
                    [str(self.plugin / "lib" / script), "fixture prompt"], cwd=self.workspace,
                    env=self.env | {"AGENT_TEAM": team}, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                logs = self.workspace / ".debate-conductor/log" / team
                self.assertEqual(len(self.role_logs(logs)), 1)
                self.assertEqual(self._untracked(), [])
                # A developer's own `*.log` rule would hide both files too.
                self.assertEqual((logs / ".gitignore").read_bytes(), b"*\n")

    def test_a_team_directory_that_was_there_before_gets_no_ignore_file(self):
        # `*` there would hide the user's own files from Git.
        subprocess.run(["git", "init", "-q"], cwd=self.workspace, check=True)
        source = self.workspace / "src"
        source.mkdir()
        (source / "module.py").write_text("print()\n")
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", AGENT_TEAM="src",
                              DEBATE_LOG_DIR=str(self.workspace))
        self.assertEqual(result.returncode, 0, result.stderr)
        # Continuing adds none either: the debate's directory was there before.
        result = self.run_cli("debate.sh", "--continue-from", str(source / "latest-debate"), "-n", "2",
                              "fixture topic", AGENT_TEAM="src")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.workspace.rglob(".gitignore")), [])
        self.assertIn("?? src/module.py", self._untracked())

    def test_fresh_debate_in_a_herdr_tab_keeps_everything_under_the_tab_team(self):
        log_root = self.workspace / ".debate-conductor/log"
        receipt = self.root / "herdr-receipt.json"
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", DEBATE_RECEIPT=str(receipt),
                              AGENT_TEAM="", HERDR_ENV="1", HERDR_TAB_ID="w6:t2")
        self.assertEqual(result.returncode, 0, result.stderr)
        team_dir = log_root / "herdr-w6-t2"
        self.assertEqual(sorted(p.name for p in log_root.iterdir()), ["herdr-w6-t2"])
        self.assert_round_pair_logged(team_dir, [])
        debate_dir = Path(json.loads(receipt.read_text())["debate_dir"])
        self.assertEqual(debate_dir.parent, team_dir.resolve())
        self.assertEqual((team_dir / "latest-debate").resolve(), debate_dir)
        self.assertIn(f"monitor: tail -F {team_dir.resolve()}/latest-gen.log\n", result.stderr)

    def test_continue_does_not_need_the_earlier_role_logs(self):
        log_root = self.workspace / ".debate-conductor/log"
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", AGENT_TEAM="", HERDR_ENV="")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = (log_root / "default/latest-debate").resolve()
        for name in self.role_logs(log_root / "default") + ["latest-gen.log", "latest-crit.log"]:
            (log_root / "default" / name).unlink()
        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2", "fixture topic",
                              AGENT_TEAM="", HERDR_ENV="1", HERDR_TAB_ID="w6:t2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_round_pair_logged(log_root / "default", [])
        self.assertEqual(sorted(p.name for p in log_root.iterdir()), ["default"])

    def test_continue_follows_the_log_root_the_debate_was_written_under(self):
        elsewhere = self.root / "other-root"
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", DEBATE_LOG_DIR=str(elsewhere))
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = (elsewhere / "host-test/latest-debate").resolve()
        before = self.assert_round_pair_logged(elsewhere / "host-test", [])
        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_round_pair_logged(elsewhere / "host-test", before)
        self.assertFalse((self.workspace / ".debate-conductor/log/host-test").exists())

    def test_continue_from_a_moved_debate_logs_beside_it_and_replaces_only_links(self):
        home = self.workspace / ".debate-conductor/log/host-test"
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        at_home = self.role_logs(home)
        # Moved under a parent whose name could not be a team, next to files
        # that are not this wrapper's links: one regular file, one directory.
        parent = self.root / "moved dir"
        parent.mkdir()
        (parent / "latest-gen.log").write_text("not a link\n")
        (parent / "latest-crit.log").mkdir()
        moved = parent / first_dir.name
        first_dir.rename(moved)
        result = self.run_cli("debate.sh", "--continue-from", str(moved), "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((moved / "round-4-crit.md").exists())
        self.assertEqual([n.split("-")[0] for n in self.role_logs(parent)], ["crit", "gen"])
        self.assertEqual(self.role_logs(home), at_home)
        self.assertEqual((parent / "latest-gen.log").read_text(), "not a link\n")
        self.assertEqual(list((parent / "latest-crit.log").iterdir()), [])
        self.assertIn("latest-gen.log is not a link", result.stderr)
        self.assertIn("latest-crit.log is not a link", result.stderr)
        # The monitor hint names the log that was written, not the file left alone.
        # (The wrappers print the physical path; the temp root may be a link.)
        for name in self.role_logs(parent):
            self.assertIn(f"monitor: tail -F {parent.resolve() / name}\n", result.stderr)
        self.assertNotIn("monitor: tail -F " + str(parent.resolve() / "latest-"), result.stderr)

    def test_role_wrapper_run_alone_uses_the_team_directory(self):
        result = self.run_cli("ask-generator.sh", "standalone fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        home = self.workspace / ".debate-conductor/log/host-test"
        logs = self.role_logs(home)
        self.assertEqual([n.split("-")[0] for n in logs], ["gen"])
        self.assertEqual(os.readlink(home / "latest-gen.log"), logs[0])

    # ── Log directories are checked before anything is written (#373) ──

    def model_calls_since(self, before):
        return [c for c in self.recorded()[before:] if c != ["auth", "status", "--json"]]

    def ln_shim(self):
        """PATH whose `ln` records each call's arguments, then runs the real one.

        debate.sh takes its writer lock with `ln -s`, and its EXIT trap removes
        the lock again, so only a record of the call shows that a refused run
        never took it.
        """
        real = shutil.which("ln", path=self.env.get("PATH", os.defpath))
        self.assertIsNotNone(real, "no real ln on PATH")
        shim_dir = self.root / "ln shim"
        shim_dir.mkdir(exist_ok=True)
        record = self.root / "ln calls.jsonl"
        shim = shim_dir / "ln"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"with open({str(record)!r}, 'a') as f:\n"
            "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            f"os.execv({real!r}, [{real!r}] + sys.argv[1:])\n")
        shim.chmod(0o755)
        return f"{shim_dir}{os.pathsep}{self.env['PATH']}", record

    def lock_calls(self, record):
        calls = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        return [c for c in calls if c[:1] == ["-s"] and c[1:2] and c[1].startswith("host=")]

    def tree_state(self, top):
        return {str(p.relative_to(top)): self.entry_state(p) for p in sorted(Path(top).rglob("*"))}

    def resumable_debate(self, parent_name):
        """A finished two-round debate, moved into a new directory of the root."""
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        parent = self.root / parent_name
        parent.mkdir()
        moved = parent / self.latest_debate().name
        self.latest_debate().rename(moved)
        return parent, moved

    def assert_continue_refused(self, path, watched, message):
        env_path, record = self.ln_shim()
        before_tree = self.tree_state(watched)
        calls_before = len(self.recorded())
        result = self.run_cli("debate.sh", "--continue-from", str(path), "-n", "2", "fixture topic",
                              PATH=env_path)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(self.lock_calls(record), [])
        self.assertEqual(self.tree_state(watched), before_tree)
        self.assertEqual(self.model_calls_since(calls_before), [])

    def test_role_wrapper_refuses_an_unsafe_log_directory(self):
        home = self.workspace / ".debate-conductor/log/host-test"
        shared = self.root / "shared"
        for label, setup, env, team, message in (
            ("team dir 0777", lambda: (home.mkdir(parents=True), home.chmod(0o777)), {}, home,
             "unsafe team log directory"),
            ("ancestor 0777", lambda: (shared.mkdir(), shared.chmod(0o777)),
             {"DEBATE_LOG_DIR": str(shared / "log")}, shared / "log/host-test", "unsafe log ancestor"),
            # Only the path debate.sh checked and names as checked skips the
            # check; another one, or one named without the mark, does not.
            ("DEBATE_ROLE_LOG_DIR alone", lambda: None,
             {"DEBATE_ROLE_LOG_DIR": str(home)}, home, "unsafe team log directory"),
            ("DEBATE_ROLE_LOG_DIR, another path checked", lambda: None,
             {"DEBATE_ROLE_LOG_DIR": str(home), "DEBATE_ROLE_LOG_DIR_CHECKED": str(self.root)},
             home, "unsafe team log directory"),
        ):
            setup()
            for role, script in self.ROLE_WRAPPERS:
                with self.subTest(case=label, role=role):
                    calls_before = len(self.recorded())
                    result = self.run_cli(script, "standalone fixture", **env)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(message, result.stderr)
                    if team.exists():
                        self.assertEqual(self.role_logs(team), [])
                        self.assertFalse((team / f"latest-{role}.log").is_symlink())
                    self.assertEqual(self.model_calls_since(calls_before), [])

    def test_role_wrapper_skips_the_check_debate_sh_already_made(self):
        # debate.sh names the directory it checked; the wrapper takes its word
        # for that one path. Shown on a directory the check would refuse.
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        home.chmod(0o777)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                result = self.run_cli(script, "standalone fixture", DEBATE_ROLE_LOG_DIR=str(home),
                                      DEBATE_ROLE_LOG_DIR_CHECKED=str(home))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("unsafe", result.stderr)
                self.assertEqual(len([n for n in self.role_logs(home) if n.startswith(role)]), 1)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"),
                         "needs Linux and setfacl")
    def test_fresh_debate_directory_is_private_under_a_default_acl(self):
        # A default ACL replaces the umask: without an explicit mode the new
        # debate directory came out 0777.
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        subprocess.run(["setfacl", "-d", "-m", "g::rwx,o::rwx", str(home)], check=True)
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        debates = [p for p in home.iterdir() if p.name.startswith("debate-") and not p.is_symlink()]
        self.assertEqual(len(debates), 1, debates)
        self.assertEqual(os.lstat(debates[0]).st_mode & 0o777, 0o700)
        # The same ACL makes the first role log readable by others: refused
        # there, before any model runs.
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn("role log is not a new private file", result.stderr)
        self.assertEqual(self.model_calls_since(0), [])

    def test_fresh_debate_directory_that_is_not_private_is_refused(self):
        # Whatever made the new directory wider than asked, it is refused
        # before the lock: a mkdir shim widens the one made with -m 700.
        real = shutil.which("mkdir", path=self.env.get("PATH", os.defpath))
        shim_dir = self.root / "mkdir shim"
        shim_dir.mkdir()
        shim = shim_dir / "mkdir"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import os, subprocess, sys\n"
            f"rc = subprocess.call([{real!r}] + sys.argv[1:])\n"
            "if rc == 0 and sys.argv[1:3] == ['-m', '700']:\n"
            "    os.chmod(sys.argv[-1], 0o770)\n"
            "sys.exit(rc)\n")
        shim.chmod(0o755)
        env_path, record = self.ln_shim()
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              PATH=f"{shim_dir}{os.pathsep}{env_path}")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("new debate directory is not private to its owner", result.stderr)
        self.assertEqual(self.lock_calls(record), [])
        self.assertEqual(self.model_calls_since(0), [])

    def test_fresh_debate_refuses_an_unsafe_log_root(self):
        shared = self.root / "shared"
        shared.mkdir()
        shared.chmod(0o777)
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", DEBATE_LOG_DIR=str(shared / "log"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unsafe log ancestor", result.stderr)
        self.assertEqual(list(shared.iterdir()), [])
        self.assertEqual(self.model_calls_since(0), [])

    def test_fresh_debate_directory_is_private(self):
        receipt = self.root / "private-receipt.json"
        old_umask = os.umask(0o022)
        try:
            result = self.run_cli("debate.sh", "-n", "2", "fixture topic", DEBATE_RECEIPT=str(receipt))
        finally:
            os.umask(old_umask)
        self.assertEqual(result.returncode, 0, result.stderr)
        debate_dir = Path(json.loads(receipt.read_text())["debate_dir"])
        self.assertEqual(os.lstat(debate_dir).st_mode & 0o777, 0o700)

    def test_continue_refuses_an_unsafe_parent_or_debate_directory(self):
        parent, moved = self.resumable_debate("open parent")
        parent.chmod(0o777)
        self.assert_continue_refused(moved, parent, "unsafe log ancestor")
        parent.chmod(0o755)
        moved.chmod(0o775)
        self.assert_continue_refused(moved, parent, "unsafe team log directory")
        moved.chmod(0o700)
        # Sticky: the debate directory's ancestor walk accepts it, so only the
        # parent's own check (it receives the role logs) refuses it.
        parent.chmod(0o1777)
        self.assert_continue_refused(moved, parent, "unsafe team log directory")
        # And the same debate continues once the parent is private again.
        parent.chmod(0o755)
        result = self.run_cli("debate.sh", "--continue-from", str(moved), "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_continue_checks_the_path_as_given(self):
        parent, moved = self.resumable_debate("debates")
        # Through a link that sits in a directory anybody may write.
        open_dir = self.root / "open"
        open_dir.mkdir()
        open_dir.chmod(0o777)
        os.symlink(moved, open_dir / "link")
        self.assert_continue_refused(open_dir / "link", parent, "unsafe log ancestor")
        # A name ending in a newline is not continued as the sibling it would
        # read as once the newline is cut.
        twin = parent / (moved.name + "\n")
        shutil.copytree(moved, twin, symlinks=True)
        self.assert_continue_refused(twin, parent, "name ends in a newline")

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS ACLs")
    def test_log_directory_with_an_inheritable_acl_entry_is_refused(self):
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        subprocess.run(["/bin/chmod", "+a", "everyone allow read,file_inherit", str(home)], check=True)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                result = self.run_cli(script, "standalone fixture")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unsafe log ACL", result.stderr)
                self.assertEqual(self.role_logs(home), [])
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("unsafe log ACL", result.stderr)
        self.assertEqual(sorted(p.name for p in home.iterdir()), [])
        self.assertEqual(self.model_calls_since(0), [])

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"),
                         "needs Linux and setfacl")
    def test_log_directory_with_a_named_write_acl_entry_is_refused(self):
        # A named entry is capped by the ACL mask, which the group bits show.
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        subprocess.run(["setfacl", "-m", "u:nobody:rwx", str(home)], check=True)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                result = self.run_cli(script, "standalone fixture")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unsafe team log directory", result.stderr)
                self.assertEqual(self.role_logs(home), [])

    # ── Role logs are new private files, written through one descriptor (#271) ──

    ROLE_WRAPPERS = (("gen", "ask-generator.sh"), ("crit", "ask-critic.sh"))
    ROLE_STAMP = "20261204-120000"

    def run_role_wrapper(self, script, plant=None, path=None, timeout=20, args=(), **extra_env):
        """Run a role wrapper alone, with the role log's name known in advance.

        The date shim freezes the stamp; the child learns its own pid before
        exec, and `env` and bash keep it, so `<role>-<stamp>-<pid>.log` is the
        wrapper's name. `plant(name)` puts an entry there first. Returns the
        result, or None when the wrapper was still running at the timeout.
        """
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True, exist_ok=True)
        role = "gen" if script == "ask-generator.sh" else "crit"

        def before_exec():
            if plant is not None:
                plant(home / f"{role}-{self.ROLE_STAMP}-{os.getpid()}.log")

        if path is None:
            if not hasattr(self, "_role_path"):
                self._role_path = self.date_shim(self.ROLE_STAMP)
            path = self._role_path
        env = self.env | {"PATH": path} | extra_env
        with subprocess.Popen(
                [str(self.plugin / "lib" / script), *args, "fixture"], cwd=self.workspace, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, preexec_fn=before_exec, start_new_session=True) as proc:
            name = home / f"{role}-{self.ROLE_STAMP}-{proc.pid}.log"
            try:
                out, err = process_group.communicate(proc, timeout=timeout)
            except subprocess.TimeoutExpired:
                return name, None
        return name, subprocess.CompletedProcess(proc.args, proc.returncode, out, err)

    def entry_state(self, path):
        """What is at PATH, read without opening anything but a regular file."""
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return None
        state = (oct(st.st_mode), st.st_ino, st.st_nlink)
        if Path(path).is_symlink():
            return state + (os.readlink(path),)
        if os.path.isfile(path):
            return state + (Path(path).read_bytes(),)
        return state

    def test_role_log_name_is_predicted_for_the_collision_tests(self):
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                name, result = self.run_role_wrapper(script)
                self.assertIsNotNone(result)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(name.is_file() and not name.is_symlink(), name)
                self.assertEqual(os.readlink(name.parent / f"latest-{role}.log"), name.name)

    def test_existing_entry_at_the_role_log_name_is_refused_and_left_alone(self):
        outside = self.root / "outside"
        outside.mkdir()

        def regular(name):
            name.write_text("somebody's log\n")

        def empty(name):
            name.touch(mode=0o600)

        def link_to_file(name):
            (outside / f"target-{name.name}").write_text("outside file\n")
            os.symlink(outside / f"target-{name.name}", name)

        def dangling(name):
            os.symlink(outside / f"missing-{name.name}", name)

        def directory(name):
            name.mkdir()

        def fifo(name):
            os.mkfifo(name)

        path = None
        for kind, plant in (("regular", regular), ("empty", empty), ("link", link_to_file),
                            ("dangling", dangling), ("directory", directory), ("fifo", fifo)):
            for role, script in self.ROLE_WRAPPERS:
                with self.subTest(kind=kind, role=role):
                    home = self.workspace / ".debate-conductor/log/host-test"
                    home.mkdir(parents=True, exist_ok=True)
                    latest = home / f"latest-{role}.log"
                    if latest.is_symlink():
                        latest.unlink()
                    os.symlink("earlier.log", latest)
                    calls_before = len(self.recorded())
                    # The entry is planted in the child, so its state comes back in a file.
                    record = self.root / f"planted {kind} {role}"

                    def plant_and_record(name, plant=plant, record=record):
                        plant(name)
                        record.write_bytes(pickle.dumps((
                            self.entry_state(name),
                            {p.name: self.entry_state(p) for p in outside.iterdir()})))

                    name, result = self.run_role_wrapper(script, plant_and_record, path, timeout=10)
                    self.assertIsNotNone(result, f"{script} hung on a planted {kind}")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    # The wrappers print the physical path; the temp root may be a link.
                    self.assertIn(f"role log path already exists: {name.parent.resolve() / name.name}\n",
                                  result.stderr)
                    entry_before, outside_before = pickle.loads(record.read_bytes())
                    self.assertEqual(self.entry_state(name), entry_before)
                    self.assertEqual({p.name: self.entry_state(p) for p in outside.iterdir()},
                                     outside_before)
                    self.assertEqual(os.readlink(latest), "earlier.log")
                    self.assertEqual(
                        [c for c in self.recorded()[calls_before:] if c != ["auth", "status", "--json"]],
                        [])

    def test_role_log_open_refuses_what_appears_after_the_check(self):
        # The open step alone, as if an entry appeared after the pathname check:
        # noclobber refuses it, and a dangling link's target is not created.
        cases = self.root / "open cases"
        cases.mkdir()
        empty = cases / "empty.log"
        empty.touch(mode=0o600)
        dangling = cases / "dangling.log"
        os.symlink(cases / "would-be-created", dangling)
        for entry in (empty, dangling):
            with self.subTest(entry=entry.name):
                before = self.entry_state(entry)
                result = process_group.run(
                    ["bash", "-c", '. "$1"; set -euo pipefail; _debate_create_role_log "$2"; echo created',
                     "_", str(self.plugin / "lib/answer.sh"), str(entry)],
                    env=self.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("created", result.stdout)
                self.assertEqual(self.entry_state(entry), before)
                self.assertFalse((cases / "would-be-created").exists())
        fresh = cases / "fresh.log"
        result = process_group.run(
            ["bash", "-c", '. "$1"; set -euo pipefail; _debate_create_role_log "$2"; echo created',
             "_", str(self.plugin / "lib/answer.sh"), str(fresh)],
            env=self.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout), (0, "created\n"), result.stderr)
        self.assertEqual(os.lstat(fresh).st_mode & 0o777, 0o600)

    def test_model_gets_no_descriptor_on_the_role_log(self):
        # Both dispatch paths: the wrapper's own resolution, and the command
        # value debate.sh's preflight checked (--checked-cli).
        for (role, script), args in [(w, a) for w in self.ROLE_WRAPPERS
                                     for a in ((), ("--checked-cli", str(self.stub)))]:
            with self.subTest(role=role, args=args[:1]):
                held = self.root / f"fd8 {role} {len(args)}"
                name, result = self.run_role_wrapper(script, args=args, STUB_FD8=str(held))
                self.assertIsNotNone(result)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(name.is_file(), name)
                # One line per stub call: the answer call, and an auth probe if any.
                self.assertIn("closed", held.read_text().splitlines())
                self.assertNotIn("open", held.read_text().splitlines())

    def test_role_log_open_restores_the_callers_umask_and_noclobber(self):
        # After a creation and after a refusal alike, the caller's shell keeps
        # the umask and the noclobber setting it had, whichever that was.
        cases = self.root / "restore cases"
        cases.mkdir()
        (cases / "taken.log").write_text("taken\n")
        script = (
            '. "$1"; umask 022; set "$2"\n'
            'state() { case $- in *C*) c=on ;; *) c=off ;; esac; echo "$1 umask=$(umask) noclobber=$c"; }\n'
            'state before\n'
            'if _debate_create_role_log "$3"; then state created; fi\n'
            'if ! _debate_create_role_log "$4" 2>/dev/null; then state refused; fi\n')
        for flag, setting in (("-C", "on"), ("+C", "off")):
            with self.subTest(noclobber=setting):
                new = cases / f"new-{setting}.log"
                result = process_group.run(
                    ["bash", "-c", script, "_", str(self.plugin / "lib/answer.sh"), flag,
                     str(new), str(cases / "taken.log")],
                    env=self.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), [
                    f"{step} umask=0022 noclobber={setting}" for step in ("before", "created", "refused")])
                self.assertEqual(os.lstat(new).st_mode & 0o777, 0o600)
                self.assertEqual((cases / "taken.log").read_text(), "taken\n")

    def test_role_log_check_accepts_only_a_new_file(self):
        # The descriptor check alone, on fd 8 opened for reading: an empty file
        # of the caller's with one link, that the caller can write and nobody
        # else can open, passes; content, a second link, no owner write or any
        # group or other bit (a directory's default ACL) does not.
        cases = self.root / "check cases"
        cases.mkdir()

        def made(name, mode, text="", links=1):
            path = cases / name
            path.write_text(text)
            path.chmod(mode)
            for n in range(1, links):
                os.link(path, cases / f"{name}.link{n}")
            return path

        expected = {
            made("new.log", 0o600): 0,
            made("read-only.log", 0o400): 0 if os.geteuid() == 0 else 1,
            made("group-readable.log", 0o640): 1,
            made("other-writable.log", 0o602): 1,
            made("not-empty.log", 0o600, "x"): 1,
            made("hard-linked.log", 0o600, links=2): 1,
        }
        for path, rc in expected.items():
            with self.subTest(entry=path.name):
                result = process_group.run(
                    ["bash", "-c", '. "$1"; exec 8<"$2"; _debate_role_log_fd_is_new "$2"',
                     "_", str(self.plugin / "lib/answer.sh"), str(path)],
                    env=self.env, stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, rc, result.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl"),
                         "needs Linux and setfacl")
    def test_role_log_in_a_directory_with_a_default_acl_is_refused(self):
        # A default ACL replaces the umask when a file is created, and changes no
        # mode bit of the directory: the log comes out group-readable, and the
        # descriptor check refuses it before the link moves or the model runs.
        # The empty file stays, as dev-trio's refused log does.
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        subprocess.run(["setfacl", "-d", "-m", "g::r-x,o::---", str(home)], check=True)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                latest = home / f"latest-{role}.log"
                os.symlink("earlier.log", latest)
                calls_before = len(self.recorded())
                name, result = self.run_role_wrapper(script)
                self.assertIsNotNone(result)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"role log is not a new private file: {name.parent.resolve() / name.name}\n",
                              result.stderr)
                self.assertEqual(os.lstat(name).st_mode & 0o777, 0o640)
                self.assertEqual(os.lstat(name).st_size, 0)
                self.assertEqual(os.readlink(latest), "earlier.log")
                self.assertEqual(self.model_calls_since(calls_before), [])

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("setfacl")
                         and os.geteuid() != 0, "needs Linux, setfacl and a non-root user")
    def test_role_log_the_caller_cannot_write_is_refused_before_the_link_moves(self):
        # A default ACL without owner write: the creating open succeeds, but a
        # write through /dev/fd/8 opens the file again and would fail. The check
        # refuses it first, so the link and the model are left alone.
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True)
        subprocess.run(["setfacl", "-d", "-m", "u::r--,g::---,o::---", str(home)], check=True)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                latest = home / f"latest-{role}.log"
                os.symlink("earlier.log", latest)
                calls_before = len(self.recorded())
                name, result = self.run_role_wrapper(script)
                self.assertIsNotNone(result)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"role log was created but its owner cannot write it (a default ACL on the "
                              f"directory?): {name.parent.resolve() / name.name}\n", result.stderr)
                self.assertEqual(os.readlink(latest), "earlier.log")
                self.assertEqual(os.lstat(name).st_size, 0)
                self.assertEqual(
                    [c for c in self.recorded()[calls_before:] if c != ["auth", "status", "--json"]], [])

    def test_role_log_is_private_and_written_through_its_descriptor(self):
        # A tee shim moves the role log aside and puts a file at its name before
        # the answer is written: the answer and the END line still reach the
        # file the wrapper created, and the replacement stays as it was.
        real_tee = shutil.which("tee", path=self.env.get("PATH", os.defpath))
        self.assertIsNotNone(real_tee)
        shim_dir = self.root / "tee shim"
        shim_dir.mkdir()
        shim = shim_dir / "tee"
        home = self.workspace / ".debate-conductor/log/host-test"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys\n"
            f"home = pathlib.Path({str(home)!r})\n"
            "if sys.argv[1:2] == ['-a']:\n"
            "    for log in home.glob('*-*.log'):\n"
            "        if (not log.is_symlink() and not log.name.startswith('moved-')\n"
            "                and log.read_text() != 'replacement\\n'):\n"
            "            log.rename(home / ('moved-' + log.name))\n"
            "            log.write_text('replacement\\n')\n"
            f"os.execv({real_tee!r}, [{real_tee!r}] + sys.argv[1:])\n")
        shim.chmod(0o755)
        self._role_path = self.date_shim(self.ROLE_STAMP)
        path = f"{shim_dir}{os.pathsep}{self._role_path}"
        old_umask = os.umask(0o022)
        try:
            for role, script in self.ROLE_WRAPPERS:
                with self.subTest(role=role):
                    name, result = self.run_role_wrapper(script, path=path)
                    self.assertIsNotNone(result)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    moved = home / ("moved-" + name.name)
                    self.assertEqual(name.read_text(), "replacement\n")
                    self.assertEqual(os.lstat(moved).st_mode & 0o777, 0o600)
                    text = moved.read_text()
                    header = f"=== {script} @ {self.ROLE_STAMP}-"
                    self.assertTrue(text.startswith(header), text)
                    self.assertLess(text.index("=== RESPONSE ==="), text.index("Verdict: STRENGTHEN"))
                    self.assertTrue(text.endswith("\n=== END (rc=0) ===\n"), text)
        finally:
            os.umask(old_umask)

    # ── The DEBATE_RAW_LOG raw log is created like the role log (#374) ──────

    RAW_ANSWER = "raw answer line\n"


    def raw_model(self, command=None):
        """Register a stdout-only model; return the wrapper arguments that select it."""
        self.config.write_text(json.dumps({"models": {"raw-stdout": {
            "command": str(command or self.stub), "args": ["{prompt}"]}}, "roles": {}}))
        return ("--model", "raw-stdout")


    def clear_role_home(self):
        home = self.workspace / ".debate-conductor/log/host-test"
        home.mkdir(parents=True, exist_ok=True)
        for entry in home.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        return home


    def test_existing_entry_at_the_raw_log_name_is_refused_and_left_alone(self):
        outside = self.root / "raw outside"
        outside.mkdir()
        args = self.raw_model()


        def regular(name):
            name.write_text("somebody's raw log\n")


        def empty(name):
            name.touch(mode=0o600)


        def link_to_file(name):
            (outside / f"target-{name.name}").write_text("outside file\n")
            os.symlink(outside / f"target-{name.name}", name)


        def dangling(name):
            os.symlink(outside / f"missing-{name.name}", name)


        def directory(name):
            name.mkdir()


        def fifo(name):
            os.mkfifo(name)

        path = None
        for kind, plant in (("regular", regular), ("empty", empty), ("link", link_to_file),
                            ("dangling", dangling), ("directory", directory), ("fifo", fifo)):
            for role, script in self.ROLE_WRAPPERS:
                with self.subTest(kind=kind, role=role):
                    home = self.clear_role_home()
                    calls_before = len(self.recorded())
                    record = self.root / f"planted raw {kind} {role}"


                    def plant_and_record(name, plant=plant, record=record):
                        raw = name.with_suffix(".raw.log")
                        plant(raw)
                        record.write_bytes(pickle.dumps((
                            self.entry_state(raw),
                            {p.name: self.entry_state(p) for p in outside.iterdir()})))

                    name, result = self.run_role_wrapper(
                        script, plant_and_record, path, timeout=10, args=args, DEBATE_RAW_LOG="1")
                    path = self._role_path
                    self.assertIsNotNone(result, f"{script} hung on a planted raw {kind}")
                    self.assertEqual(result.returncode, 6, result.stderr)
                    self.assertEqual(result.stdout, "")
                    raw = name.with_suffix(".raw.log")
                    physical = name.parent.resolve() / raw.name
                    self.assertIn(f"debate: raw log path already exists: {physical}\n", result.stderr)
                    self.assertIn(f"debate-answer: cannot create raw log: {physical}\n", result.stderr)
                    entry_before, outside_before = pickle.loads(record.read_bytes())
                    self.assertEqual(self.entry_state(raw), entry_before)
                    self.assertEqual({p.name: self.entry_state(p) for p in outside.iterdir()},
                                     outside_before)
                    # The model never ran.
                    self.assertEqual(
                        [c for c in self.recorded()[calls_before:] if c != ["auth", "status", "--json"]],
                        [])
                    # The wrapper's own role log is created and closed as on any failure.
                    self.assertTrue(name.is_file() and not name.is_symlink(), name)
                    self.assertTrue(name.read_text().endswith("\n=== END (rc=6) ===\n"))
                    self.assertEqual(os.readlink(home / f"latest-{role}.log"), name.name)


    def test_raw_log_is_written_through_its_descriptor(self):
        # A tee shim, on the tee that writes the answer into the raw log, moves
        # the raw log aside and puts a file at its name: the answer still
        # reaches the file the answer side created, and the replacement stays.
        real_tee = shutil.which("tee", path=self.env.get("PATH", os.defpath))
        self.assertIsNotNone(real_tee)
        shim_dir = self.root / "raw tee shim"
        shim_dir.mkdir()
        shim = shim_dir / "tee"
        home = self.workspace / ".debate-conductor/log/host-test"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys\n"
            f"home = pathlib.Path({str(home)!r})\n"
            "args = sys.argv[1:]\n"
            "if len(args) == 2 and args[0] == '-a' and (\n"
            "        args[1] == '/dev/fd/9' or args[1].endswith('.raw.log')):\n"
            "    for log in home.glob('*.raw.log'):\n"
            "        if not log.is_symlink() and not log.name.startswith('moved-'):\n"
            "            log.rename(home / ('moved-' + log.name))\n"
            "            log.write_text('replacement\\n')\n"
            f"os.execv({real_tee!r}, [{real_tee!r}] + args)\n")
        shim.chmod(0o755)
        self._role_path = self.date_shim(self.ROLE_STAMP)
        path = f"{shim_dir}{os.pathsep}{self._role_path}"
        args = self.raw_model()
        old_umask = os.umask(0o022)
        try:
            for role, script in self.ROLE_WRAPPERS:
                with self.subTest(role=role):
                    self.clear_role_home()
                    name, result = self.run_role_wrapper(
                        script, path=path, args=args, DEBATE_RAW_LOG="1", STUB_RESPONSE=self.RAW_ANSWER)
                    self.assertIsNotNone(result)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    raw = name.with_suffix(".raw.log")
                    moved = home / ("moved-" + raw.name)
                    self.assertTrue(moved.is_file(), "the tee shim did not fire")
                    self.assertEqual(raw.read_text(), "replacement\n")
                    self.assertEqual(os.lstat(moved).st_mode & 0o777, 0o600)
                    self.assertIn(self.RAW_ANSWER, moved.read_text())
        finally:
            os.umask(old_umask)


    def test_raw_log_writes_never_overwrite_each_other(self):
        # A mutation guard rather than a test that fails on base, which already
        # appends: if fd 9 were not opened for append, on Linux tee's own
        # append-mode open of /dev/fd/9 would not move fd 9's offset, and E2
        # would overwrite the answer. The stub writes E2 only once E1 and the
        # answer are both in the raw log, so the expected text is exact; if
        # they never are, it exits 97 instead, and the status check says so.
        home = self.workspace / ".debate-conductor/log/host-test"
        stub = self.root / "ordering cli"
        stub.write_text(
            f"#!{sys.executable}\n"
            "import os, pathlib, sys, time\n"
            f"home = pathlib.Path({str(home)!r})\n"
            f"answer = {self.RAW_ANSWER!r}\n"
            "sys.stderr.write('E1\\n'); sys.stderr.flush()\n"
            "sys.stdout.write(answer); sys.stdout.flush()\n"
            "deadline = time.monotonic() + 10\n"
            "while time.monotonic() < deadline:\n"
            "    raws = [p for p in home.glob('*.raw.log') if not p.is_symlink()]\n"
            "    if raws and raws[0].read_text() == 'E1\\n' + answer:\n"
            "        break\n"
            "    time.sleep(.02)\n"
            "else:\n"
            "    sys.exit(97)\n"
            "sys.stderr.write('E2\\n'); sys.stderr.flush()\n")
        stub.chmod(0o755)
        args = self.raw_model(stub)
        for role, script in self.ROLE_WRAPPERS:
            with self.subTest(role=role):
                self.clear_role_home()
                name, result = self.run_role_wrapper(script, args=args, DEBATE_RAW_LOG="1")
                self.assertIsNotNone(result)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, self.RAW_ANSWER)
                self.assertEqual(name.with_suffix(".raw.log").read_text(),
                                 "E1\n" + self.RAW_ANSWER + "E2\n")

    def test_model_gets_no_raw_diagnostics_descriptor(self):
        # fd 9 is the raw log with DEBATE_RAW_LOG=1 and /dev/null without it; the
        # model gets its streams there but not fd 9 itself, on the native-capture
        # path (codex: final_args) and the stdout path (claude) alike.
        # The stub prints the answer on stdout with a newline, and writes it to the
        # final-answer file as it is; the native path answers with that file.
        for role, script in self.ROLE_WRAPPERS:
            for model, answer in (("codex", VERDICT), ("claude", VERDICT + "\n")):
                for raw in (None, "1"):
                    with self.subTest(role=role, model=model, raw_log=raw):
                        self.clear_role_home()
                        held = self.root / f"fd9 {role} {model} {raw}"
                        extra = {"STUB_FD9": str(held)}
                        if raw is not None:
                            extra["DEBATE_RAW_LOG"] = raw
                        name, result = self.run_role_wrapper(
                            script, args=("--model", model), **extra)
                        self.assertIsNotNone(result)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout, answer)
                        self.assertEqual(name.with_suffix(".raw.log").is_file(), raw == "1")
                        # One line per stub call: the answer call, and an auth probe if any.
                        self.assertIn("closed", held.read_text().splitlines())
                        self.assertNotIn("open", held.read_text().splitlines())

    def test_continue_one_generator_round_skips_unscheduled_critic_preflight(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic", CRITIC_CLI="/missing/unused-critic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-3-gen.md").exists())
        self.assertFalse((first_dir / "round-4-crit.md").exists())
        self.assertNotIn(["auth", "status", "--json"], self.recorded())

    def test_continue_metadata_beats_global_config_binding(self):
        result = self.run_cli("debate.sh", "-n", "2", "--primary-crit", "claude",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        if self.calls.exists():
            self.calls.unlink()

        self.config.write_text('{"roles":{"debate-conductor.critic":"codex"}}')
        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("crit claude", (first_dir / "round-4-crit.md").read_text())
        self.assertGreaterEqual(self.recorded().count(["auth", "status", "--json"]), 2)
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["critic"], "claude")
        self.assertEqual(metadata["sources"]["generator"], "current-resolution")
        self.assertEqual(metadata["sources"]["critic"], "invocation")

    def generator_prompts(self):
        return [call[-1] for call in self.recorded()
                if call[:4] == ["--input-format", "text", "--output-format", "text"]
                and call[-2] == "<stdin>"]

    def test_continue_retries_failed_first_round_with_saved_context(self):
        context = self.root / "context.md"
        context.write_text("SAVED-CONTEXT-MARKER\n")
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", str(context), STUB_RC="9")
        self.assertEqual(result.returncode, 9, result.stderr)
        first_dir = self.latest_debate()
        self.assertEqual(list(first_dir.glob(".round-*.done")), [])
        saved = first_dir / "context.md"
        self.assertEqual(saved.read_text(), "SAVED-CONTEXT-MARKER\n")
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("resuming from round 1", result.stderr)
        self.assertEqual(self.latest_debate(), first_dir)
        self.assertEqual(list(first_dir.glob(".round-*.done")), [])
        self.assertEqual([r["round"] for r in self.index_records(first_dir)
                          if r["t"] == "end" and r["rc"] == 0], [1, 2])
        prompts = self.generator_prompts()
        self.assertEqual(len(prompts), 1)
        self.assertIn("SAVED-CONTEXT-MARKER", prompts[0])

    def test_continue_context_argument_replaces_saved_context(self):
        context = self.root / "context.md"
        context.write_text("SAVED-CONTEXT-MARKER\n")
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", str(context), STUB_RC="9")
        self.assertEqual(result.returncode, 9, result.stderr)
        first_dir = self.latest_debate()
        self.calls.unlink()

        replacement = self.root / "replacement.md"
        replacement.write_text("REPLACEMENT-CONTEXT-MARKER\n")
        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                              "fixture topic", str(replacement))
        self.assertEqual(result.returncode, 0, result.stderr)
        prompts = self.generator_prompts()
        self.assertEqual(len(prompts), 1)
        self.assertIn("REPLACEMENT-CONTEXT-MARKER", prompts[0])
        self.assertNotIn("SAVED-CONTEXT-MARKER", prompts[0])
        self.assertEqual((first_dir / "context.md").read_text(), "REPLACEMENT-CONTEXT-MARKER\n")

    def test_continue_refuses_invalid_saved_context_before_changing_state(self):
        context = self.root / "context.md"
        context.write_text("SAVED-CONTEXT-MARKER\n")
        link = self.workspace / ".debate-conductor/log/host-test/latest-debate"
        for kind in ("directory", "dangling-symlink"):
            for passed in ((), (str(context),)):
                with self.subTest(kind=kind, context_argument=bool(passed)):
                    result = self.run_cli("debate.sh", "-n", "2", "fixture topic", str(context), STUB_RC="9")
                    self.assertEqual(result.returncode, 9, result.stderr)
                    debate_dir = self.latest_debate()
                    saved = debate_dir / "context.md"
                    saved.unlink()
                    if kind == "directory":
                        saved.mkdir()
                    else:
                        saved.symlink_to(debate_dir / "missing.md")
                    link_target = os.readlink(link)
                    models = (debate_dir / "models.json").read_bytes()
                    if self.calls.exists():
                        self.calls.unlink()

                    result = self.run_cli("debate.sh", "--continue-from", str(debate_dir), "-n", "2",
                                          "fixture topic", *passed, DEBATE_CRITIC_MODEL="claude")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("context.md is not a regular file", result.stderr)
                    self.assertEqual(self.generator_prompts(), [])
                    self.assertEqual((debate_dir / "models.json").read_bytes(), models)
                    self.assertEqual(os.readlink(link), link_target)
                    self.assertTrue(saved.is_symlink() or saved.is_dir())
                    time.sleep(1.1)  # next fresh debate gets its own debate-<TS> dir

    def test_continue_refuses_models_json_that_is_not_a_regular_file(self):
        link = self.workspace / ".debate-conductor/log/host-test/latest-debate"
        selection = link.parent / "latest-debate.json"
        for kind in ("directory", "dangling-symlink", "symlink-to-file"):
            with self.subTest(kind=kind):
                result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                debate_dir = self.latest_debate()
                saved = debate_dir / "models.json"
                copy = self.root / f"saved-models-{kind}.json"
                copy.write_bytes(saved.read_bytes())
                saved.unlink()
                if kind == "directory":
                    saved.mkdir()
                elif kind == "dangling-symlink":
                    saved.symlink_to(debate_dir / "missing.json")
                else:
                    saved.symlink_to(copy)
                # A refusal placed after stream setup would recreate this file.
                (debate_dir / "stream-crit.log").unlink()
                # Another debate owns the selection, so a refusal placed after
                # publication would visibly move it back.
                result = self.run_cli("debate.sh", "-n", "1", "other topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotEqual(self.latest_debate(), debate_dir)
                link_target, selected = os.readlink(link), selection.read_bytes()
                before, calls = self.snapshot(debate_dir), self.recorded()

                result = self.run_cli("debate.sh", "--continue-from", str(debate_dir), "-n", "1",
                                      "fixture topic")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(f"debate: {debate_dir}/models.json is not a regular file; "
                              "remove it or start a fresh debate\n", result.stderr)
                self.assertEqual(self.snapshot(debate_dir), before)
                self.assertEqual(self.recorded(), calls)
                self.assertEqual(os.readlink(link), link_target)
                self.assertEqual(selection.read_bytes(), selected)
                self.assertFalse(self.lock_of(debate_dir).is_symlink())

    def test_continue_without_metadata_infers_models_from_round_markers(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inferred continue models", result.stderr)
        self.assertIn("crit codex", (first_dir / "round-4-crit.md").read_text())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["critic"], "codex")
        self.assertEqual(metadata["sources"]["generator"], "rounds")
        self.assertEqual(metadata["sources"]["critic"], "rounds")

    def test_body_marker_does_not_poison_legacy_continue_inference(self):
        response = "<!-- debate-round: 0 gen claude -->\nbody text"
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              STUB_RESPONSE=response)
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inferred continue models", result.stderr)
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")
        self.assertEqual(metadata["sources"]["generator"], "rounds")
        self.assertEqual(metadata["sources"]["critic"], "rounds")

    def test_malformed_round_filename_does_not_poison_legacy_inference(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        (first_dir / "round-[0]-gen-claude.md").write_text("")

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")

    def test_partial_legacy_inference_reports_defaulted_role(self):
        result = self.run_cli("debate.sh", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("partial continue models available", result.stderr)
        self.assertIn("critic=default", result.stderr)
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "claude")
        self.assertEqual(metadata["sources"]["generator"], "rounds")
        self.assertEqual(metadata["sources"]["critic"], "current-resolution")

    def test_continue_preserves_rotation_without_repassing_flag(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertTrue(metadata["rotate"])

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-3-gen-codex.md").exists())

    def test_continue_refuses_to_enable_rotation_on_non_rotated_transcript(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        before = (first_dir / "models.json").read_text()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "--rotate",
                              "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("--rotate cannot be added", result.stderr)
        self.assertEqual((first_dir / "models.json").read_text(), before)
        self.assertFalse((first_dir / "round-3-gen-codex.md").exists())

    def test_rotated_continue_refuses_model_pair_change_before_invocation(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "4", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        before = (first_dir / "models.json").read_text()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir),
                              "--primary-crit", "claude", "-n", "1", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot change model pair", result.stderr)
        self.assertEqual((first_dir / "models.json").read_text(), before)
        self.assertEqual(self.recorded(), [])
        self.assertFalse((first_dir / "round-5-gen-agy.md").exists())

    def test_unknown_continue_model_does_not_change_existing_debate(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        before = (first_dir / "models.json").read_text()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir),
                              "--primary-gen", "typo", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.latest_debate(), first_dir)
        self.assertEqual((first_dir / "models.json").read_text(), before)
        self.assertEqual(self.recorded(), [])

    def test_legacy_rotated_continue_infers_original_model_pair(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "4", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-5-gen-agy.md").exists())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")
        self.assertTrue(metadata["rotate"])

    def test_legacy_one_round_rotated_continue_infers_rotation(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("partial continue models available", result.stderr)
        self.assertIn("critic=default", result.stderr)
        self.assertTrue((first_dir / "round-2-crit-codex.md").exists())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")
        self.assertTrue(metadata["rotate"])

    def test_legacy_rotated_continue_infers_missing_marker_from_filename(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        (first_dir / "round-2-crit-codex.md").write_text("")

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-2-crit-codex.md").exists())
        self.assertFalse((first_dir / "round-2-crit-claude.md").exists())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")
        self.assertTrue(metadata["rotate"])

    def test_legacy_rotated_continue_merges_marker_and_filename_candidates(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "4", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        for round_file in ("round-1-gen-agy.md", "round-2-crit-codex.md"):
            path = first_dir / round_file
            lines = path.read_text().splitlines()
            path.write_text("\n".join(lines[1:]) + "\n")

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-5-gen-agy.md").exists())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "codex")
        self.assertTrue(metadata["rotate"])

    def test_legacy_one_round_rotated_continue_rejects_known_model_change(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        (first_dir / "models.json").unlink()
        if self.calls.exists():
            self.calls.unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir),
                              "--primary-gen", "codex", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot change model pair", result.stderr)
        self.assertFalse((first_dir / "models.json").exists())
        self.assertEqual(self.recorded(), [])
        self.assertFalse((first_dir / "round-2-crit-agy.md").exists())
        self.assertFalse((first_dir / "round-3-gen-agy.md").exists())

    def test_malformed_saved_rotation_falls_back_to_round_filenames(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        metadata = json.loads((first_dir / "models.json").read_text())
        metadata["rotate"] = "yes"
        (first_dir / "models.json").write_text(json.dumps(metadata))

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((first_dir / "round-3-gen-codex.md").exists())
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertTrue(metadata["rotate"])

    def test_malformed_round_filenames_do_not_prove_rotation(self):
        for name, make_dir in (
            ("round-2-gen-agy.md", True),
            ("round-0-gen-agy.md", False),
            ("round-2-backup-crit-agy.md", False),
            ("round-2-crit-.md", False),
        ):
            with self.subTest(name=name):
                result = self.run_cli("debate.sh", "-n", "1", "fixture topic")
                self.assertEqual(result.returncode, 0, result.stderr)
                first_dir = self.latest_debate()
                metadata = json.loads((first_dir / "models.json").read_text())
                metadata["rotate"] = "unknown"
                (first_dir / "models.json").write_text(json.dumps(metadata))
                candidate = first_dir / name
                if make_dir:
                    candidate.mkdir()
                else:
                    candidate.touch()
                result = self.run_cli(
                    "debate.sh", "--continue-from", str(first_dir), "-n", "1", "fixture topic"
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("no rotated round file shows it was on", result.stderr)

    def test_only_a_round_file_this_script_writes_proves_rotation(self):
        nocasematch = self.root / "nocasematch.sh"
        nocasematch.write_text("shopt -s nocasematch\n")
        result = self.run_cli("debate.sh", "-n", "1", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        metadata = json.loads((first_dir / "models.json").read_text())
        metadata["rotate"] = "unknown"
        (first_dir / "models.json").write_text(json.dumps(metadata))
        original = self.root / "original"
        shutil.copytree(first_dir, original, symlinks=True)
        target = self.root / "answer.md"
        target.write_text("answer\n")
        refusal = "no rotated round file shows it was on"
        for name, link, env, proves in (
            ("round-2-gen-agy.md", True, {}, False),
            ("round-000-gen-agy.md", False, {}, False),
            ("round-2x-gen-agy.md", False, {}, False),
            ("round-2-GEN-backup-crit-agy.md", False, {"BASH_ENV": str(nocasematch)}, False),
            ("round-002-crit-kimi-code.md", False, {}, True),
        ):
            with self.subTest(name=name):
                # An accepted run saves its rotation and leaves a round file, so each
                # case starts from the original debate.
                shutil.rmtree(first_dir)
                shutil.copytree(original, first_dir, symlinks=True)
                candidate = first_dir / name
                if link:
                    candidate.symlink_to(target)
                else:
                    candidate.write_text("answer\n")
                result = self.run_cli("debate.sh", "--continue-from", str(first_dir),
                                      "-n", "1", "fixture topic", **env)
                if proves:
                    # Rotation is on, so the run looks for round 1 under a rotated name.
                    self.assertNotIn(refusal, result.stderr)
                    self.assertIn("round-1-gen-agy.md", result.stderr)
                else:
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(refusal, result.stderr)

    def test_non_string_saved_model_falls_back_to_round_marker(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        metadata = json.loads((first_dir / "models.json").read_text())
        metadata["generator"] = None
        (first_dir / "models.json").write_text(json.dumps(metadata))

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "1",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        metadata = json.loads((first_dir / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")


    # ── One writer per debate (#45) ─────────────────────────────────────────

    def date_shim(self, stamp):
        """PATH entry whose `date` freezes +%Y%m%d-%H%M%S and delegates the rest."""
        real = shutil.which("date", path=self.env.get("PATH", os.defpath))
        self.assertIsNotNone(real, "no real date on PATH")
        shim_dir = self.root / f"date shim {stamp}"
        shim_dir.mkdir()
        shim = shim_dir / "date"
        shim.write_text(
            f"#!{sys.executable}\n"
            "import os, sys\n"
            f"if sys.argv[1:] == ['+%Y%m%d-%H%M%S']:\n"
            f"    print({stamp!r})\n"
            "    sys.exit(0)\n"
            f"os.execv({real!r}, [{real!r}] + sys.argv[1:])\n"
        )
        shim.chmod(0o755)
        return f"{shim_dir}{os.pathsep}{self.env['PATH']}"

    def blocking_stub(self, ready, release):
        """A recording CLI that reports readiness, then waits to be released."""
        stub = self.root / f"blocking cli {ready.name}"
        stub.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys, time\n"
            "args = sys.argv[1:]\n"
            # claude and codex read the prompt from stdin (#102); it is
            # recorded after a '<stdin>' marker. run_cli gives the wrappers an
            # empty, closed stdin, so an argv model reads nothing here.
            "data = '' if sys.stdin.isatty() else sys.stdin.read()\n"
            "if data:\n"
            "    args = args + ['<stdin>', data]\n"
            "with open(os.environ['STUB_CALLS'], 'a') as f:\n"
            "    f.write(json.dumps(args)+'\\n')\n"
            "if args == ['auth','status','--json']:\n"
            "    print(os.environ['STUB_AUTH'])\n"
            "    sys.exit(0)\n"
            f"open({str(ready)!r}, 'w').close()\n"
            "deadline = time.time() + 30\n"
            f"while not os.path.exists({str(release)!r}):\n"
            "    if time.time() > deadline:\n"
            "        sys.exit(7)\n"
            "    time.sleep(0.02)\n"
            "if '--output-last-message' in args:\n"
            "    with open(args[args.index('--output-last-message') + 1], 'w') as f:\n"
            "        f.write(os.environ['STUB_RESPONSE'])\n"
            "print(os.environ['STUB_RESPONSE'])\n"
        )
        stub.chmod(0o755)
        return stub

    def start_blocked_debate(self, *args, new_session=False, **env):
        """Launch debate.sh whose first round blocks; return (proc, ready, release).

        new_session puts the run in its own process group, so a test that kills
        it can kill the group: the model stub, the filter and the tees are
        children of debate.sh and survive a signal aimed at the parent alone.
        """
        ready = self.root / f"ready {len(list(self.root.glob('ready *')))}"
        release = self.root / f"release {ready.name[6:]}"
        stub = self.blocking_stub(ready, release)
        proc = subprocess.Popen(
            [str(self.plugin / "bin" / "debate.sh"), *args],
            cwd=self.workspace, text=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=new_session,
            env=self.env | dict(CLAUDE_CLI=str(stub), CODEX_CLI=str(stub),
                                AGY_CLI=str(stub)) | env,
        )
        self.addCleanup(self.reap, proc, release)
        if new_session:
            # Runs before reap: the stub and the tees die with the group even
            # when the run never got ready. exited() checks without reaping,
            # so the group can still be killed.
            self.addCleanup(process_group.kill, proc)
        deadline = time.monotonic() + 30
        while not ready.exists():
            gone = process_group.exited(proc) if new_session else proc.poll() is not None
            self.assertFalse(gone, "debate.sh exited before its first round")
            self.assertLess(time.monotonic(), deadline, "first round never started")
            time.sleep(0.02)
        return proc, ready, release

    def reap(self, proc, release):
        release.touch()
        if proc.poll() is None:
            proc.kill()
        proc.communicate(timeout=30)

    def lock_of(self, debate_dir):
        return Path(debate_dir) / ".lock"

    def snapshot(self, debate_dir):
        """Every byte under a debate dir, plus the lock's target."""
        return sorted(
            (str(f.relative_to(debate_dir)),
             os.readlink(f) if f.is_symlink() else (f.read_bytes() if f.is_file() else None))
            for f in debate_dir.rglob("*"))

    def await_text(self, path, needle, timeout=30):
        deadline = time.monotonic() + timeout
        while True:
            if path.exists() and needle in path.read_text():
                return
            self.assertLess(time.monotonic(), deadline, f"{needle!r} never reached {path}")
            time.sleep(0.02)

    def test_selection_publication_follows_runs_and_continues(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "A").returncode, 0)
        a = self.latest_debate()
        state = a.parent / "latest-debate.json"
        self.assertEqual(json.loads(state.read_text())["sequence"], 1)
        self.assertEqual(self.run_cli("debate.sh", "--continue-from", str(a), "-n", "1", "A").returncode, 0)
        self.assertEqual(json.loads(state.read_text())["sequence"], 1)
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "B").returncode, 0)
        self.assertEqual(json.loads(state.read_text())["sequence"], 2)
        self.assertEqual(self.run_cli("debate.sh", "--continue-from", str(a), "-n", "1", "A").returncode, 0)
        self.assertEqual(json.loads(state.read_text()),
                         {"v": 1, "sequence": 3, "debate_dir": str(a)})

    def test_pruned_selection_allows_new_run_and_continue(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "A",
                                      PATH=self.date_shim("20260920-120000")).returncode, 0)
        a = self.latest_debate()
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "B").returncode, 0)
        b = self.latest_debate()
        state = b.parent / "latest-debate.json"
        shutil.rmtree(b)
        continued = self.run_cli("debate.sh", "--continue-from", str(a), "-n", "1", "A")
        self.assertEqual(continued.returncode, 0, continued.stderr)
        self.assertEqual(json.loads(state.read_text())["sequence"], 3)
        shutil.rmtree(a)
        # Distinct paths, even when all runs finish within one clock second.
        new = self.run_cli("debate.sh", "-n", "1", "C",
                           PATH=self.date_shim("20260920-120001"))
        self.assertEqual(new.returncode, 0, new.stderr)
        self.assertEqual(json.loads(state.read_text())["sequence"], 4)

    def test_failed_new_publication_removes_only_new_allocation(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "A").returncode, 0)
        a = self.latest_debate()
        team = a.parent
        before = sorted(team.glob("debate-*"))
        calls = self.recorded()
        lock = team / ".latest-debate.lock"
        lock.symlink_to("host=gone pid=999999 run=fixture")
        refused = self.run_cli("debate.sh", "-n", "1", "B")
        self.assertEqual(refused.returncode, 2, refused.stderr)
        self.assertEqual(sorted(team.glob("debate-*")), before)
        lock.unlink()
        (team / "latest-debate.json").write_text("{broken")
        refused = self.run_cli("debate.sh", "-n", "1", "C")
        self.assertEqual(refused.returncode, 1, refused.stderr)
        self.assertEqual(sorted(team.glob("debate-*")), before)
        self.assertEqual(self.recorded(), calls)
        self.assertTrue((a / "topic.txt").exists())

    def test_failed_preflight_does_not_publish_selection(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "A").returncode, 0)
        state = self.latest_debate().parent / "latest-debate.json"
        before = state.read_bytes()
        result = self.run_cli("debate.sh", "-n", "1", "B", GENERATOR_CLI="/missing/generator")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state.read_bytes(), before)

    def test_invalid_selection_prevents_model_dispatch_and_releases_writer(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "A").returncode, 0)
        a = self.latest_debate()
        state = a.parent / "latest-debate.json"
        state.write_text("{broken")
        before = self.recorded()
        result = self.run_cli("debate.sh", "--continue-from", str(a), "-n", "1", "A")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid selection state", result.stderr)
        self.assertEqual(self.recorded(), before)
        self.assertFalse((a / ".lock").is_symlink())
        self.assertFalse((a.parent / ".latest-debate.lock").is_symlink())

    def test_same_second_starts_get_distinct_debate_directories(self):
        path = self.date_shim("20260918-120000")
        first = self.run_cli("debate.sh", "-n", "1", "first topic", PATH=path)
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli("debate.sh", "-n", "1", "second topic", PATH=path)
        self.assertEqual(second.returncode, 0, second.stderr)

        team = self.workspace / ".debate-conductor/log/host-test"
        self.assertTrue((team / "debate-20260918-120000").is_dir())
        self.assertTrue((team / "debate-20260918-120000-1").is_dir())
        self.assertEqual(self.latest_debate(), (team / "debate-20260918-120000-1").resolve())
        self.assertEqual((team / "debate-20260918-120000/topic.txt").read_text().strip(),
                         "first topic")
        self.assertEqual((team / "debate-20260918-120000-1/topic.txt").read_text().strip(),
                         "second topic")

    def test_suffixed_debate_directory_can_be_continued(self):
        path = self.date_shim("20260918-130000")
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "a", PATH=path).returncode, 0)
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "b", PATH=path).returncode, 0)
        suffixed = self.latest_debate()
        self.assertTrue(suffixed.name.endswith("-1"), suffixed)

        result = self.run_cli("debate.sh", "--continue-from", str(suffixed), "-n", "1", "b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((suffixed / "round-3-gen.md").exists())
        self.assertFalse(self.lock_of(suffixed).is_symlink())

    def test_second_writer_is_refused_while_a_debate_is_running(self):
        proc, _ready, release = self.start_blocked_debate("-n", "1", "held topic")
        held = self.latest_debate()
        self.assertTrue(self.lock_of(held).is_symlink())
        # The round marker travels through `tee` before the CLI is reached, so
        # wait for it to land in both destinations: only then is a byte-for-byte
        # snapshot of the directory stable enough to prove the refusal wrote
        # nothing.
        self.await_text(held / "round-1-gen.md", "debate-round: 1 gen")
        self.await_text(held / "stream-gen.log", "debate-round: 1 gen")
        before = self.snapshot(held)

        second = self.run_cli("debate.sh", "--continue-from", str(held), "-n", "2", "held topic")
        self.assertEqual(second.returncode, 2, second.stdout)
        self.assertIn("is locked by another debate.sh run", second.stderr)
        self.assertIn("rm -rf -- ", second.stderr)
        self.assertEqual(self.snapshot(held), before)
        self.assertFalse(list(held.glob(".round-*.done")))

        release.touch()
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn("gen agy", (held / "round-1-gen.md").read_text())
        self.assertFalse(self.lock_of(held).is_symlink())

    def test_lock_left_by_a_lost_run_is_refused_not_reclaimed(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "t").returncode, 0)
        debate = self.latest_debate()
        body = (debate / "round-1-gen.md").read_bytes()
        lock = self.lock_of(debate)

        for owner, expected in (
            ("host=elsewhere pid=4242 started=2026-09-18T12:00:00",
             "is locked by another debate.sh run"),
            ("", "no readable owner"),
            ("handmade", "no readable owner"),
        ):
            with self.subTest(owner=owner):
                if owner:
                    lock.symlink_to(owner)
                else:
                    lock.mkdir()  # a lock left in a shape this script never writes
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn(expected, result.stderr)
                self.assertTrue(lock.is_symlink() or lock.is_dir(),
                                "a stranded lock must never be reclaimed")
                self.assertEqual((debate / "round-1-gen.md").read_bytes(), body)
                self.assertFalse((debate / "round-2-gen.md").exists())
                if lock.is_symlink():
                    lock.unlink()
                else:
                    shutil.rmtree(lock)

    def test_lock_is_released_on_a_signal_and_the_status_is_preserved(self):
        import signal
        for sig, status in ((signal.SIGINT, 130), (signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            with self.subTest(signal=sig.name):
                proc, _ready, release = self.start_blocked_debate("-n", "1", f"{sig.name} topic")
                debate = self.latest_debate()
                self.assertTrue(self.lock_of(debate).is_symlink())
                proc.send_signal(sig)
                proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, -sig)
                self.assertEqual(128 - proc.returncode, status)
                self.assertFalse(self.lock_of(debate).is_symlink())
                release.touch()

    def test_stop_attempt_resumes_the_tree_before_terminating_it(self):
        # TERM to the stopped tree lost a hosted macOS runner in the same
        # process group; CONT first kept it (#174).
        kill_log = self.root / "kill.log"
        self.inject_debate_hooks(r'''
kill() {
  printf '%s\n' "$*" >> "$KILL_LOG"
  builtin kill "$@"
}
''')
        proc, _ready, release = self.start_blocked_debate("-n", "1", "t", KILL_LOG=str(kill_log))
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, -signal.SIGTERM)
        release.touch()
        calls = [line.split() for line in kill_log.read_text().splitlines()]
        stopped = {p for c in calls if c[:2] == ["-s", "STOP"] for p in c[2:]}
        self.assertTrue(stopped, calls)
        term = next(i for i, c in enumerate(calls)
                    if c[:2] in (["-s", "TERM"], ["-s", "KILL"]) and stopped & set(c[2:]))
        resumed = {p for c in calls[:term] if c[:2] == ["-s", "CONT"] for p in c[2:]}
        self.assertEqual(stopped - resumed, set(), calls)

    def test_stop_attempt_signals_each_pid_under_a_bash_env_that_empties_ifs(self):
        # #458: `kill -s CONT $tree` and `kill -s TERM $tree` split the tree on
        # IFS. A BASH_ENV file that set IFS= made it one argument, "pid pid",
        # which kill rejects, so neither signal reached the tree.
        kill_log = self.root / "kill.log"
        empty_ifs = self.root / "empty-ifs.bash_env"
        empty_ifs.write_text("IFS=\n")
        self.inject_debate_hooks(r'''
kill() {
  local arg line=""
  for arg in "$@"; do line="$line$arg"$'\037'; done
  printf '%s\n' "$line" >> "$KILL_LOG"
  builtin kill "$@"
}
''')
        # Its own group: a regression leaves the tree STOPped, and only a kill
        # of the whole group on the timeout ends it.
        proc, _ready, release = self.start_blocked_debate(
            "-n", "1", "t", new_session=True, KILL_LOG=str(kill_log),
            BASH_ENV=str(empty_ifs))
        proc.send_signal(signal.SIGTERM)
        process_group.communicate(proc, timeout=30)
        self.assertEqual(proc.returncode, -signal.SIGTERM)
        release.touch()
        calls = [line.split("\037")[:-1] for line in kill_log.read_text().splitlines()]
        stopped = {p for c in calls if c[:2] == ["-s", "STOP"] for p in c[2:]}
        self.assertGreaterEqual(len(stopped), 2, calls)
        for name in ("CONT", "TERM"):
            with self.subTest(signal=name):
                tree_call = next((c for c in calls
                                  if c[:2] == ["-s", name] and stopped & set(c[2:])), None)
                self.assertIsNotNone(tree_call, calls)
                pids = tree_call[2:]
                self.assertTrue(all(p.isdigit() for p in pids), tree_call)
                self.assertGreaterEqual(len(set(pids)), 2, tree_call)

    def test_failed_continue_preflight_leaves_no_lock(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "t").returncode, 0)
        debate = self.latest_debate()

        # The lock is taken before the CLI preflight on a continue, so a refused
        # preflight must still leave the debate unlocked and untouched.
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", "t",
                              CRITIC_CLI="/missing/unused-critic")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.lock_of(debate).is_symlink())
        self.assertFalse((debate / "round-2-crit.md").exists())

    # ── Attempt ledger (#44) ───────────────────────────────────────────────

    def index_records(self, debate_dir):
        """Every ledger line, parsed strictly — a test must see the raw file."""
        path = Path(debate_dir) / "index.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def sidecars(self, debate_dir):
        return sorted(p.name for p in Path(debate_dir).glob(".round-*.done"))

    def stream_frames(self, debate_dir, role):
        text = (Path(debate_dir) / f"stream-{role}.log").read_text()
        return [chunk.splitlines()[0] for chunk in text.split("\x1e")[1:]]

    def test_ledger_records_every_attempt_and_ids_match_the_stream(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        debate = self.latest_debate()

        records = self.index_records(debate)
        self.assertEqual([r["t"] for r in records], ["start", "end", "start", "end"])
        for record in records:
            self.assertEqual(record["v"], 1)
        starts = [r for r in records if r["t"] == "start"]
        ends = [r for r in records if r["t"] == "end"]
        self.assertEqual([(r["round"], r["role"], r["model"], r["file"]) for r in starts],
                         [(1, "gen", "agy", "round-1-gen.md"),
                          (2, "crit", "codex", "round-2-crit.md")])
        self.assertEqual([(r["round"], r["role"], r["file"], r["rc"]) for r in ends],
                         [(1, "gen", "round-1-gen.md", 0),
                          (2, "crit", "round-2-crit.md", 0)])
        self.assertEqual([r["id"] for r in starts], [r["id"] for r in ends])
        self.assertEqual(len(set(r["id"] for r in starts)), 2)
        for record in records:
            self.assertRegex(record["ts"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

        # A ledger row exists to locate its own bytes: every id must appear in
        # both frames of its role's stream.
        for record in starts:
            frames = self.stream_frames(debate, record["role"])
            self.assertTrue(any(f.startswith("<!-- debate-round:") and record["id"] in f
                                for f in frames), frames)
            self.assertTrue(any(f.startswith("<!-- debate-round-end:") and record["id"] in f
                                for f in frames), frames)

    def test_failed_attempt_and_its_retry_are_both_in_the_ledger(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic", STUB_RC="9")
        self.assertNotEqual(result.returncode, 0)
        debate = self.latest_debate()
        records = self.index_records(debate)
        self.assertEqual([r["t"] for r in records], ["start", "end"])
        self.assertEqual(records[1]["rc"], 9)
        self.assertEqual(self.sidecars(debate), [])

        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2",
                              "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        records = self.index_records(debate)
        round_one = [r for r in records if r["round"] == 1]
        self.assertEqual([r["rc"] for r in round_one if r["t"] == "end"], [9, 0])
        self.assertEqual(len(set(r["id"] for r in round_one if r["t"] == "start")), 2,
                         "the retry must be a new attempt id")
        # Decision 1: the round file keeps the winner, the stream keeps both.
        self.assertEqual((debate / "round-1-gen.md").read_text().count("debate-round: 1 gen"), 1)
        self.assertEqual(
            len([f for f in self.stream_frames(debate, "gen")
                 if f.startswith("<!-- debate-round: 1 gen")]), 2)

    def test_continue_resumes_from_the_ledger_without_any_sidecar(self):
        # Successful runs must create only ledger completion records.
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        self.assertEqual(self.sidecars(debate), [])

        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("resuming from round 1", result.stderr)
        self.assertTrue((debate / "round-3-gen.md").exists())
        self.assertTrue((debate / "round-4-crit.md").exists())

    def test_legacy_continuation_refuses_without_changing_the_debate(self):
        self.assertEqual(self.run_cli("debate.sh", "--rotate", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        records = self.index_records(debate)
        (debate / ".round-1-gen-agy.done").touch()
        (debate / ".round-2-crit-codex.done").touch()
        # Make overwriting detectable even when a retry emits the same stub answer.
        (debate / "round-1-gen-agy.md").write_text("ORIGINAL FINISHED DRAFT\n")
        ledger = debate / "index.jsonl"
        for history in (None, [], [dict(records[0], round=3)],
                        [dict(records[1], role="crit")],
                        [dict(r, round=4, role="crit") for r in records]):
            with self.subTest(history=history):
                if ledger.exists():
                    ledger.unlink()
                if history is not None:
                    ledger.write_text("".join(json.dumps(r) + "\n" for r in history))
                before = self.snapshot(debate)
                calls = self.recorded()
                # Continuing an older debate must not retarget the team's viewer.
                latest = debate.parent / "latest-debate"
                latest.unlink()
                latest.symlink_to("debate-some-other-run")
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("start a fresh debate", result.stderr)
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)
                self.assertEqual(os.readlink(latest), "debate-some-other-run")

    def test_ledger_missing_without_sidecars_is_also_refused(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "t").returncode, 0)
        debate = self.latest_debate()
        ledger = debate / "index.jsonl"
        ledger.unlink()
        for directory in (False, True):
            with self.subTest(directory=directory):
                if directory:
                    ledger.mkdir()
                before = self.snapshot(debate)
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("readable", result.stderr)
                self.assertEqual(self.snapshot(debate), before)

    def test_unreadable_ledger_is_refused_before_mutation(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "1", "t").returncode, 0)
        debate = self.latest_debate()
        before = self.snapshot(debate)
        calls = self.recorded()
        tools = self.root / "unreadable-ledger"
        tools.mkdir()
        shim = tools / "jq"
        # Deterministic read error, including in root-owned Linux containers.
        shim.write_text(f"#!{sys.executable}\n"
                        "import os, sys\n"
                        "if any(a.endswith('/index.jsonl') for a in sys.argv[1:]):\n"
                        "    sys.exit(1)\n"
                        f"os.execv({shutil.which('jq')!r}, ['jq'] + sys.argv[1:])\n")
        shim.chmod(0o755)
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t",
                              PATH=str(tools) + os.pathsep + self.env["PATH"])
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("readable attempt ledger", result.stderr)
        self.assertEqual(self.snapshot(debate), before)
        self.assertEqual(self.recorded(), calls)

    def test_fully_indexed_debate_keeps_existing_sidecars_but_writes_none(self):
        self.assertEqual(self.run_cli("debate.sh", "--rotate", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        for name in (".round-1-gen-agy.done", ".round-2-crit-codex.done"):
            (debate / name).write_text("legacy sidecar\n")
        original = self.snapshot(debate)
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        for name, body in original:
            if name.startswith(("round-", ".round-")):
                self.assertEqual((debate / name).read_bytes(), body)
        self.assertEqual(self.sidecars(debate), [".round-1-gen-agy.done", ".round-2-crit-codex.done"])
        self.assertEqual([r["round"] for r in self.index_records(debate)
                          if r["t"] == "end" and r["rc"] == 0], [1, 2, 3, 4])

    def test_no_completed_ledger_refuses_existing_later_output(self):
        self.assertEqual(self.run_cli("debate.sh", "--rotate", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        ledger = debate / "index.jsonl"
        starts = "".join(json.dumps(r) + "\n" for r in self.index_records(debate)
                         if r["t"] == "start")
        calls = self.recorded()
        latest = debate.parent / "latest-debate"
        latest.unlink()
        latest.symlink_to("debate-other")
        for contents in ("", starts, "torn ledger\n"):
            for rounds in ("1", "2"):
                with self.subTest(contents=contents, rounds=rounds):
                    ledger.write_text(contents)
                    before = self.snapshot(debate)
                    result = self.run_cli("debate.sh", "--continue-from", str(debate),
                                          "-n", rounds, "t")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("contains output", result.stderr)
                    self.assertEqual(self.snapshot(debate), before)
                    self.assertEqual(self.recorded(), calls)
                    self.assertEqual(os.readlink(latest), "debate-other")

    def test_partial_ledger_refuses_output_beyond_next_retry(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "4", "t").returncode, 0)
        debate = self.latest_debate()
        records = self.index_records(debate)
        ledger = debate / "index.jsonl"
        ledger.write_text("".join(json.dumps(r) + "\n" for r in records if r["round"] == 1))
        before = self.snapshot(debate)
        calls = self.recorded()
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("beyond retry round 2", result.stderr)
        self.assertEqual(self.snapshot(debate), before)
        self.assertEqual(self.recorded(), calls)
        # An interrupted next round remains retryable once later output is absent.
        for path in (debate / "round-3-gen.md", debate / "round-4-crit.md"):
            path.write_text("")
        first = (debate / "round-1-gen.md").read_bytes()
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((debate / "round-1-gen.md").read_bytes(), first)
        self.assertEqual(self.index_records(debate)[-1]["round"], 2)

    def test_empty_ledger_can_retry_first_round(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "4", "t", STUB_RC="9").returncode, 9)
        debate = self.latest_debate()
        self.assertEqual((debate / "round-2-crit.md").stat().st_size, 0)
        (debate / "index.jsonl").write_text("")
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("resuming from round 1", result.stderr)
        self.assertEqual(self.index_records(debate)[-1]["rc"], 0)

    def inject_debate_hooks(self, hooks):
        """Inject faults into the installed fixture, without production test hooks."""
        script = (PLUGIN / "bin/debate.sh").read_text()
        marker = "# Always forward the resolved per-round model"
        self.assertEqual(script.count(marker), 1)
        (self.plugin / "bin/debate.sh").write_text(script.replace(marker, hooks + "\n" + marker))

    def test_ledger_write_failures_stop_before_next_round_and_receipt(self):
        self.inject_debate_hooks(r'''
eval "real_$(declare -f index_append)"
index_append() {
  case "$FAULT_STAGE:$1" in
    start:*'"t":"start"'*|end:*'"t":"end"'*) return 1 ;;
  esac
  real_index_append "$@"
}
''')
        for stage, model_rc, expected in (("start", "0", 1), ("end", "0", 1), ("end", "9", 9)):
            with self.subTest(stage=stage, model_rc=model_rc):
                calls = len(self.recorded())
                receipt = self.receipt_path()
                result = self.run_cli("debate.sh", "-n", "2", "t", FAULT_STAGE=stage,
                                      STUB_RC=model_rc, DEBATE_RECEIPT=str(receipt))
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertIn(f"cannot record attempt {stage}", result.stderr)
                debate = self.latest_debate()
                self.assertFalse(self.lock_of(debate).is_symlink())
                self.assertFalse(receipt.exists())
                self.assertEqual(self.sidecars(debate), [])
                self.assertEqual(len(self.recorded()) - calls, 0 if stage == "start" else 1)
                rows = self.index_records(debate)
                self.assertEqual([r["t"] for r in rows], [] if stage == "start" else ["start"])
                ends = [f for f in self.stream_frames(debate, "gen") if "-end:" in f]
                self.assertEqual(len(ends), 1)
                self.assertIn(f" rc={1 if stage == 'start' else model_rc} ", ends[0])
                if stage == "end":
                    self.assertIn(VERDICT, (debate / "round-1-gen.md").read_text())
                # The same directory remains resumable after repairing recording.
                retry = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t",
                                     FAULT_STAGE="none")
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertEqual(self.index_records(debate)[-1]["round"], 1)

    def test_signal_exit_and_lock_cleanup_survive_a_failed_ledger_end(self):
        self.inject_debate_hooks(r'''
eval "real_$(declare -f index_append)"
index_append() {
  case "$1" in *'"t":"end"'*) return 1 ;; esac
  real_index_append "$@"
}
''')
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=sig.name):
                proc, _ready, release = self.start_blocked_debate("-n", "2", "t")
                debate = self.latest_debate()
                proc.send_signal(sig)
                _out, err = proc.communicate(timeout=30)
                self.assertEqual(proc.returncode, -sig, err)
                self.assertIn("cannot record attempt end", err)
                self.assertFalse(self.lock_of(debate).is_symlink())
                self.assertEqual([r["t"] for r in self.index_records(debate)], ["start"])
                ends = [f for f in self.stream_frames(debate, "gen") if "-end:" in f]
                self.assertEqual(len(ends), 1)
                self.assertIn(f" rc={128 + sig} ", ends[0])
                release.touch()

    def test_signals_around_completion_keep_ledger_and_stream_status_consistent(self):
        self.inject_debate_hooks(r'''
fault_fired=""
fault_signal() {
  if [ "$FAULT_POINT" = "$1" ] && [ -z "$fault_fired" ]; then
    fault_fired=1
    kill -s "$FAULT_SIGNAL" "$$"
  fi
}
eval "real_$(declare -f complete_attempt)"
eval "real_$(declare -f index_append)"
eval "real_$(declare -f stream_attempt_end)"
complete_attempt() {
  fault_signal before-status
  real_complete_attempt "$@"
}
index_append() {
  case "$1" in *'"t":"end"'*) fault_signal before-ledger ;; esac
  real_index_append "$@" || return $?
  case "$1" in *'"t":"end"'*) fault_signal after-ledger ;; esac
}
stream_attempt_end() {
  fault_signal before-stream
  real_stream_attempt_end "$@"
  fault_signal after-stream
}
''')
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            for point in ("before-status", "before-ledger", "after-ledger", "before-stream", "after-stream"):
                with self.subTest(signal=sig.name, point=point):
                    receipt = self.receipt_path()
                    result = self.run_cli("debate.sh", "-n", "2", "t", FAULT_POINT=point,
                                          FAULT_SIGNAL=sig.name[3:], DEBATE_RECEIPT=str(receipt))
                    self.assertEqual(result.returncode, -sig, result.stderr)
                    debate = self.latest_debate()
                    rows = self.index_records(debate)
                    self.assertEqual([r["t"] for r in rows], ["start", "end"])
                    expected = 128 + sig if point == "before-status" else 0
                    self.assertEqual(rows[-1]["rc"], expected)
                    ends = [f for f in self.stream_frames(debate, "gen") if "-end:" in f]
                    self.assertEqual(len(ends), 1)
                    self.assertIn(f" rc={expected} id={rows[-1]['id']} ", ends[0])
                    self.assertEqual(self.stream_frames(debate, "crit"), [])
                    self.assertFalse(self.lock_of(debate).is_symlink())
                    self.assertFalse(receipt.exists())
                    self.assertEqual(self.sidecars(debate), [])

    def test_sigkill_completion_depends_on_the_ledger_end(self):
        self.inject_debate_hooks(r'''
eval "real_$(declare -f index_append)"
index_append() {
  case "$1" in
    *'"t":"end"'*)
      case "$FAULT_POINT" in
        before) kill -s KILL "$$" ;;
        torn) printf '{"v":1,"t":"end"' >> "$DEBATE_DIR/index.jsonl"; kill -s KILL "$$" ;;
      esac ;;
  esac
  real_index_append "$@" || return $?
  case "$FAULT_POINT:$1" in after:*'"t":"end"'*) kill -s KILL "$$" ;; esac
}
''')
        for point in ("before", "torn", "after"):
            with self.subTest(point=point):
                receipt = self.receipt_path()
                result = self.run_cli("debate.sh", "-n", "2", "t", FAULT_POINT=point,
                                      DEBATE_RECEIPT=str(receipt))
                self.assertEqual(result.returncode, -signal.SIGKILL, result.stderr)
                debate = self.latest_debate()
                self.assertTrue(self.lock_of(debate).is_symlink())
                self.assertFalse(receipt.exists())
                self.assertEqual(self.sidecars(debate), [])
                self.assertEqual(len(self.stream_frames(debate, "gen")), 1)
                original = (debate / "round-1-gen.md").read_bytes()
                # The pipeline finished before the injected kill: no writer remains.
                self.lock_of(debate).unlink()
                retry = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t",
                                     FAULT_POINT="none", STUB_RESPONSE="RETRY ANSWER\n")
                self.assertEqual(retry.returncode, 0, retry.stderr)
                rows = []
                for line in (debate / "index.jsonl").read_text().splitlines():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        self.assertEqual(point, "torn")
                self.assertEqual(rows[-1]["round"], 2 if point == "after" else 1)
                self.assertEqual(rows[-1]["rc"], 0)
                if point == "after":
                    self.assertEqual((debate / "round-1-gen.md").read_bytes(), original)
                else:
                    self.assertIn("RETRY ANSWER", (debate / "round-1-gen.md").read_text())

    def test_signal_before_next_generator_header_preserves_completed_rounds(self):
        self.inject_debate_hooks(r'''
eval "real_$(declare -f stream_header)"
stream_header() {
  if [ "$CUR_ATTEMPT_ROUND" = 3 ]; then kill -s TERM "$$"; fi
  real_stream_header "$@"
}
''')
        result = self.run_cli("debate.sh", "-n", "3", "t")
        self.assertEqual(result.returncode, -signal.SIGTERM, result.stderr)
        debate = self.latest_debate()
        ends = [r for r in self.index_records(debate) if r["t"] == "end"]
        self.assertEqual([(r["round"], r["rc"]) for r in ends], [(1, 0), (2, 0)])
        self.assertEqual(len(self.stream_frames(debate, "gen")), 2)
        self.assertFalse(self.lock_of(debate).is_symlink())

    def test_a_torn_final_ledger_line_is_ignored_and_does_not_glue(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        # Only the ledger may answer, or a tolerant reader is not what is tested.
        self.assertEqual(self.sidecars(debate), [])
        with (debate / "index.jsonl").open("a") as handle:
            handle.write('{"v":1,"t":"end","id":"x","round":9,"role":"gen","rc":0,"fi')

        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("resuming from round 1", result.stderr)
        self.assertTrue((debate / "round-3-gen.md").exists(), "resumed past the torn round 9")
        lines = (debate / "index.jsonl").read_text().splitlines()
        torn = [i for i, line in enumerate(lines) if line.endswith('"fi')]
        self.assertEqual(len(torn), 1, lines)
        for line in lines[torn[0] + 1:]:
            json.loads(line)  # the newline-first rule: nothing got glued on

    def test_ledger_ignores_a_malformed_interior_line(self):
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        # Only the ledger may answer, and the garbage has to sit *before* the
        # record that decides the resume point — appended last, a reader that
        # simply stops at it would still look correct.
        self.assertEqual(self.sidecars(debate), [])
        path = debate / "index.jsonl"
        lines = path.read_text().splitlines()
        path.write_text("\n".join(lines[:-1] + ["not json at all", "[1,2,3]", lines[-1]]) + "\n")

        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("resuming from round 1", result.stderr)
        self.assertTrue((debate / "round-3-gen.md").exists())

    def test_round_is_complete_survives_a_large_ledger(self):
        # `grep -q` would exit on the first match, the producers would take
        # SIGPIPE, and pipefail would report 141 for a round that is complete.
        # Measured: reproduces at 20000 records, not at 4000. The fixture is
        # larger than the reproduction so the result does not ride on the pipe
        # buffer of one machine.
        debate = self.root / "big ledger"
        debate.mkdir()
        (debate / "index.jsonl").write_text(
            '{"v":1,"t":"end","id":"x","round":2,"role":"gen","rc":0}\n' * 60000)
        for n in range(1, 200):
            (debate / f".round-{n}-gen.done").touch()
        probe = process_group.run(
            ["bash", "-c",
             'set -euo pipefail; . "$1"; for n in 1 2 500; do '
             'rc=0; round_is_complete "$2" "$n" || rc=$?; printf "%s:%s " "$n" "$rc"; done',
             "bash", str(self.plugin / "lib" / "index.sh"), str(debate)],
            text=True, capture_output=True, timeout=120,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        # Sidecars cannot make round 1 complete; only round 2 is in the ledger.
        self.assertEqual(probe.stdout.strip(), "1:1 2:0 500:1", probe.stderr)

    def test_killed_run_leaves_a_start_with_no_end_and_the_round_reruns(self):
        # SIGKILL is the only signal that runs no trap, which is what makes the
        # half-written attempt deterministic.
        proc, _ready, release = self.start_blocked_debate(
            "-n", "2", "crash topic", new_session=True)
        debate = self.latest_debate()
        self.await_text(debate / "index.jsonl", '"t":"start"')
        os.killpg(proc.pid, signal.SIGKILL)  # the model and the tees outlive a bare kill
        proc.wait(timeout=30)
        release.touch()

        records = self.index_records(debate)
        self.assertEqual([r["t"] for r in records], ["start"])
        self.assertEqual(records[0]["round"], 1)
        self.assertEqual(self.sidecars(debate), [])

        # SIGKILL leaves the #45 lock behind and it is never reclaimed.
        refused = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(refused.returncode, 2, refused.stdout)
        self.assertTrue(self.lock_of(debate).is_symlink())
        self.lock_of(debate).unlink()

        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("resuming from round 1", result.stderr)
        records = self.index_records(debate)
        self.assertEqual([r["t"] for r in records], ["start", "start", "end"])
        self.assertEqual(records[-1]["rc"], 0)
        self.assertNotEqual(records[0]["id"], records[1]["id"])

    def test_converged_run_records_only_the_rounds_it_ran(self):
        result = self.run_cli("debate.sh", "--until-converged", "-n", "6", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        debate = self.latest_debate()
        self.assertEqual(sorted(r["round"] for r in self.index_records(debate)),
                         [1, 1, 2, 2])

    def test_rotated_round_file_names_are_recorded(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "2", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        debate = self.latest_debate()
        self.assertEqual([r["file"] for r in self.index_records(debate)],
                         ["round-1-gen-agy.md", "round-1-gen-agy.md",
                          "round-2-crit-codex.md", "round-2-crit-codex.md"])

    # ── Run receipt (#61) ──────────────────────────────────────────────────

    def receipt_path(self):
        return self.root / f"debate-receipt-{len(list(self.root.glob('debate-receipt-*')))}"

    def test_receipt_reports_this_runs_directory_and_completed_critic(self):
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(receipt.read_text())
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(Path(data["debate_dir"]), self.latest_debate())
        self.assertTrue(data["debate_dir"].startswith("/"))
        self.assertEqual(data["last_round"], 2)
        self.assertEqual(data["critic_round"], 2)
        self.assertEqual(data["critic_file"], "round-2-crit.md")
        self.assertTrue((Path(data["debate_dir"]) / data["critic_file"]).is_file())

    def test_receipt_records_the_rotated_transcript_name(self):
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "--rotate", "-n", "2", "t",
                              DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(receipt.read_text())["critic_file"],
                         "round-2-crit-codex.md")

    def test_receipt_pairs_null_critic_fields_when_none_completed(self):
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "-n", "1", "t", DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(receipt.read_text())
        self.assertEqual(data["last_round"], 1)
        self.assertIsNone(data["critic_round"])
        self.assertIsNone(data["critic_file"])

    def test_receipt_reports_the_round_a_converged_run_stopped_at(self):
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "--until-converged", "-n", "6", "t",
                              DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(receipt.read_text())
        self.assertEqual((data["last_round"], data["critic_round"]), (2, 2))

    def test_receipt_covers_the_whole_debate_not_one_dispatch(self):
        receipt = self.receipt_path()
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "t").returncode, 0)
        debate = self.latest_debate()
        # A continuation that runs only a generator round still reports the
        # critic round an earlier dispatch completed.
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t",
                              DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(receipt.read_text())
        self.assertEqual((data["last_round"], data["critic_round"]), (3, 2))
        self.assertEqual(data["critic_file"], "round-2-crit.md")

    def test_receipt_accepts_a_custom_model_id_containing_dots(self):
        """A model id is caller-defined; `..` inside a basename escapes nothing."""
        self.config.write_text(json.dumps({
            "models": {"critic..v2": {"command": str(self.stub),
                                      "args": ["-p", "{prompt}"]}},
            "roles": {}}))
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "--rotate", "-n", "2",
                              "--primary-crit=critic..v2", "t",
                              DEBATE_RECEIPT=str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(receipt.read_text())
        self.assertEqual(data["critic_file"], "round-2-crit-critic..v2.md")
        self.assertTrue((Path(data["debate_dir"]) / data["critic_file"]).is_file())

    def test_a_failed_run_publishes_no_receipt(self):
        receipt = self.receipt_path()
        result = self.run_cli("debate.sh", "-n", "2", "t", STUB_RC="9",
                              DEBATE_RECEIPT=str(receipt))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(receipt.exists())

    def test_relative_receipt_path_is_refused_before_anything_is_created(self):
        result = self.run_cli("debate.sh", "-n", "2", "t", DEBATE_RECEIPT="receipt.json")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("DEBATE_RECEIPT must be absolute", result.stderr)
        self.assertFalse((self.workspace / ".debate-conductor").exists())

    def read_receipt(self, receipt):
        """Run the plugin's own strict reader over a receipt file."""
        return process_group.run(
            ["bash", "-c", 'set -uo pipefail; . "$1"; debate_receipt_read "$2"',
             "bash", str(self.plugin / "lib" / "debate-result.sh"), str(receipt)],
            text=True, capture_output=True, timeout=60)

    def test_strict_reader_rejects_every_malformed_receipt(self):
        receipt = self.receipt_path()
        self.assertEqual(self.run_cli("debate.sh", "-n", "2", "t",
                                      DEBATE_RECEIPT=str(receipt)).returncode, 0)
        good = json.loads(receipt.read_text())
        debate = Path(good["debate_dir"])
        self.assertEqual(self.read_receipt(receipt).returncode, 0, "the real one must pass")

        (debate / "escape.md").write_text("elsewhere\n")
        # A real directory inside the debate dir, and a real transcript outside
        # it, so the traversal case below is only stopped by the slash rule.
        (debate / "round-2-crit-d").mkdir()
        escape_dir = debate.parent / "escape-target"
        escape_dir.mkdir()
        escape = escape_dir / "round-2-crit.md"
        escape.write_text("Verdict: OVERTURN\n")
        outside = self.root / "outside-round-2-crit.md"
        outside.write_text("outside\n")
        os.symlink(outside, debate / "round-2-crit-link.md")
        os.mkfifo(debate / "round-2-crit-fifo.md")

        # Missing keys are exercised from a *valid* null/null receipt: dropping
        # critic_file next to a numeric critic_round already fails the pairing
        # rule, so it never reaches has() (measured — removing the has() check
        # left this test green).
        nulled = dict(good, critic_round=None, critic_file=None)
        # Control characters have to be rejected inside jq, on the JSON string:
        # command substitution strips a trailing newline and drops NUL, so a
        # shell-side check sees the legitimate name (measured).
        newline_name = good["critic_file"] + chr(10)
        nul_name = "round-2-crit" + chr(0) + ".md"

        bad = {
            "two objects": json.dumps(good) + "\n" + json.dumps(good),
            "no critic_file key": json.dumps(
                {k: v for k, v in nulled.items() if k != "critic_file"}),
            "no critic_round key": json.dumps(
                {k: v for k, v in nulled.items() if k != "critic_round"}),
            "no last_round key": json.dumps(
                {k: v for k, v in nulled.items() if k != "last_round"}),
            "trailing newline in critic_file": json.dumps(
                dict(good, critic_file=newline_name)),
            "nul in critic_file": json.dumps(dict(good, critic_file=nul_name)),
            "trailing newline in debate_dir": json.dumps(
                dict(good, debate_dir=good["debate_dir"] + chr(10))),
            "wrong version": json.dumps(good | {"schema_version": 2}),
            "relative dir": json.dumps(good | {"debate_dir": "log/debate-1"}),
            "missing critic_file key": json.dumps(
                {k: v for k, v in good.items() if k != "critic_file"}),
            "unpaired null": json.dumps(good | {"critic_file": None}),
            "odd critic round": json.dumps(good | {"critic_round": 3}),
            "critic round past last": json.dumps(good | {"last_round": 1}),
            "zero last round": json.dumps(good | {"last_round": 0}),
            "traversal": json.dumps(good | {"critic_file": "../round-2-crit.md"}),
            # This one matches the round-N-crit-*.md shape (a `case` glob's *
            # spans slashes) *and* resolves to a real regular file outside the
            # debate directory, so every later check would pass: only the slash
            # rule rejects it — and that rule is what makes a `..` inside a
            # model id harmless.
            "traversal that resolves outside": json.dumps(
                good | {"critic_file":
                        f"round-2-crit-d/../../{escape_dir.name}/{escape.name}"}),
            "not a critic name": json.dumps(good | {"critic_file": "escape.md"}),
            "symlink": json.dumps(good | {"critic_file": "round-2-crit-link.md"}),
            "fifo": json.dumps(good | {"critic_file": "round-2-crit-fifo.md"}),
            "absent file": json.dumps(good | {"critic_file": "round-2-crit-gone.md"}),
            "empty": "",
        }
        for name, body in bad.items():
            with self.subTest(receipt=name):
                receipt.write_text(body)
                self.assertNotEqual(self.read_receipt(receipt).returncode, 0, name)

        # Malformed UTF-8 has to be caught before jq, which *replaces* a bad
        # byte with U+FFFD rather than refusing it: a receipt naming
        # round-2-crit-<0xFF>.md was accepted whenever the decoded name existed
        # on disk (measured). The fixture puts that file there, so the
        # filesystem check cannot mask a reader that let the bytes through.
        (debate / "round-2-crit-\ufffd.md").write_text("Verdict: STRENGTHEN\n")
        for field in ("critic_file", "debate_dir"):
            with self.subTest(receipt=f"invalid utf-8 in {field}"):
                marker = "round-2-crit-XX.md" if field == "critic_file" else good["debate_dir"] + "XX"
                raw = json.dumps(dict(good, **{field: marker})).encode()
                receipt.write_bytes(raw.replace(b"XX", b"\xff"))
                self.assertNotEqual(self.read_receipt(receipt).returncode, 0, field)

        receipt.write_text(json.dumps(nulled))
        self.assertEqual(self.read_receipt(receipt).returncode, 0,
                         "a paired-null receipt is valid")

    def test_completed_round_file_contract(self):
        """Driven straight at the helper — cheaper and sharper than debates."""
        def ask(lines, round_no=2, role="crit", sidecars=()):
            debate = self.root / f"crf {len(list(self.root.glob('crf *')))}"
            debate.mkdir()
            if lines is not None:
                (debate / "index.jsonl").write_text("".join(l + "\n" for l in lines))
            for name in sidecars:
                (debate / name).touch()
            return process_group.run(
                ["bash", "-c",
                 'set -uo pipefail; . "$1"; completed_round_file "$2" "$3" "$4"',
                 "bash", str(self.plugin / "lib" / "index.sh"), str(debate),
                 str(round_no), role],
                text=True, capture_output=True, timeout=60)

        end = lambda name, rc=0, rnd=2, role="crit": json.dumps(
            {"v": 1, "t": "end", "round": rnd, "role": role, "rc": rc, "file": name})

        got = ask([end("round-2-crit.md")])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit.md"))
        # A failed attempt then a successful one: the successful file wins.
        got = ask([end("round-2-crit.md", rc=9), end("round-2-crit-codex.md")])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit-codex.md"))
        # The same name twice is one answer, not an ambiguity.
        got = ask([end("round-2-crit.md"), end("round-2-crit.md")])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit.md"))
        # Two *distinct* successful names are ambiguous and are not guessed at.
        got = ask([end("round-2-crit.md"), end("round-2-crit-codex.md")])
        self.assertNotEqual(got.returncode, 0)
        # A name that is only a control character is not a filename: it is
        # discarded before the count, so the real one still answers.
        got = ask([end(chr(10)), end("round-2-crit.md")])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit.md"))
        # Malformed lines are skipped, not fatal.
        got = ask(["not json", end("round-2-crit.md")])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit.md"))
        # No ledger: a sidecar supplies neither completion nor a filename.
        got = ask(None, sidecars=(".round-2-crit-codex.done",))
        self.assertEqual((got.returncode, got.stdout.strip()), (0, ""))
        # No successful record for this round: there is no sidecar fallback.
        got = ask([end("round-4-crit.md", rnd=4)], sidecars=(".round-2-crit.done",))
        self.assertEqual((got.returncode, got.stdout.strip()), (0, ""))
        # A disagreeing sidecar does not override an answer the ledger gave.
        got = ask([end("round-2-crit.md")], sidecars=(".round-2-crit-codex.done",))
        self.assertEqual((got.returncode, got.stdout.strip()), (0, "round-2-crit.md"))
        # Nothing completed: empty, and not an error.
        got = ask([end("round-2-crit.md", rc=9)])
        self.assertEqual((got.returncode, got.stdout.strip()), (0, ""))

    def test_invalid_host_does_not_block_help(self):
        result = self.run_cli("debate.sh", "--help", DEBATE_CONDUCTOR_PM_HOST="invalid")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage:", result.stdout)
        result = self.run_cli("team-3pane.sh", "--help", DEBATE_CONDUCTOR_PM_HOST="invalid")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage:", result.stdout)

    def test_missing_login_refused_before_log_creation(self):
        result = self.run_cli("ask-critic.sh", "fixture", DEBATE_CONDUCTOR_PM_HOST="codex",
                              STUB_AUTH='{"loggedIn":false}')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.recorded(), [["auth", "status", "--json"]])
        self.assertFalse((self.workspace / ".debate-conductor").exists())

    def test_debate_missing_login_refused_before_round_invocation(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic",
                              DEBATE_CONDUCTOR_PM_HOST="codex",
                              STUB_AUTH='{"loggedIn":false}')
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.recorded(), [["auth", "status", "--json"]])
        self.assertFalse((self.workspace / ".debate-conductor").exists())

    # What a logged-in claude answers inside codex-cli 0.157's seatbelt (#127).
    SANDBOX_AUTH = dict(STUB_AUTH='{"loggedIn":false,"authMethod":"none"}', STUB_AUTH_RC="1",
                        CODEX_SANDBOX="seatbelt")
    LOGIN_LINES = [
        "debate-conductor: Claude login unverified in this environment (auth status: "
        "loggedIn=false, rc=1, CODEX_SANDBOX=seatbelt); no invocation started",
        "debate-conductor: a sandbox can hide the login (for example macOS Keychain); rerun this same "
        "command once with host approval, or choose a non-Claude model for this role. If an "
        "approved run still fails, check claude auth status in your own terminal.",
    ]

    def login_lines(self, result):
        return [line for line in result.stderr.splitlines() if line.startswith("debate-conductor: ")]

    def test_sandboxed_login_stops_each_entry_point_before_any_artifact(self):
        for script, args, env in (
                ("debate.sh", ("-n", "2", "fixture topic"), {}),
                ("ask-critic.sh", ("fixture",), {}),
                ("ask-generator.sh", ("fixture",), dict(DEBATE_GENERATOR_MODEL="claude"))):
            with self.subTest(script=script):
                self.calls.unlink(missing_ok=True)
                result = self.run_cli(script, *args, DEBATE_CONDUCTOR_PM_HOST="codex",
                                      **self.SANDBOX_AUTH, **env)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(self.login_lines(result), self.LOGIN_LINES)
                self.assertEqual(self.recorded(), [["auth", "status", "--json"]])
                self.assertFalse((self.workspace / ".debate-conductor").exists())

    def test_sandboxed_login_leaves_a_continued_debate_untouched(self):
        result = self.run_cli("debate.sh", "-n", "2", "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        first_dir = self.latest_debate()
        link = self.workspace / ".debate-conductor/log/host-test/latest-debate"
        link_target = os.readlink(link)
        ledger = (first_dir / "index.jsonl").read_bytes()
        files = sorted(p.name for p in first_dir.iterdir())
        self.calls.unlink(missing_ok=True)

        result = self.run_cli("debate.sh", "--continue-from", str(first_dir), "-n", "2",
                              "fixture topic", DEBATE_CONDUCTOR_PM_HOST="codex",
                              DEBATE_CRITIC_MODEL="claude", **self.SANDBOX_AUTH)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.login_lines(result), self.LOGIN_LINES)
        self.assertEqual(self.recorded(), [["auth", "status", "--json"]])
        self.assertEqual(os.readlink(link), link_target)
        self.assertEqual((first_dir / "index.jsonl").read_bytes(), ledger)
        self.assertEqual(sorted(p.name for p in first_dir.iterdir()), files)

    def test_invalid_host_fails_before_auth(self):
        result = self.run_cli("ask-critic.sh", "fixture", DEBATE_CONDUCTOR_PM_HOST="invalid")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(self.recorded(), [])

    def test_layout_quotes_installed_path_and_identifies_codex_pm(self):
        import shlex
        tools = self.root / "tools"
        tools.mkdir()
        # The stateful fake from tests/fake_tmux.py (#100): a one-pane window.
        fake = Path(__file__).resolve().parent / "fake_tmux.py"
        state = self.root / "tmux.json"
        state.write_text(json.dumps({"current": "%0", "next": 1, "calls": [], "fail": {},
                                     "windows": {"@0": {"options": {}, "panes": ["%0"]}}}))
        tmux = tools / "tmux"
        tmux.write_text(f"#!/bin/sh\nexec {sys.executable} {fake} \"$@\"\n")
        tmux.chmod(0o755)
        result = self.run_cli("team-3pane.sh", "--here", DEBATE_CONDUCTOR_PM_HOST="codex",
                              TMUX="fixture", PATH=str(tools) + os.pathsep + self.env["PATH"],
                              TMUX_PANE="%0", FAKE_TMUX_STATE=str(state))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Run $debate-conductor:run", result.stdout)
        calls = json.loads(state.read_text())["calls"]
        sent = [shlex.split(call[-2]) for call in calls if call[0] == "send-keys"]
        self.assertEqual(sent, [[str(self.plugin / "bin/tail-role.sh"), role] for role in ("gen", "crit")])

    def test_disjoint_skill_trees(self):
        paths = []
        for host in ("claude", "codex", "antigravity"):
            manifest = json.loads((self.plugin / f".{host}-plugin/plugin.json").read_text())
            tree = self.plugin / manifest["skills"]
            self.assertEqual({p.parent.name for p in tree.glob("*/SKILL.md")},
                             {"bootstrap", "run", "continue", "install-pm"})
            paths.append(tree.resolve())
        self.assertEqual(len(set(paths)), 3)
        self.assertFalse((self.plugin / "skills").exists(), "default scan would leak host-specific skills")

    def test_codex_skill_agents_disable_implicit_invocation(self):
        for metadata in sorted((self.plugin / "codex-skills").glob("*/agents/openai.yaml")):
            with self.subTest(metadata=metadata):
                text = metadata.read_text()
                self.assertIn("interface:\n", text)
                self.assertIn("policy:\n", text)
                self.assertIn("  allow_implicit_invocation: false\n", text)
                self.assertNotIn("version: 1\n", text)
                self.assertNotIn("agent:\n", text)

    def test_workspace_model_prompts_include_headless_exec_note_and_tool_discipline(self):
        gen = self.run_cli("ask-generator.sh", "-m", "agy", "fixture topic")
        self.assertEqual(gen.returncode, 0, gen.stderr)
        crit = self.run_cli("ask-critic.sh", "--model=agy", "fixture focus")
        self.assertEqual(crit.returncode, 0, crit.stderr)
        codex_gen = self.run_cli("ask-generator.sh", "--model=codex", "fixture topic")
        self.assertEqual(codex_gen.returncode, 0, codex_gen.stderr)

        calls = self.recorded()
        agy_gen_prompt = calls[0][-1]
        agy_crit_prompt = calls[1][-1]
        codex_gen_prompt = calls[2][-1]

        for prompt in (agy_gen_prompt, agy_crit_prompt):
            self.assertIn("## Tool discipline", prompt)
            self.assertIn("# Execution environment", prompt)
            self.assertIn("--input-format text --output-format text", prompt)
            self.assertIn("The selected CLI", prompt)
            self.assertNotIn("PM (Claude Code)", prompt)
            self.assertNotIn("routed from the PM (Claude)", prompt)
        self.assertNotIn("comes from Antigravity in response to your previous NEED RESEARCH block",
                         agy_crit_prompt)
        self.assertIn("## Tool discipline", codex_gen_prompt)
        self.assertNotIn("# Execution environment", codex_gen_prompt)

    def test_role_flag_aliases_model_label_normalization_and_round_headers(self):
        self.config.write_text(json.dumps({
            "models": {
                "kimi-code": {
                    "command": str(self.stub),
                    "args": ["-p", "{prompt}"],
                }
            },
            "roles": {},
        }))
        ctx = self.root / "ctx.md"
        ctx.write_text("REPO-CONTEXT-PAYLOAD\n")
        result = self.run_cli("debate.sh", "-n", "2", "--gen=antigravity", "--crit", "kimi",
                              "--context", str(ctx), "fixture topic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Round 1 · Generator · agy", result.stdout)
        self.assertIn("Round 2 · Critic · kimi-code", result.stdout)
        metadata = json.loads((self.latest_debate() / "models.json").read_text())
        self.assertEqual(metadata["generator"], "agy")
        self.assertEqual(metadata["critic"], "kimi-code")
        prompts = self.generator_prompts()
        self.assertEqual(len(prompts), 1)
        self.assertIn("REPO-CONTEXT-PAYLOAD", prompts[0])

        for bad_args in (("--gen=", "t"), ("--crit=", "t"), ("--context=", "t"),
                         ("t", str(ctx), "--context", str(ctx))):
            bad = self.run_cli("debate.sh", *bad_args)
            self.assertEqual(bad.returncode, 2, bad_args)

    def test_unregistered_kimi_hint_names_preset_command(self):
        result = self.run_cli("debate.sh", "-n", "2", "--crit=kimi", "fixture topic")
        self.assertEqual(result.returncode, 2)
        self.assertIn("agent-team-models preset add kimi-code", result.stderr)

    def test_until_converged_parses_kimi_prompt_block_writer_verdicts(self):
        kimi_verdict = "• ## Verdict\n  STRENGTHEN - sound.\n\n  Verdict: STRENGTHEN\n"
        result = self.run_cli("debate.sh", "--until-converged", "-n", "6", "fixture topic",
                              STUB_RESPONSE=kimi_verdict)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Converged at round 2", result.stdout)

        for non_converging in (
            "## Verdict\nRECONSIDER - not yet.\n\n    Verdict: STRENGTHEN\n",
            "## Critique\nQuoted example:\n  Verdict: STRENGTHEN\n",
        ):
            result2 = self.run_cli("debate.sh", "--until-converged", "-n", "2", "fixture topic 2",
                                   STUB_RESPONSE=non_converging)
            self.assertEqual(result2.returncode, 0, result2.stderr)
            self.assertIn("Reached round cap 2", result2.stdout)

    # ── A failed jq read in the resume and receipt paths (#297) ────────────

    def jq_shim(self, match, n=1, mode="empty", stderr=False):
        """Env that puts a jq failing (or counting) the n-th call carrying `match` first on PATH."""
        jq_bin = self.root / "jq-bin"
        jq_bin.mkdir(exist_ok=True)
        self.jq_count = self.root / "jq-count"
        write_jq_shim(jq_bin, self.jq_count, shutil.which("jq"), match, n, mode, stderr)
        return {"PATH": f"{jq_bin}{os.pathsep}{self.env['PATH']}"}

    def jq_hits(self):
        return int(self.jq_count.read_text())

    def completed_debate(self, *args):
        result = self.run_cli("debate.sh", *args, "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        return self.latest_debate()

    def test_continue_refuses_when_the_ledger_read_fails(self):
        debate = self.completed_debate("-n", "1")
        ledger = str(debate / "index.jsonl")
        # Overwriting the finished round is what the bug did; make it visible.
        (debate / "round-1-gen.md").write_text("ORIGINAL FINISHED DRAFT\n")
        for mode in ("empty", "output"):
            with self.subTest(mode=mode):
                before, calls = self.snapshot(debate), self.recorded()
                env = self.jq_shim((ledger, "-rRn", ""), mode=mode, stderr=True)
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t", **env)
                self.assertEqual(self.jq_hits(), 1)
                self.assertEqual(result.returncode, 2, result.stderr)
                # The library's line, once, and none of jq's own.
                self.assertEqual(result.stderr.count(f"debate: cannot read the attempt ledger {ledger}\n"), 1)
                self.assertNotIn("injected", result.stderr)
                self.assertNotIn("resuming from round 1", result.stderr)
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())

    def test_placeholder_cleanup_reuses_the_resume_read(self):
        result = self.run_cli("debate.sh", "-n", "4", "t", STUB_RC="9")
        self.assertNotEqual(result.returncode, 0)
        debate = self.latest_debate()
        self.assertTrue((debate / "round-4-crit.md").exists())
        env = self.jq_shim((str(debate / "index.jsonl"), "-rRn", ""), mode="count")
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        # One completion query decides the resume and the cleanup; a second read could fail
        # after this run had already written models.json and its placeholders.
        self.assertEqual(self.jq_hits(), 1)
        for name in ("round-2-crit.md", "round-3-gen.md", "round-4-crit.md"):
            self.assertFalse((debate / name).exists(), name)

    def test_receipt_is_not_published_when_a_ledger_read_fails(self):
        cases = (
            # The last round, printed and then failed: the non-empty check alone passes it.
            ("last round", ("-rRn", ""), 1, "output"),
            ("critic round", ("-rRn", "crit"), 1, "empty"),
            ("critic round", ("-rRn", "crit"), 1, "output"),
            ("critic transcript", ("-rRn", "--argjson"), 1, "output"),
        )
        for label, match, n, mode in cases:
            with self.subTest(read=label, mode=mode):
                receipt = self.receipt_path()
                # The run picks its directory itself, so the match cannot name the ledger.
                env = self.jq_shim(match, n=n, mode=mode)
                result = self.run_cli("debate.sh", "-n", "2", "t", DEBATE_RECEIPT=str(receipt), **env)
                self.assertEqual(self.jq_hits(), n)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertFalse(receipt.exists())
                self.assertFalse(self.lock_of(self.latest_debate()).is_symlink())
                if label == "critic transcript":
                    self.assertIn("debate: cannot determine the transcript of completed critic round 2\n",
                                  result.stderr)
                else:
                    self.assertIn("debate: cannot read the attempt ledger ", result.stderr)

    def models_json_refusal(self, debate):
        return (f"debate: cannot read {debate}/models.json (it must hold one JSON object); "
                "repair it or start a fresh debate\n")

    def test_rotation_read_failure_refuses_before_any_round_file_exists(self):
        result = self.run_cli("debate.sh", "--rotate", "-n", "2", "t", STUB_RC="9")
        self.assertNotEqual(result.returncode, 0)
        debate = self.latest_debate()
        self.assertTrue(json.loads((debate / "models.json").read_text())["rotate"])
        # The issue's case: models.json is the only record of --rotate.
        for f in debate.glob("round-*.md"):
            f.unlink()
        for mode in ("empty", "output"):
            with self.subTest(mode=mode):
                before, calls = self.snapshot(debate), self.recorded()
                env = self.jq_shim((str(debate / "models.json"), "rotate"), mode=mode)
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t", **env)
                self.assertEqual(self.jq_hits(), 1)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(self.models_json_refusal(debate), result.stderr)
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())

    def test_source_read_failure_refuses_continuation(self):
        debate = self.completed_debate("--rotate", "-n", "2")
        before, calls = self.snapshot(debate), self.recorded()
        # Match 1 is the rotate value, match 2 its source label.
        env = self.jq_shim((str(debate / "models.json"), "rotate"), n=2)
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t", **env)
        self.assertEqual(self.jq_hits(), 2)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(self.models_json_refusal(debate), result.stderr)
        self.assertEqual(self.snapshot(debate), before)
        self.assertEqual(self.recorded(), calls)
        self.assertFalse(self.lock_of(debate).is_symlink())

    def unknown_rotation_refusal(self, debate):
        return (f'debate: {debate}/models.json has no "rotate": true or false, and no rotated '
                'round file shows it was on; set "rotate" in it or start a fresh debate\n')

    def test_continue_refuses_when_rotation_cannot_be_known(self):
        def drop(metadata):
            del metadata["rotate"]
            return json.dumps(metadata).encode()

        def invalid_utf8_key(metadata):
            # jq replaces the byte, so the file parses and the key is not "rotate" (#311).
            del metadata["rotate"]
            return json.dumps(metadata)[:-1].encode() + b', "r\xffotate": true}'

        damage = (
            ("absent", drop),
            ("string", lambda m: json.dumps(m | {"rotate": "yes"}).encode()),
            ("null", lambda m: json.dumps(m | {"rotate": None}).encode()),
            ("invalid UTF-8 key", invalid_utf8_key),
        )
        # (label, fresh-run args, extra continue args, round files kept)
        fixtures = (
            # The issue's case: a rotated debate whose round 1 failed, no round file left.
            ("rotated, no round file", ("--rotate", "-n", "2"), (), False),
            ("rotated, no round file, --rotate passed", ("--rotate", "-n", "2"), ("--rotate",), False),
            # Unrotated round files do not show that rotation was off: refused as well.
            ("unrotated, round files kept", ("-n", "2"), (), True),
        )
        link = self.workspace / ".debate-conductor/log/host-test/latest-debate"
        selection = link.parent / "latest-debate.json"
        for fixture, fresh, extra, keep_rounds in fixtures:
            for label, rewrite in damage:
                with self.subTest(fixture=fixture, rotate=label):
                    result = self.run_cli("debate.sh", *fresh, "t", STUB_RC="9")
                    # The failed first round, not an earlier subtest's debate, is the fixture.
                    self.assertEqual(result.returncode, 9, result.stderr)
                    debate = self.latest_debate()
                    metadata = json.loads((debate / "models.json").read_text())
                    self.assertIs(metadata["rotate"], "--rotate" in fresh)
                    (debate / "models.json").write_bytes(rewrite(metadata))
                    if not keep_rounds:
                        for f in debate.glob("round-*.md"):
                            f.unlink()
                    else:
                        self.assertTrue(list(debate.glob("round-*-gen.md")))
                    # A refusal placed after stream setup would recreate this file.
                    (debate / "stream-crit.log").unlink()
                    # Another debate owns the selection, so a late refusal would move it back.
                    result = self.run_cli("debate.sh", "-n", "1", "other topic")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    link_target, selected = os.readlink(link), selection.read_bytes()
                    before, calls = self.snapshot(debate), self.recorded()

                    result = self.run_cli("debate.sh", "--continue-from", str(debate), *extra,
                                          "-n", "1", "t")
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn(self.unknown_rotation_refusal(debate), result.stderr)
                    self.assertEqual(self.snapshot(debate), before)
                    self.assertEqual(self.recorded(), calls)
                    self.assertEqual(os.readlink(link), link_target)
                    self.assertEqual(selection.read_bytes(), selected)
                    self.assertFalse(self.lock_of(debate).is_symlink())

    RESUME_NOTE = "resuming from round 1"

    def failed_first_round(self, *args, **env):
        """A debate whose round 1 failed: topic.txt saved, no completed round."""
        result = self.run_cli("debate.sh", *args, "t", STUB_RC="9", **env)
        self.assertEqual(result.returncode, 9, result.stderr)
        debate = self.latest_debate()
        self.assertEqual([r["t"] for r in self.index_records(debate)], ["start", "end"])
        self.assertTrue((debate / "topic.txt").is_file())
        return debate

    def test_a_refused_retry_of_round_one_does_not_say_it_resumes(self):
        missing = self.root / "no agy"

        def drop_rotate(debate):
            metadata = json.loads((debate / "models.json").read_text())
            del metadata["rotate"]
            (debate / "models.json").write_text(json.dumps(metadata))
            for f in debate.glob("round-*.md"):
                f.unlink()

        def forget_models(debate):
            (debate / "models.json").unlink()
            for f in debate.glob("round-*.md"):
                f.unlink()
            self.config.write_text('{"roles":')

        # (label, fresh-run args, damage, continue args, env, rc, the refusal's own line)
        cases = (
            ("context.md is a directory", ("-n", "2"), lambda d: (d / "context.md").mkdir(),
             ("-n", "1"), {}, 2, lambda d: "context.md is not a regular file"),
            ("models.json is not JSON", ("-n", "2"),
             lambda d: (d / "models.json").write_text('{"generator":'),
             ("-n", "1"), {}, 2, self.models_json_refusal),
            ("rotation unknown", ("--rotate", "-n", "2"), drop_rotate,
             ("-n", "1"), {}, 2, self.unknown_rotation_refusal),
            ("--rotate added", ("-n", "2"), lambda d: None,
             ("--rotate", "-n", "1"), {}, 2, lambda d: "--rotate cannot be added"),
            ("rotated pair changed", ("--rotate", "-n", "2"), lambda d: None,
             ("--primary-crit", "claude", "-n", "1"), {"DEBATE_CONDUCTOR_PM_HOST": "codex"}, 2,
             lambda d: "cannot change model pair"),
            ("output beyond the retry round", ("-n", "4"),
             lambda d: (d / "round-3-gen.md").write_text("kept\n"),
             ("-n", "1"), {}, 2,
             lambda d: ("debate: round-3-gen.md contains output beyond retry round 1 without "
                        "complete ledger history; start a fresh debate instead of continuing\n")),
            ("too many rounds", ("-n", "2"), lambda d: None,
             ("-n", "1000000000000000"), {}, 2,
             lambda d: self.unschedulable(1, "1000000000000000", "1000000000000000")),
            ("unknown generator", ("-n", "2"), lambda d: None,
             ("--primary-gen", "no-such-model", "-n", "1"), {}, 2,
             lambda d: "primary-gen: unknown model 'no-such-model'"),
            ("same generator and critic", ("-n", "2"), lambda d: None,
             ("--primary-crit", "agy", "-n", "1"), {}, 2,
             lambda d: "primary-gen and primary-crit must differ (both = agy)"),
            ("generator CLI missing", ("-n", "2"), lambda d: None,
             ("-n", "1"), {"AGY_CLI": str(missing)}, 2,
             lambda d: f"debate-conductor: CLI not found: {missing} (model=agy)\n"),
            ("registry config malformed", ("-n", "2"), forget_models,
             ("-n", "1"), {}, 3, lambda d: f"registry: config is not valid JSON: {self.config}"),
        )
        valid_config = self.config.read_bytes()
        for label, fresh, damage, args, env, rc, refusal in cases:
            with self.subTest(refusal=label):
                debate = self.failed_first_round(*fresh)
                try:
                    damage(debate)
                    calls = self.recorded()
                    result = self.run_cli("debate.sh", "--continue-from", str(debate), *args, "t", **env)
                finally:
                    self.config.write_bytes(valid_config)
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertIn(refusal(debate), result.stderr)
                self.assertNotIn(self.RESUME_NOTE, result.stderr)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())

    def test_a_round_one_retry_that_cannot_start_does_not_say_it_resumes(self):
        # begin_attempt writes the stream header, then the ledger start record;
        # either failing ends the run before the generator is called.
        self.inject_debate_hooks(r'''
eval "real_$(declare -f index_append)"
index_append() {
  case "$FAULT_STAGE:$1" in start:*'"t":"start"'*) return 1 ;; esac
  real_index_append "$@"
}
eval "real_$(declare -f stream_header)"
stream_header() {
  if [ "$FAULT_STAGE" = header ]; then
    echo "fault: stream header $1 $2" >&2
    return 1
  fi
  real_stream_header "$@"
}
''')
        # The header fault names the attempt it stopped, so an earlier failure
        # cannot pass for it.
        for stage, line in (("start", "debate: cannot record attempt start"),
                            ("header", "fault: stream header gen <!-- debate-round: 1 gen agy id=")):
            with self.subTest(stage=stage):
                debate = self.failed_first_round("-n", "2", FAULT_STAGE="none")
                calls = self.recorded()
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t",
                                      FAULT_STAGE=stage)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(line, result.stderr)
                self.assertNotIn(self.RESUME_NOTE, result.stderr)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())
                # Three rounds, so a second generator round would repeat the note.
                retry = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "3", "t",
                                     FAULT_STAGE="none")
                self.assertEqual(retry.returncode, 0, retry.stderr)
                self.assertEqual(retry.stderr.count(
                    f"debate: no completed round in {debate}; resuming from round 1\n"), 1, retry.stderr)
                self.assertEqual(self.index_records(debate)[-1]["round"], 3)

    def test_unreadable_models_json_refuses_continuation(self):
        debate = self.completed_debate("-n", "1")
        for label, text in (("empty", ""), ("whitespace", " \n\t\n"), ("not JSON", '{"generator":'),
                            ("two documents", "{} {}"), ("not an object", "[1]")):
            with self.subTest(models=label):
                (debate / "models.json").write_text(text)
                before, calls = self.snapshot(debate), self.recorded()
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(self.models_json_refusal(debate), result.stderr)
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)

    def test_wrong_typed_sources_keep_the_fallback_label(self):
        # Compatibility: valid JSON with a wrong-typed field falls back, before and after #297.
        debate = self.completed_debate("-n", "1")
        metadata = json.loads((debate / "models.json").read_text())
        metadata["sources"] = []
        (debate / "models.json").write_text(json.dumps(metadata))
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        sources = json.loads((debate / "models.json").read_text())["sources"]
        self.assertEqual((sources["generator"], sources["critic"]), ("metadata", "metadata"))

    def library(self, shell, call, **env):
        lib = self.plugin / "lib" / "index.sh"
        script = f"set -euo pipefail; . '{lib}'; {call}"
        return process_group.run([shell, "-c", script, "bash"], env=self.env | env, stdin=subprocess.DEVNULL,
                                 text=True, capture_output=True, timeout=20)

    def test_ledger_readers_report_a_failed_read(self):
        debate = self.completed_debate("-n", "2")
        ledger = str(debate / "index.jsonl")
        for shell in SHELLS:
            for mode in ("empty", "output"):
                with self.subTest(reader="last_completed_round", shell=shell, mode=mode):
                    env = self.jq_shim(ledger, mode=mode, stderr=True)
                    r = self.library(shell, f'rc=0; out="$(last_completed_round "{debate}")" || rc=$?; '
                                            'printf "%s|%s" "$rc" "$out"', **env)
                    self.assertEqual(self.jq_hits(), 1)
                    self.assertEqual(r.stdout, "2|")
                    self.assertEqual(r.stderr, f"debate: cannot read the attempt ledger {ledger}\n")
                with self.subTest(reader="round_is_complete", shell=shell, mode=mode):
                    env = self.jq_shim(ledger, mode=mode)
                    r = self.library(shell, f'rc=0; round_is_complete "{debate}" 1 || rc=$?; printf "%s" "$rc"',
                                     **env)
                    self.assertEqual(self.jq_hits(), 1)
                    self.assertEqual(r.stdout, "2")

    def test_completed_rounds_lists_rounds_and_fails_closed(self):
        debate = self.completed_debate("-n", "2")
        ledger = str(debate / "index.jsonl")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                r = self.library(shell, f'completed_rounds "{debate}"; completed_rounds "{debate}" crit')
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "1\n2\n2\n", ""))
                env = self.jq_shim(ledger, mode="output")
                r = self.library(shell, f'rc=0; out="$(completed_rounds "{debate}")" || rc=$?; '
                                        'printf "%s|%s" "$rc" "$out"', **env)
                self.assertEqual(r.stdout, "2|")

    # ── A completed round the callers cannot read as a decimal (#313) ──────

    def ledger_of(self, name, rounds):
        """A debate dir whose ledger holds one rc=0 gen end per round, each written as raw JSON text."""
        debate = self.root / name
        debate.mkdir()
        (debate / "index.jsonl").write_text("".join(
            f'{{"v":1,"t":"end","id":"x","round":{r},"role":"gen","file":"f.md","rc":0}}\n' for r in rounds))
        return debate

    def raw_print(self, literal):
        return subprocess.run(["jq", "-r", ".r"], input=f'{{"r":{literal}}}', text=True,
                              capture_output=True, check=True).stdout.rstrip("\n")

    def rounds_read(self, shell, debate):
        r = self.library(shell, f'rc=0; out="$(completed_rounds "{debate}")" || rc=$?; printf "%s|%s" "$rc" "$out"; '
                                f'rc=0; round_is_complete "{debate}" 10 || rc=$?; printf "|%s" "$rc"')
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, r.stderr

    def test_completed_rounds_accept_only_plain_decimal_rounds(self):
        good = ["1", "2", "10", "1e0", "999999999999999"]
        expected = "1\n1\n2\n10\n999999999999999"
        refusal = ("debate: {}/index.jsonl has a completed round that is not a decimal integer "
                   "from 1 to 999999999999999\n")
        # Refused by every jq: not positive, not an integer, or 16 digits however it is printed.
        portable = ["2.5", "0", "-1", "1000000000000000", "9007199254740993", "1e15"]
        # Printed in their own spelling by jq 1.7 (refused), as a plain decimal by jq 1.6 (read).
        spelled = ["1e1", "2.0", "1.00000000000000001"]
        cases = [("good", good, expected), ("string round", good + ['"3"'], expected)]
        cases += [(f"portable {v}", good + [v], None) for v in portable]
        # Alone, so the refused round is the first line of the output, not a later one.
        cases.append(("portable 0 alone", ["0"], None))
        for v in spelled:
            text = self.raw_print(v)
            plain = text.isdigit() and not text.startswith("0") and len(text) <= 15
            lines = sorted(expected.split("\n") + [text], key=int) if plain else None
            cases.append((f"spelled {v} -> {text}", good + [v], "\n".join(lines) if plain else None))
        for i, (label, rounds, want) in enumerate(cases):
            debate = self.ledger_of(f"ledger {i}", rounds)
            for shell in SHELLS:
                with self.subTest(case=label, shell=shell):
                    out, err = self.rounds_read(shell, debate)
                    if want is None:
                        self.assertEqual((out, err), ("2||2", refusal.format(debate) * 2))
                    else:
                        self.assertEqual((out, err), (f"0|{want}|0", ""))

    def test_continue_refuses_a_non_integral_completed_round(self):
        debate = self.completed_debate("-n", "2")
        ledger = debate / "index.jsonl"
        text = ledger.read_text()
        self.assertIn('"round":2,', text)
        ledger.write_text(text.replace('"round":2,', '"round":2.5,'))
        before, calls = self.snapshot(debate), self.recorded()
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "1", "t")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr.count(f"debate: {ledger} has a completed round that is not a decimal "
                                             "integer from 1 to 999999999999999\n"), 1, result.stderr)
        self.assertEqual(self.snapshot(debate), before)
        self.assertEqual(self.recorded(), calls)
        self.assertFalse(self.lock_of(debate).is_symlink())

    # ── Rounds from 1000000 on, which macOS seq prints as 1e+06 (#321) ─────

    def debate_at_999999(self, *args):
        """A finished 3-round debate whose round 3 (a gen round) is moved to round 999999.

        Rounds 3 and 999999 are both r % 4 == 3, so a rotated debate keeps the same model."""
        debate = self.completed_debate(*args, "-n", "3")
        [old] = debate.glob("round-3-gen*.md")
        new = debate / old.name.replace("round-3-", "round-999999-", 1)
        text = old.read_text()
        self.assertTrue(text.startswith("<!-- debate-round: 3 gen "), text[:80])
        new.write_text(text.replace("<!-- debate-round: 3 ", "<!-- debate-round: 999999 ", 1))
        old.unlink()
        ledger = debate / "index.jsonl"
        lines, moved = [], []
        for line in ledger.read_text().splitlines():
            record = json.loads(line)
            if record.get("round") == 3:
                self.assertEqual(record["file"], old.name)
                record.update(round=999999, file=new.name)
                moved.append((record["t"], record["role"], record.get("rc")))
            lines.append(json.dumps(record, separators=(",", ":")) + "\n")
        # Exactly round 3's one attempt: its start and its successful end.
        self.assertEqual(moved, [("start", "gen", None), ("end", "gen", 0)])
        ledger.write_text("".join(lines))
        return debate

    def ends(self, debate):
        return [(e["round"], e["role"], e["file"]) for line in (debate / "index.jsonl").read_text().splitlines()
                if (e := json.loads(line)).get("t") == "end" and e["rc"] == 0]

    def test_padded_decimal_counts(self):
        for padded, expected in (("008", 8), ("010", 10)):
            fresh = self.run_cli("debate.sh", "-n", padded, "topic")
            self.assertEqual(fresh.returncode, 0, fresh.stderr)
            debate = self.latest_debate()
            self.assertEqual(len(self.ends(debate)), expected)
            resumed = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", padded, "topic")
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(len(self.ends(debate)), 2 * expected)
            for args in ((), ("--continue-from", str(debate))):
                self.assertEqual(self.run_cli("debate.sh", *args, "-n", "0", "topic").returncode, 2)

    def test_continue_runs_rounds_from_1000000(self):
        for rotate in ((), ("--rotate",)):
            with self.subTest(rotate=rotate):
                debate = self.debate_at_999999(*rotate)
                [first] = debate.glob("round-1-gen*.md")
                model = first.name[len("round-1-gen"):-len(".md")]  # "" or "-<primary gen>"
                receipt = self.root / f"receipt{len(rotate)}.json"
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", *rotate, "t",
                                      DEBATE_RECEIPT=str(receipt))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(receipt.read_text())["last_round"], 1000001)
                crit, gen = f"round-1000000-crit{model}.md", f"round-1000001-gen{model}.md"
                self.assertEqual(self.ends(debate)[-2:], [(1000000, "crit", crit), (1000001, "gen", gen)])
                self.assertGreater((debate / crit).stat().st_size, 0)
                self.assertGreater((debate / gen).stat().st_size, 0)
                self.assertEqual([f.name for f in debate.iterdir() if "e+" in f.name], [])

    def test_continue_past_1000000_checks_the_scheduled_cli_first(self):
        debate = self.debate_at_999999()
        missing = self.root / "no codex"
        before, calls = self.snapshot(debate), self.recorded()
        # Round 1000000 is the critic's (codex).
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", "t", CODEX_CLI=str(missing))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr.count(f"debate-conductor: CLI not found: {missing} (model=codex)\n"), 1,
                         result.stderr)
        self.assertEqual(self.snapshot(debate), before)
        self.assertEqual(self.recorded(), calls)

    def test_failed_continue_past_1000000_leaves_its_scheduled_placeholder(self):
        debate = self.debate_at_999999()
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", "2", "t", STUB_RC="1")
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.ends(debate)[-1][0], 999999)
        # Round 1000000 was attempted and failed, so the run got past the placeholders.
        records = [json.loads(line) for line in (debate / "index.jsonl").read_text().splitlines()]
        self.assertEqual([(e["t"], e["round"], e["role"], e.get("rc", 0) != 0) for e in records[-2:]],
                         [("start", 1000000, "crit", False), ("end", 1000000, "crit", True)])
        # Round 1000001 never ran; its placeholder marks it as this run's.
        self.assertEqual((debate / "round-1000001-gen.md").read_bytes(), b"")

    def test_converged_continue_past_1000000_removes_its_placeholders(self):
        debate = self.debate_at_999999()
        result = self.run_cli("debate.sh", "--continue-from", str(debate), "--until-converged", "-n", "4", "t")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Converged at round 1000000", result.stdout)
        self.assertEqual(self.ends(debate)[-1], (1000000, "crit", "round-1000000-crit.md"))
        self.assertEqual(sorted(f.name for f in debate.glob("round-100000[0-9]-*")), ["round-1000000-crit.md"])

    def test_rounds_past_the_shell_integer_range_are_refused(self):
        raw = "ROUNDS must be at most 9223372036854775807 (got: {})\n"
        logs = self.workspace / ".debate-conductor/log/host-test"
        for n in ("9223372036854775808", "18446744073709551617"):
            with self.subTest(fresh=n):
                result = self.run_cli("debate.sh", "-n", n, "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr, raw.format(n))
                self.assertFalse(logs.exists() and any(logs.glob("debate-*")))
                self.assertEqual(self.recorded(), [])
        debate = self.completed_debate("-n", "3")
        wrap = self.unschedulable(4, 3 + 9223372036854775807 - 2 ** 64, "9223372036854775807")
        for n, want in (("9223372036854775807", wrap), ("18446744073709551617", raw.format("18446744073709551617"))):
            with self.subTest(continued=n):
                before, calls = self.snapshot(debate), self.recorded()
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", n, "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr, want)
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())

    @staticmethod
    def unschedulable(start, end, n):
        return (f"debate: cannot schedule rounds {start}..{end} (-n {n} is too large: "
                "the last round can be at most 999999999999999)\n")

    def test_rounds_the_ledger_cannot_read_back_are_not_scheduled(self):
        # The ledger reader refuses a completed round above 999999999999999, so a
        # round past it, once written, would make the debate impossible to continue.
        logs = self.workspace / ".debate-conductor/log/host-test"
        result = self.run_cli("debate.sh", "-n", "1000000000000000", "t")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr, self.unschedulable(1, "1000000000000000", "1000000000000000"))
        self.assertFalse(logs.exists() and any(logs.glob("debate-*")))
        self.assertEqual(self.recorded(), [])
        debate = self.debate_at_999999()
        ledger = debate / "index.jsonl"
        ledger.write_text(ledger.read_text().replace('"round":999999,', '"round":999999999999999,'))
        for n in ("1", "2"):
            with self.subTest(n=n):
                before, calls = self.snapshot(debate), self.recorded()
                result = self.run_cli("debate.sh", "--continue-from", str(debate), "-n", n, "t")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stderr, self.unschedulable(
                    "1000000000000000", 999999999999999 + int(n), n))
                self.assertEqual(self.snapshot(debate), before)
                self.assertEqual(self.recorded(), calls)
                self.assertFalse(self.lock_of(debate).is_symlink())

    def test_the_cli_preflight_does_not_walk_the_whole_range(self):
        # The highest -n the ledger allows: a preflight that listed every round
        # would not finish inside run_cli's 20 s timeout.
        missing = self.root / "no agy"
        result = self.run_cli("debate.sh", "-n", "999999999999999", "t", AGY_CLI=str(missing))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stderr.count(f"debate-conductor: CLI not found: {missing} (model=agy)\n"), 1,
                         result.stderr)
        self.assertEqual(self.recorded(), [])

    def test_the_cli_preflight_reaches_the_fourth_rotated_round(self):
        # Rotated, the primary generator is the critic only in rounds r % 4 == 0:
        # here claude runs as critic first in round 4, through CRITIC_CLI.
        critic = self.root / "logged out claude"
        critic.write_text("#!/bin/sh\necho '{\"loggedIn\":false}'\nexit 1\n")
        critic.chmod(0o755)
        result = self.run_cli("debate.sh", "--rotate", "--gen=claude", "--crit=codex", "-n", "4", "t",
                              DEBATE_CONDUCTOR_PM_HOST="codex", CRITIC_CLI=str(critic))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("debate-conductor: Claude login unverified in this environment "
                      "(auth status: loggedIn=false, rc=1", result.stderr)
        self.assertEqual(self.recorded(), [["auth", "status", "--json"]])  # round 1's generator check only
        self.assertFalse((self.workspace / ".debate-conductor").exists())

    def test_zero_padded_rounds_on_a_fresh_debate_count_in_decimal(self):
        debate = self.completed_debate("-n", "010")
        self.assertEqual([(r, role) for r, role, _ in self.ends(debate)],
                         [(r, "gen" if r % 2 else "crit") for r in range(1, 11)])

    def test_doctor_smoke_fails_when_its_ledger_read_fails(self):
        tools = self.root / "tools"
        tools.mkdir()
        for name in ("tmux", "agy", "codex", "claude"):
            tool = tools / name
            tool.write_text("#!/usr/bin/env sh\nexit 0\n")
            tool.chmod(0o755)
        # Printed and then failed: a smoke check that ignores the status would pass.
        env = self.jq_shim(("-rRn", ""), mode="output")
        result = process_group.run(
            [str(self.plugin / "bin" / "debate-conductor-doctor.sh")],
            cwd=self.workspace,
            env=self.env | {"PATH": str(tools) + os.pathsep + env["PATH"]},
            input="", text=True, capture_output=True, timeout=120)
        self.assertGreaterEqual(self.jq_hits(), 1)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("(ledger read failed)", result.stdout)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="debate-policy-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        spec = importlib.util.spec_from_file_location("install_pm", PLUGIN / "bin/install-pm.py")
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_preserves_other_content_mode_and_is_idempotent(self):
        target = self.root / "AGENTS.md"
        prefix, suffix = b"project rules\r\n\r\n", b"\r\nother rules\r\n"
        target.write_bytes(prefix + b"<!-- BEGIN debate-conductor PM policy -->\nold\n<!-- END debate-conductor PM policy -->" + suffix)
        target.chmod(0o640)
        claude = self.root / "CLAUDE.md"
        claude.write_text("existing Claude rules")
        self.module.install(self.root, "codex")
        first = target.read_bytes()
        self.assertTrue(first.startswith(prefix))
        self.assertTrue(first.endswith(suffix))
        self.assertEqual(target.stat().st_mode & 0o777, 0o640)
        self.module.install(self.root, "codex")
        self.assertEqual(first, target.read_bytes())
        self.assertEqual(claude.read_text(), "existing Claude rules")

    def test_append_and_create_for_selected_host(self):
        agents = self.root / "AGENTS.md"
        agents.write_text("existing rules")
        self.module.install(self.root, "codex")
        self.assertTrue(agents.read_text().startswith("existing rules\n\n"))
        self.module.install(self.root, "claude")
        self.assertTrue((self.root / "CLAUDE.md").exists())

    def test_agy_policy_preserves_other_hosts_and_is_idempotent(self):
        agents = self.root / "AGENTS.md"
        agents.write_text("Codex project rules")
        self.module.install(self.root, "agy")
        target = self.root / "GEMINI.md"
        first = target.read_bytes()
        self.module.install(self.root, "agy")
        self.assertEqual(target.read_bytes(), first)
        self.assertEqual(agents.read_text(), "Codex project rules")
        self.assertFalse((self.root / "CLAUDE.md").exists())

    def test_malformed_markers_leave_file_unchanged(self):
        begin = "<!-- BEGIN debate-conductor PM policy -->"
        end = "<!-- END debate-conductor PM policy -->"
        for old in (begin, end, end + begin, begin + begin + end):
            with self.subTest(old=old):
                target = self.root / "AGENTS.md"
                target.write_text(old)
                with self.assertRaises(ValueError):
                    self.module.install(self.root, "codex")
                self.assertEqual(target.read_text(), old)

    def test_symlink_target_is_not_followed(self):
        other = self.root / "other.md"
        other.write_text("other policy")
        (self.root / "AGENTS.md").symlink_to(other)
        with self.assertRaises(ValueError):
            self.module.install(self.root, "codex")
        self.assertEqual(other.read_text(), "other policy")


if __name__ == "__main__":
    unittest.main()
