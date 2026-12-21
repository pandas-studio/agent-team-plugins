"""The capture mode is decided once per run (#299).

A model's capture mode is native when it defines final_args (the CLI writes its
own final answer) and stdout otherwise. The models config is read again on every
registry query, so a config edited while a run is going must not make the run
launch the CLI one way and read its answer the other way. Each test edits the
config at one point of the run: while the CLI runs (the stub does it), or just
after the run decided its mode and before the launch (a jq shim does it at the
first capture-mode read).
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
import unittest

import test_dev_trio_hosts as dev_hosts
from test_registry_template_status import (LibraryFixture, QUERY, REAL_JQ, REGISTRY_COPIES,
                                           SHELLS)
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parents[1]
OLD = "old answer from an earlier run\n"
GUARD = ("registry: model 'm' has no final_args template with {final}, so it cannot capture its final "
         "natively (its definition has none, or the models config changed after this run chose native "
         "capture); nothing was started\n")
# The definition rule's reason for a non-empty final_args without {final} (#330).
NO_FINAL = ("registry: model 'm' has a final_args template with no {final}, so the CLI is never told "
            "where to write its final answer; add {final} where that path belongs, or remove final_args\n")


def model(stub, native=True, final_args=None):
    d = {"command": str(stub), "prompt_via": "stdin", "args": ["exec", "-"]}
    if native:
        d["final_args"] = final_args or ["exec", "--output-last-message", "{final}", "-"]
    return d


def config(**models):
    return json.dumps({"models": models, "roles": {}})


class LibraryCases(LibraryFixture):
    def setUp(self):
        super().setUp()
        # Leaves a marker on entry, writes `native-answer` after
        # --output-last-message, prints `streamed-answer`, then replaces the
        # models config with $NEW_CONFIG when that is set.
        self.stub.write_text(
            "#!/bin/sh\n"
            f": > {shlex.quote(str(self.marker))}\n"
            f"printf '%s\\n' \"$*\" > {shlex.quote(str(self.root / 'argv'))}\n"
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = --output-last-message ]; then printf native-answer > "$2"; fi\n'
            "  shift\n"
            "done\n"
            "cat >/dev/null\n"
            "echo streamed-answer\n"
            'if [ -n "${NEW_CONFIG:-}" ]; then cp "$NEW_CONFIG" "$AGENT_TEAM_MODELS_CONFIG"; fi\n')
        self.answer = self.root / "answer"
        self.new = self.root / "new-config.json"

    def start(self, first, then):
        self.config.write_text(first)
        self.new.write_text(then)
        self.marker.unlink(missing_ok=True)
        self.answer.unlink(missing_ok=True)
        (self.root / "argv").unlink(missing_ok=True)

    def rewrite_at_first_capture_read(self):
        """A jq shim that copies the new config over the old one at the first
        capture-mode read. That read itself still sees the old definition (it
        arrives on stdin), so the run decides by the old config and launches
        under the new one."""
        flag = self.root / "rewritten"
        flag.unlink(missing_ok=True)
        shim = self.bin / "jq"
        shim.write_text(
            "#!/bin/sh\n"
            "q=; f=\n"
            f'for a in "$@"; do [ "$a" = {shlex.quote(QUERY)} ] && q=1; [ "$a" = final_args ] && f=1; done\n'
            f'if [ -n "$q" ] && [ -n "$f" ] && [ ! -e {shlex.quote(str(flag))} ]; then\n'
            f"  cp {shlex.quote(str(self.new))} {shlex.quote(str(self.config))} && : > {shlex.quote(str(flag))}\n"
            "fi\n"
            f'exec {shlex.quote(REAL_JQ)} "$@"\n')
        shim.chmod(0o755)
        self.addCleanup(shim.unlink, missing_ok=True)
        return flag

    def answer_call(self, shell, plugin):
        return self.lib(shell, plugin, f'registry_run_answer m P {shlex.quote(str(self.answer))}; echo "rc=$?"',
                        NEW_CONFIG=str(self.new))

    # T1
    def test_a_native_answer_is_kept_when_final_args_goes_away_mid_run(self):
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    self.start(config(m=model(self.stub)), config(m=model(self.stub, native=False)))
                    r = self.answer_call(shell, plugin)
                    self.assertTrue(self.marker.exists(), "the CLI was not started")
                    self.assertEqual(self.config.read_text(), self.new.read_text())
                    self.assertEqual((r.stdout, self.answer.read_text()),
                                     ("streamed-answer\nrc=0\n", "native-answer"), r.stderr)

    # T2
    def test_a_stdout_answer_is_kept_when_final_args_appears_mid_run(self):
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    self.start(config(m=model(self.stub, native=False)), config(m=model(self.stub)))
                    r = self.answer_call(shell, plugin)
                    self.assertEqual(self.config.read_text(), self.new.read_text())
                    self.assertEqual((self.root / "argv").read_text(), "exec -\n")
                    self.assertEqual((r.stdout, self.answer.read_text()),
                                     ("streamed-answer\nrc=0\n", "streamed-answer\n"), r.stderr)

    # T2b
    def test_a_native_run_whose_template_changed_before_launch_starts_nothing(self):
        # The guard scans with the loop variable `a`. A caller's `a` holding
        # "{final}" must not stand in for an empty template (#299 review R2):
        # given as an assignment on the call, it is in the function's temporary
        # environment, whose value bash 3.2 hands to a `local a` declared
        # without one.
        # A non-empty final_args without {final} breaks the definition rule
        # (#330), so registry_resolve_command refuses it, with the rule's
        # reason, before the guard is reached.
        cases = (("final_args removed", model(self.stub, native=False), "", GUARD),
                 ("final_args removed, a={final} on the call", model(self.stub, native=False), "a='{final}' ",
                  GUARD),
                 ("{final} removed", model(self.stub, final_args=["exec", "-"]), "", NO_FINAL))
        for label, then, prefix, diagnostic in cases:
            for shell in SHELLS:
                for plugin in REGISTRY_COPIES:
                    with self.subTest(case=label, shell=shell, plugin=plugin):
                        self.start(config(m=model(self.stub)), config(m=then))
                        self.answer.write_text(OLD)
                        flag = self.rewrite_at_first_capture_read()
                        r = self.lib(shell, plugin,
                                     f'{prefix}registry_run_answer m P {shlex.quote(str(self.answer))}; echo "rc=$?"',
                                     NEW_CONFIG=str(self.new))
                        self.assertTrue(flag.exists(), "the config was not rewritten")
                        self.assertEqual(self.config.read_text(), self.new.read_text())
                        self.assertFalse(self.marker.exists(), "the CLI was started")
                        self.assertEqual((r.stdout, r.stderr), ("rc=3\n", diagnostic))
                        self.assertEqual(self.answer.read_text(), OLD)

    def test_a_stable_final_args_without_final_is_refused_with_its_reason(self):
        # No config edit: a native run of a final_args with no {final} would
        # leave no answer, so the definition rule refuses it (#330), here in
        # registry_run_answer's registry_check_model, before the capture mode
        # is chosen.
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    stable = config(m=model(self.stub, final_args=["exec", "-"]))
                    self.start(stable, stable)
                    self.answer.write_text(OLD)
                    r = self.lib(shell, plugin, f'registry_run_answer m P {shlex.quote(str(self.answer))}; echo "rc=$?"')
                    self.assertFalse(self.marker.exists(), "the CLI was started")
                    self.assertEqual((r.stdout, r.stderr), ("rc=3\n", NO_FINAL))
                    self.assertEqual(self.answer.read_text(), OLD)

    def test_a_native_run_leaves_a_callers_exported_variables_alone(self):
        # The guard adds no local: one would inherit a caller's export (#299 review).
        self.stub.write_text(self.stub.read_text().replace(
            "cat >/dev/null\n", f"cat >/dev/null\nprintf '%s' \"${{native-unset}}\" > {shlex.quote(str(self.root / 'env'))}\n"))
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    self.start(config(m=model(self.stub)), config(m=model(self.stub)))
                    r = self.lib(shell, plugin, f'registry_run_answer m P {shlex.quote(str(self.answer))}; echo "rc=$?"',
                                 native="caller")
                    self.assertEqual(r.stdout, "streamed-answer\nrc=0\n", r.stderr)
                    self.assertEqual((self.root / "env").read_text(), "caller")

    # T2c
    def test_an_env_command_named_like_the_runs_own_state_still_resolves_to_its_export(self):
        override = self.bin / "override-cli"
        override.write_text(self.stub.read_text().replace(str(self.marker), str(self.root / "override-ran")))
        override.chmod(0o755)
        # (call, native model?, expected answer): both capture modes of
        # registry_run_answer, and registry_run_native directly.
        calls = (("registry_run_answer m P {a}", True, "native-answer"),
                 ("registry_run_answer m P {a}", False, "streamed-answer\n"),
                 ("registry_run_native m P {a}", True, "native-answer"))
        for name in ("inspect", "mode"):
            for shell in SHELLS:
                for plugin in REGISTRY_COPIES:
                    for call, native, answer in calls:
                        with self.subTest(name=name, shell=shell, plugin=plugin, call=call.split()[0], native=native):
                            d = model(self.bin / "no-such-cli", native=native)
                            d["env_command"] = name
                            self.start(config(m=d), config(m=d))
                            (self.root / "override-ran").unlink(missing_ok=True)
                            r = self.lib(shell, plugin, call.format(a=shlex.quote(str(self.answer))) + '; echo "rc=$?"',
                                         **{name: str(override)})
                            self.assertEqual(r.stdout, "streamed-answer\nrc=0\n", r.stderr)
                            self.assertTrue((self.root / "override-ran").exists())
                            self.assertEqual(self.answer.read_text(), answer)

    # T2d: the callers that decide the mode themselves.
    def test_debate_and_trio_native_runs_whose_template_changed_before_launch_start_nothing(self):
        final = self.root / "final"
        raw = self.root / "raw.log"
        calls = [("debate-conductor", f"debate_run_answer m P {shlex.quote(str(raw))}", ("answer.sh",), {})]
        calls += [(p, f"echo P | trio_stage_model m {shlex.quote(str(final))}", ("model-stage.sh",),
                   {"PLUGIN_ROOT": str(ROOT / p)}) for p in ("ralph-trio", "spec-trio")]
        for plugin, call, extra, env in calls:
            for shell in SHELLS:
                with self.subTest(plugin=plugin, shell=shell):
                    self.start(config(m=model(self.stub)), config(m=model(self.stub, native=False)))
                    raw.unlink(missing_ok=True)
                    flag = self.rewrite_at_first_capture_read()
                    r = self.lib(shell, plugin, call + '; echo "rc=$?"', extra=extra, **env)
                    self.assertTrue(flag.exists(), "the config was not rewritten")
                    self.assertEqual(self.config.read_text(), self.new.read_text())
                    self.assertFalse(self.marker.exists(), "the CLI was started")
                    self.assertEqual(r.stdout, "rc=3\n", r.stderr)
                    # The debate answer keeps registry diagnostics in its raw log.
                    seen = raw.read_text() if plugin == "debate-conductor" else r.stderr
                    self.assertIn(GUARD, seen)


class ReviewerCases(unittest.TestCase):
    setUp = dev_hosts.HostTests.setUp
    recorded = dev_hosts.HostTests.recorded
    reset_run_state = dev_hosts.HostTests.reset_run_state

    def review(self, shell, *args, **env):
        result = process_group.run(
            [shell, str(self.plugin / "bin/ask-reviewer.sh"), "--summary", *args, "q"],
            cwd=self.workspace, input="", text=True, capture_output=True, timeout=30,
            env=self.env | {"STUB_NO_FINAL": "1", "STUB_CONFIG_PATH": str(self.config)} | env)
        return result, json.loads(result.stdout)

    # T3
    def test_a_native_review_is_not_built_from_the_transcript_when_final_args_goes_away(self):
        shadow = config(codex=model(self.stub, native=False))
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.reset_run_state()
                r, summary = self.review(shell, STUB_WRITE_CONFIG=shadow)
                self.assertEqual(self.config.read_text(), shadow)
                self.assertIn("--output-last-message", self.recorded()[-1])
                self.assertEqual((r.returncode, summary["result"]["status"]), (3, "parse-failed"), r.stderr)
                self.assertFalse(Path(summary["paths"]["final"]).exists())

    def test_a_malformed_final_args_gets_the_definition_rule_on_every_pm_host(self):
        bad = model(self.stub)
        bad["final_args"] = True
        for shell in SHELLS:
            for host in ("claude", "codex"):
                with self.subTest(shell=shell, pm_host=host):
                    self.reset_run_state(config(codex=bad))
                    r = process_group.run(
                        [shell, str(self.plugin / "bin/ask-reviewer.sh"), "--model", "codex", "q"],
                        cwd=self.workspace, input="",
                        text=True, capture_output=True, timeout=30, env=self.env | {"DEV_TRIO_PM_HOST": host})
                    self.assertEqual(r.returncode, 3, r.stderr)
                    self.assertEqual(self.recorded(), [])
                    self.assertIn("registry: model 'codex' has a final_args template that is not an array of strings\n",
                                  r.stderr)
                    self.assertNotIn("cannot read the final_args", r.stderr)

    # T4
    def test_a_stdout_review_is_built_from_the_transcript_when_final_args_appears(self):
        first = config(plain=model(self.stub, native=False))
        then = config(plain=model(self.stub))
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.reset_run_state(first)
                r, summary = self.review(shell, "--model", "plain", STUB_WRITE_CONFIG=then)
                self.assertEqual(self.config.read_text(), then)
                call = self.recorded()[-1]
                self.assertEqual(call[:call.index("<stdin>")], ["exec", "-"])
                self.assertEqual((r.returncode, summary["result"]["status"]), (0, "ok"), r.stderr)


if __name__ == "__main__":
    unittest.main()
