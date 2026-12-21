"""An unreadable workspace_args or final_args is an error, not "the model has none" (#296).

`registry_has_workspace` and `registry_has_final` return 0, 1, or 3 when the
template cannot be read. Every caller tests them with `if`, where 1 and 3 look
alike, so each one tells them apart in its else branch. Each test here fails the
predicate's own jq read for one field, at the call that site makes, and checks
that the site does not take the "no template" branch.
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

import test_debate_conductor_hosts as debate_hosts
import test_dev_trio_hosts as dev_hosts

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
CLI_COPIES = ("dev-trio", "debate-conductor")
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))
QUERY = "((.[$f] // []) | length) > 0"
REAL_JQ = shutil.which("jq")
INJECTED = "jq: error: injected\n"


def write_jq_shim(bin_dir, counter, field, n=1, mode="empty", noisy=False, after=None, started=None):
    """Fail the n-th predicate read of `field` (n=0 only counts them). With `after`, a read is failed
    (and counted) only once that file holds a line naming "exec": the decision is
    taken when jq runs, so a hit proves the read came after the model started.
    `started` does the same for a marker file the model creates on entry."""
    counter.write_text("0")
    real, c = shlex.quote(REAL_JQ), shlex.quote(str(counter))
    # "false" answers the predicate as if the template had just been removed:
    # a models config edited between two reads of the same run.
    fail = {"empty": "exit 1", "output": f'{real} "$@"; exit 1',
            "false": "cat >/dev/null; echo false; exit 0"}[mode]
    if noisy:
        fail = f"printf %s {shlex.quote(INJECTED)} >&2; " + fail
    gate = f'[ -n "$q" ] && [ -n "$f" ]'
    if after is not None:
        gate += f' && grep -q \'"exec"\' {shlex.quote(str(after))} 2>/dev/null'
    if started is not None:
        gate += f' && [ -e {shlex.quote(str(started))} ]'
    shim = bin_dir / "jq"
    shim.write_text(
        "#!/bin/sh\n"
        "q=; f=\n"
        f'for a in "$@"; do [ "$a" = {shlex.quote(QUERY)} ] && q=1; [ "$a" = {shlex.quote(field)} ] && f=1; done\n'
        f"if {gate}; then\n"
        f"  k=$(($(cat {c}) + 1)); echo \"$k\" > {c}\n"
        f'  if [ "$k" = {int(n)} ]; then {fail}; fi\n'
        "fi\n"
        f'exec {real} "$@"\n')
    shim.chmod(0o755)


class LibraryFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="registry-template-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.counter = self.root / "jq-count"
        self.marker = self.root / "started"
        self.config = self.root / "models.json"
        # A stub CLI that leaves a marker on entry, prints a fixed answer, and
        # writes `final-bytes` to the path after --output-last-message.
        self.stub = self.bin / "stub-cli"
        self.stub.write_text(
            "#!/bin/sh\n"
            f": > {shlex.quote(str(self.marker))}\n"
            'while [ "$#" -gt 0 ]; do\n'
            '  if [ "$1" = --output-last-message ]; then printf final-bytes > "$2"; fi\n'
            "  shift\n"
            "done\n"
            "cat >/dev/null\n"
            "echo streamed-answer\n")
        self.stub.chmod(0o755)
        self.env = {
            "HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}",
            "AGENT_TEAM_MODELS_CONFIG": str(self.config), "LC_ALL": "C",
            "CODEX_CLI": str(self.stub), "AGY_CLI": str(self.stub),
        }

    def inject(self, field, **kw):
        write_jq_shim(self.bin, self.counter, field, **kw)

    def hits(self):
        return int(self.counter.read_text())

    def run_bash(self, shell, script, **env):
        return process_group.run([shell, "-c", script], env={**self.env, **env}, stdin=subprocess.DEVNULL,
                                 text=True, capture_output=True, timeout=30)

    def lib(self, shell, plugin, call, extra=(), **env):
        libs = [ROOT / plugin / "lib" / "registry.sh", *(ROOT / plugin / "lib" / e for e in extra)]
        src = "".join(f". {shlex.quote(str(p))} || exit 99; " for p in libs)
        return self.run_bash(shell, src + call, **env)


class PredicateTests(LibraryFixture):
    def test_unreadable_template_is_rc_3_with_one_diagnostic(self):
        cases = (("registry_has_final", "codex", "final_args"),
                 ("registry_has_workspace", "agy", "workspace_args"))
        for fn, model, field in cases:
            for mode in ("empty", "output"):
                for noisy in (False, True):
                    for shell in SHELLS:
                        for plugin in REGISTRY_COPIES:
                            with self.subTest(fn=fn, mode=mode, noisy=noisy, shell=shell, plugin=plugin):
                                self.inject(field, mode=mode, noisy=noisy)
                                r = self.lib(shell, plugin, f'{fn} {model}; echo "rc=$?"')
                                self.assertEqual(self.hits(), 1)
                                self.assertEqual(r.stdout, "rc=3\n")
                                self.assertEqual(r.stderr, f"registry: cannot read the {field} of model '{model}'\n")

    def test_readable_templates_keep_rc_0_and_1(self):
        self.inject("no-such-field")
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    r = self.lib(shell, plugin, 'for c in "registry_has_final codex" "registry_has_final agy" '
                                 '"registry_has_workspace agy" "registry_has_workspace codex" '
                                 '"registry_has_final no-such-model"; do $c; printf "%s " "$?"; done')
                    self.assertEqual((r.stdout, r.stderr), ("0 1 0 1 1 ", ""))


class RegistryRunTests(LibraryFixture):
    def test_registry_run_starts_nothing(self):
        for noisy in (False, True):
            for shell in SHELLS:
                for plugin in REGISTRY_COPIES:
                    with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                        self.marker.unlink(missing_ok=True)
                        self.inject("final_args", noisy=noisy)
                        r = self.lib(shell, plugin, f'registry_run codex P {shlex.quote(str(self.root / "final"))}; echo "rc=$?"')
                        self.assertEqual(self.hits(), 1)
                        self.assertEqual(r.stdout, "rc=3\n")
                        self.assertFalse(self.marker.exists(), "the CLI was started")
                        self.assertEqual(r.stderr, "registry: cannot read the final_args of model 'codex'\n")

    def test_registry_run_answer_starts_nothing_when_it_cannot_tell_the_capture_mode(self):
        # The capture mode is read once, before the run (#299).
        for noisy in (False, True):
            for shell in SHELLS:
                for plugin in REGISTRY_COPIES:
                    with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                        self.marker.unlink(missing_ok=True)
                        answer = self.root / "answer"
                        answer.unlink(missing_ok=True)
                        self.inject("final_args", noisy=noisy)
                        r = self.lib(shell, plugin, f'registry_run_answer codex P {shlex.quote(str(answer))}; echo "rc=$?"')
                        self.assertEqual(self.hits(), 1)
                        self.assertEqual(r.stdout, "rc=3\n")
                        self.assertFalse(self.marker.exists(), "the CLI was started")
                        self.assertFalse(answer.exists())
                        self.assertEqual(r.stderr, "registry: cannot read the final_args of model 'codex'\n"
                                         "registry_run_answer: cannot tell where model 'codex' would leave its answer; "
                                         "nothing was started\n")

    def test_registry_run_answer_reads_no_capture_mode_after_the_launch(self):
        # Every capture-mode read once the CLI has started (the marker exists)
        # is counted and failed; a native run makes none.
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    self.marker.unlink(missing_ok=True)
                    answer = self.root / "answer"
                    answer.unlink(missing_ok=True)
                    self.inject("final_args", started=self.marker)
                    r = self.lib(shell, plugin, f'registry_run_answer codex P {shlex.quote(str(answer))}; echo "rc=$?"')
                    self.assertTrue(self.marker.exists(), "the CLI was not started")
                    self.assertEqual(self.hits(), 0)
                    self.assertEqual((r.stdout, r.stderr), ("streamed-answer\nrc=0\n", ""))
                    self.assertEqual(answer.read_text(), "final-bytes")


class AnswerModeTests(LibraryFixture):
    """registry_run_answer's MODE: a caller that has decided the capture mode
    passes it, and the function reads none of its own (#334)."""

    # Under set -u, as bash 3.2 callers run it: a read of an absent $4 is an error.
    def call(self, shell, plugin, args):
        return self.lib(shell, plugin, f'set -u; registry_run_answer {args}; echo "rc=$?"')

    def test_a_given_mode_is_the_one_that_runs_and_no_capture_mode_is_read(self):
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                for mode, answer_bytes in (("native", "final-bytes"), ("stdout", "streamed-answer\n")):
                    with self.subTest(shell=shell, plugin=plugin, mode=mode):
                        self.marker.unlink(missing_ok=True)
                        answer = self.root / "answer"
                        answer.unlink(missing_ok=True)
                        self.inject("final_args", n=0)
                        r = self.call(shell, plugin, f"codex P {shlex.quote(str(answer))} {mode}")
                        self.assertEqual(self.hits(), 0)
                        self.assertEqual((r.stdout, r.stderr), ("streamed-answer\nrc=0\n", ""))
                        self.assertTrue(self.marker.exists(), "the CLI was not started")
                        self.assertEqual(answer.read_text(), answer_bytes)

    def test_a_bad_mode_call_is_a_usage_error_that_starts_nothing(self):
        usage = "registry_run_answer: usage: registry_run_answer ID PROMPT [ANSWER_PATH [native|stdout]]\n"
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                answer = shlex.quote(str(self.root / "answer"))
                for label, args in (("unknown mode", f"codex P {answer} auto"),
                                    ("empty mode", f"codex P {answer} ''"),
                                    ("mode without an answer path", "codex P '' native"),
                                    ("five arguments", f"codex P {answer} native extra")):
                    with self.subTest(shell=shell, plugin=plugin, case=label):
                        self.marker.unlink(missing_ok=True)
                        r = self.call(shell, plugin, args)
                        self.assertEqual((r.stdout, r.stderr), ("rc=2\n", usage))
                        self.assertFalse(self.marker.exists(), "the CLI was started")
                        self.assertFalse((self.root / "answer").exists())

    def test_three_argument_calls_keep_their_meaning(self):
        # A third argument is always the answer path, even one named "native";
        # an empty one is no answer path (stdout only, nothing captured).
        for shell in SHELLS:
            for plugin in REGISTRY_COPIES:
                with self.subTest(shell=shell, plugin=plugin, case="path named native"):
                    named = self.root / "native"
                    named.unlink(missing_ok=True)
                    r = self.lib(shell, plugin,
                                 f'set -u; cd {shlex.quote(str(self.root))} && registry_run_answer codex P native; '
                                 'echo "rc=$?"')
                    self.assertEqual((r.stdout, r.stderr), ("streamed-answer\nrc=0\n", ""))
                    self.assertEqual(named.read_text(), "final-bytes")
                with self.subTest(shell=shell, plugin=plugin, case="empty answer path"):
                    self.marker.unlink(missing_ok=True)
                    self.inject("final_args", n=0)
                    r = self.call(shell, plugin, "codex P ''")
                    self.assertEqual((r.stdout, r.stderr), ("streamed-answer\nrc=0\n", ""))
                    self.assertEqual(self.hits(), 0)
                    self.assertTrue(self.marker.exists(), "the CLI was not started")


class StageTests(LibraryFixture):
    def test_trio_stage_starts_nothing(self):
        for shell in SHELLS:
            for plugin in ("ralph-trio", "spec-trio"):
                with self.subTest(shell=shell, plugin=plugin):
                    self.marker.unlink(missing_ok=True)
                    self.inject("final_args")
                    r = self.lib(shell, plugin, f'echo P | trio_stage_model codex {shlex.quote(str(self.root / "final"))}; echo "rc=$?"',
                                 extra=("model-stage.sh",), PLUGIN_ROOT=str(ROOT / plugin))
                    self.assertEqual(self.hits(), 1)
                    self.assertEqual(r.stdout, "rc=3\n")
                    self.assertFalse(self.marker.exists(), "the CLI was started")
                    self.assertEqual(r.stderr, "registry: cannot read the final_args of model 'codex'\n")

    def test_trio_stage_still_runs_a_stdout_model(self):
        # Control: agy has no final_args, so a readable rc 1 takes the stdout path.
        self.inject("final_args", n=99)
        for shell in SHELLS:
            for plugin in ("ralph-trio", "spec-trio"):
                with self.subTest(shell=shell, plugin=plugin):
                    self.marker.unlink(missing_ok=True)
                    r = self.lib(shell, plugin, f'echo P | trio_stage_model agy {shlex.quote(str(self.root / "final"))}; echo "rc=$?"',
                                 extra=("model-stage.sh",), PLUGIN_ROOT=str(ROOT / plugin))
                    self.assertEqual(r.stdout, "streamed-answer\nrc=0\n", r.stderr)
                    self.assertTrue(self.marker.exists(), "the CLI was not started")

    def test_debate_answer_starts_nothing(self):
        for shell in SHELLS:
            with self.subTest(shell=shell):
                self.marker.unlink(missing_ok=True)
                raw = self.root / "raw.log"
                raw.unlink(missing_ok=True)
                self.inject("final_args")
                r = self.lib(shell, "debate-conductor", f'debate_run_answer codex P {shlex.quote(str(raw))}; echo "rc=$?"',
                             extra=("answer.sh",))
                self.assertEqual(self.hits(), 1)
                self.assertEqual(r.stdout, "rc=3\n")
                self.assertFalse(self.marker.exists(), "the CLI was started")
                diag = "registry: cannot read the final_args of model 'codex'\n"
                self.assertEqual(raw.read_text().count(diag), 1)
                self.assertNotIn(diag, r.stderr)
                self.assertIn("debate-answer: model 'codex' failed (rc=3;", r.stderr)


class ModelsListTests(LibraryFixture):
    def test_list_marks_an_unknown_capture_mode(self):
        for noisy in (False, True):
            for shell in SHELLS:
                for plugin in CLI_COPIES:
                    with self.subTest(shell=shell, plugin=plugin, noisy=noisy):
                        self.inject("final_args", noisy=noisy)
                        script = ROOT / plugin / "bin" / "agent-team-models.sh"
                        r = self.run_bash(shell, f"exec {shlex.quote(shell)} {shlex.quote(str(script))} list")
                        # One read per model; only the first fails.
                        self.assertGreaterEqual(self.hits(), 1)
                        self.assertEqual(r.returncode, 0, r.stderr)
                        rows = [l.split() for l in r.stdout.split("Models:\n", 1)[1].split("\n\n", 1)[0].splitlines()]
                        marked = [row for row in rows if row[-1] == "(final-capture=?)"]
                        self.assertEqual(len(marked), 1, r.stdout)
                        self.assertEqual(r.stderr, f"registry: cannot read the final_args of model '{marked[0][0]}'\n")


class ReviewerWrapperTests(unittest.TestCase):
    setUp = dev_hosts.HostTests.setUp
    run_cli = dev_hosts.HostTests.run_cli
    recorded = dev_hosts.HostTests.recorded

    def shim(self, field, **kw):
        self.bin = self.root / "jq shim"
        self.bin.mkdir(exist_ok=True)
        self.counter = self.root / "jq-count"
        write_jq_shim(self.bin, self.counter, field, **kw)
        self.env["PATH"] = f"{self.bin}:{self.env['PATH']}"

    def hits(self):
        return int(self.counter.read_text())

    def logdir(self):
        return self.workspace / ".dev-trio/log/host-test"

    def test_unreadable_workspace_template_is_a_setup_error(self):
        for wrapper, env_key in (("ask-reviewer.sh", "DEV_TRIO_REVIEWER_MODEL"),
                                 ("ask-researcher.sh", "DEV_TRIO_RESEARCHER_MODEL")):
            with self.subTest(wrapper=wrapper):
                self.calls.unlink(missing_ok=True)
                self.shim("workspace_args", noisy=True)
                r = self.run_cli(wrapper, "q", **{env_key: "agy"})
                self.assertEqual(self.hits(), 1)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.recorded(), [])
                self.assertEqual(r.stderr.count("registry: cannot read the workspace_args of model 'agy'\n"), 1)
                self.assertNotIn(INJECTED, r.stderr)

    def test_unreadable_capture_mode_is_a_setup_error(self):
        # The first capture-mode read is the one the run decides by (#299).
        self.shim("final_args", n=1, noisy=True)
        r = self.run_cli("ask-reviewer.sh", "--summary", "q", STUB_NO_FINAL="1")
        self.assertEqual(self.hits(), 1)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.recorded(), [])
        self.assertFalse(self.logdir().exists())
        self.assertEqual(r.stderr.count("registry: cannot read the final_args of model 'codex'\n"), 1)
        self.assertNotIn(INJECTED, r.stderr)

    def test_no_capture_mode_is_read_after_the_launch(self):
        # Every read once the model has been called is counted and failed.
        for label, extra in (("native final written", {}), ("no native final", {"STUB_NO_FINAL": "1"})):
            with self.subTest(case=label):
                self.calls.unlink(missing_ok=True)
                self.shim("final_args", after=self.calls)
                r = self.run_cli("ask-reviewer.sh", "--summary", "q", **extra)
                self.assertTrue(self.recorded(), "the model was not called")
                self.assertEqual(self.hits(), 0)
                status = json.loads(r.stdout)["result"]["status"]
                self.assertEqual((r.returncode, status), (0, "ok") if not extra else (3, "parse-failed"), r.stderr)
                self.assertNotIn("final_args", r.stderr)

    def test_fallback_control_cases(self):
        # The same stub output does become a review when the fallback runs: a
        # model without final_args.
        plain = json.dumps({"models": {"plain": {"command": str(self.stub), "prompt_via": "stdin",
                                                 "args": ["exec", "-"]}}, "roles": {}})
        self.config.write_text(plain)
        r = self.run_cli("ask-reviewer.sh", "--summary", "--model", "plain", "q", STUB_NO_FINAL="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["result"]["status"], "ok")

    def researcher_run(self):
        runs = list(self.logdir().glob("researcher-*.run.json"))
        finals = list(self.logdir().glob("researcher-*.final.md"))
        self.assertEqual((len(runs), len(finals)), (1, 1))
        return json.loads(runs[0].read_text()), finals[0].read_bytes()

    def test_run_metadata_records_the_capture_mode_the_run_used(self):
        # The n-th capture-mode read answers "no final_args", as a models config
        # edited after the earlier reads would. run.json must name the mode the
        # model ran with, which only the run's own decision knows (#334).
        native, stdout = dev_hosts.REVIEW.encode(), (dev_hosts.REVIEW + "\n").encode()
        cases = (("reviewer", 2, "native"), ("researcher", 2, "native"), ("researcher", 1, "stdout"))
        for role, n, mode in cases:
            with self.subTest(role=role, flipped_read=n):
                self.calls.unlink(missing_ok=True)
                shutil.rmtree(self.logdir(), ignore_errors=True)
                self.shim("final_args", n=n, mode="false")
                if role == "reviewer":
                    r = self.run_cli("ask-reviewer.sh", "--summary", "q")
                    self.assertEqual(json.loads(r.stdout)["result"]["status"], "ok", r.stderr)
                    run = json.loads(next(self.logdir().glob("reviewer-*.run.json")).read_text())
                else:
                    r = self.run_cli("ask-researcher.sh", "q", DEV_TRIO_RESEARCHER_MODEL="codex")
                    run, final = self.researcher_run()
                    self.assertEqual(final, native if mode == "native" else stdout)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.hits(), 1)
                self.assertEqual(("--output-last-message" in self.recorded()[-1]), mode == "native")
                self.assertEqual(run["final_source"], mode)

    def test_researcher_unreadable_capture_mode_starts_nothing(self):
        # The researcher decides its capture mode before its log is created, as
        # the reviewer does; the exit code stays 3 (#299, #334).
        self.shim("final_args", n=1, noisy=True)
        r = self.run_cli("ask-researcher.sh", "q", DEV_TRIO_RESEARCHER_MODEL="codex")
        self.assertEqual(self.hits(), 1)
        self.assertEqual((r.returncode, r.stdout), (3, ""), r.stderr)
        self.assertEqual(self.recorded(), [])
        self.assertFalse(self.logdir().exists())
        self.assertEqual(r.stderr.count("registry: cannot read the final_args of model 'codex'\n"), 1)
        self.assertEqual(r.stderr.count("[ask-researcher] cannot tell where model 'codex' would leave its answer; "
                                        "nothing was started\n"), 1)
        self.assertIn("[ask-researcher] no run log created", r.stderr)
        self.assertNotIn("inspect this invocation:", r.stderr)
        self.assertNotIn(INJECTED, r.stderr)


class DebateWrapperTests(unittest.TestCase):
    setUp = debate_hosts.DebateHostTests.setUp
    run_cli = debate_hosts.DebateHostTests.run_cli
    recorded = debate_hosts.DebateHostTests.recorded

    def test_unreadable_workspace_template_is_a_setup_error(self):
        bin_dir = self.root / "jq shim"
        bin_dir.mkdir()
        counter = self.root / "jq-count"
        self.env["PATH"] = f"{bin_dir}:{self.env['PATH']}"
        for wrapper in ("ask-generator.sh", "ask-critic.sh"):
            with self.subTest(wrapper=wrapper):
                self.calls.unlink(missing_ok=True)
                write_jq_shim(bin_dir, counter, "workspace_args", noisy=True)
                r = self.run_cli(wrapper, "fixture", DEBATE_GENERATOR_MODEL="agy", DEBATE_CRITIC_MODEL="agy")
                self.assertEqual(int(counter.read_text()), 1)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.recorded(), [])
                self.assertEqual(r.stderr.count("registry: cannot read the workspace_args of model 'agy'\n"), 1)
                self.assertNotIn(INJECTED, r.stderr)


if __name__ == "__main__":
    unittest.main()
