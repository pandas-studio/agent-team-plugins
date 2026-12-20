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
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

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
        return process_group.run([shell, "-c", CHECK, "_", str(ROOT / plugin), function, override, model],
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
                result = process_group.run([str(ROOT / plugin / "bin" / "agent-team-models.sh"), "doctor"],
                                           capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                                           env=self.env | {"CODEX_CLI": "registry_list_model_ids"})
                lines = [line for line in result.stdout.splitlines() if line.lstrip().startswith("[")
                         and " codex -> " in line]
                self.assertEqual(lines, ["  [warn] codex -> registry_list_model_ids "
                                         "(not on PATH; set its env override or install it)"], result.stdout)

    def test_dev_trio_doctor_reports_a_function_named_reviewer_cli_missing(self):
        # Default mode: --smoke-only skips the role check.
        result = process_group.run([str(ROOT / "dev-trio" / "bin" / "dev-trio-doctor.sh")],
                                   capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL,
                                   env=self.env | {"DEV_TRIO_PM_HOST": "claude", "DEV_TRIO_REVIEWER_MODEL": "codex",
                                                   "REVIEWER_CLI": "registry_list_model_ids"})
        lines = [line for line in (result.stdout + result.stderr).splitlines() if "reviewer -> " in line]
        self.assertEqual(len(lines), 1, result.stdout + result.stderr)
        self.assertIn("reviewer -> codex: registry_list_model_ids missing; live invocation unavailable", lines[0])


# A stage CLI stub: records its name and arguments, reads the prompt, does the stage's work.
STAGE_STUB = {
    "planner396": "echo '## Plan'\necho '- Append a line to work.txt (spec: the work file changes).'\n"
                  "echo '<allowed-paths>'\necho 'work.txt'\necho '</allowed-paths>'\n",
    "coder396": "echo change >> work.txt\necho 'Appended a line.'\n",
    "worker396": "echo change >> work.txt\necho 'Appended a line.'\n",
}

TRIO = ["--max-iter", "1", "--autoship", "--no-research", "--backlog", "BACKLOG.md"]
SPEC = ["--spec", "spec.md", "--test-cmd", "true"]
STAGES = {"PLANNER_CLI": "planner396", "CODER_CLI": "coder396"}

# (case, script and arguments, {override variable: stub name}, the variable that collides)
STAGE_CASES = (
    ("ralph-trio planner", ["ralph-trio/bin/ralph-trio.sh", *TRIO], STAGES, "PLANNER_CLI"),
    ("ralph-trio coder", ["ralph-trio/bin/ralph-trio.sh", *TRIO], STAGES, "CODER_CLI"),
    ("spec-trio planner", ["spec-trio/bin/spec-trio.sh", *TRIO, *SPEC], STAGES, "PLANNER_CLI"),
    ("spec-trio coder", ["spec-trio/bin/spec-trio.sh", *TRIO, *SPEC], STAGES, "CODER_CLI"),
    ("ralph-solo worker", ["ralph-trio/bin/ralph-solo.sh", "--max-iter", "1", "--prompt", "PROMPT.md"],
     {"WORKER_CLI": "worker396"}, "WORKER_CLI"),
)


class StageOverrideTests(unittest.TestCase):
    """A bare PLANNER_CLI / CODER_CLI / WORKER_CLI starts the executable, never a function (#396).

    These overrides bypass the registry, so #370's lookup did not cover them. The
    function reaches the driver as an exported BASH_FUNC_<name>%% variable.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(os.path.realpath(self._tmp.name))
        self.trace = self.root / "trace.log"
        self.path_bin = self.root / "bin"  # on PATH: the bare names
        self.abs_bin = self.root / "abs"   # not on PATH: the role that does not collide, by path
        for directory in (self.path_bin, self.abs_bin):
            directory.mkdir()
            for name, body in STAGE_STUB.items():
                stub = directory / name
                stub.write_text(f'#!/bin/sh\ncat >/dev/null\necho "EXECUTABLE $0 $*" >> "$TRACE"\n{body}')
                stub.chmod(0o755)
        # Built from an allowlist: anything else of the host's (BASH_ENV, SHELLOPTS,
        # a *_CLI or BASH_FUNC_* variable) could change what the driver runs.
        env = {k: v for k, v in os.environ.items() if k in ("LANG", "USER", "LOGNAME") or k.startswith("LC_")}
        home = self.root / "home"
        home.mkdir()
        self.env = env | {
            "PATH": f"{self.path_bin}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
            "TMPDIR": str(self.root), "TMUX": "", "AGENT_TEAM": "cmd396", "TRACE": str(self.trace),
            "AGENT_TEAM_MODELS_CONFIG": str(self.root / "absent.json"),
            "RALPH_TRIO_WORKSPACE": str(self.root / "ralph-ws"), "SPEC_TRIO_WORKSPACE": str(self.root / "spec-ws"),
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com",
        }

    def fresh_repo(self, label):
        repo = self.root / label
        repo.mkdir()
        git = ["git", "-C", str(repo)]
        subprocess.run([*git, "init", "-q"], check=True, env=self.env)
        (repo / "seed.txt").write_text("seed\n")
        # Committed: spec-trio's scope gate counts an untracked file as a change.
        (repo / "PROMPT.md").write_text("Change the work file.\n")
        subprocess.run([*git, "add", "seed.txt", "PROMPT.md"], check=True, env=self.env)
        subprocess.run([*git, "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                        "commit", "-qm", "ralph iter 1: seed"], check=True, env=self.env)
        (repo / "BACKLOG.md").write_text("- [ ] change the work file\n")
        (repo / "spec.md").write_text("# Spec\n\nThe work file changes.\n")
        return repo

    @unittest.skipUnless(shutil.which("jq"), "the drivers need jq")
    def test_a_bare_override_named_like_a_function_starts_the_executable(self):
        for index, shell in enumerate(SHELLS):
            for label, argv, overrides, colliding in STAGE_CASES:
                with self.subTest(shell=shell, case=label):
                    self.trace.unlink(missing_ok=True)
                    repo = self.fresh_repo(f"{index}-{label.replace(' ', '-')}")
                    name = overrides[colliding]
                    env = self.env | {var: (stub if var == colliding else str(self.abs_bin / stub))
                                      for var, stub in overrides.items()}
                    env[f"BASH_FUNC_{name}%%"] = f'() {{ echo "FUNCTION {name}" >> "$TRACE"; }}'
                    # The collision is real only if this bash imports the function.
                    imported = process_group.run([shell, "-c", f"type -t {name}"], env=env, capture_output=True,
                                                 text=True, timeout=20, stdin=subprocess.DEVNULL)
                    self.assertEqual(imported.stdout, "function\n", imported.stderr)
                    result = process_group.run([shell, str(ROOT / argv[0]), *argv[1:]], cwd=repo, env=env,
                                               capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
                    trace = self.trace.read_text().splitlines() if self.trace.exists() else []
                    expected = [f"EXECUTABLE {(self.path_bin if var == colliding else self.abs_bin) / stub} -p"
                                for var, stub in overrides.items()]
                    self.assertEqual(trace, expected, result.stdout[-2000:] + result.stderr[-2000:])
                    self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])

    # The second coder launch (CODE2_LOG) runs only after a review asks for
    # research (## NEED RESEARCH), which the runs above never reach. Every line
    # that names an override, comments included, is listed here verbatim: a
    # new, moved or reworded use fails until it is read and added.
    OVERRIDE_LINES = {
        "ralph-trio/bin/ralph-solo.sh": [
            '[ -n "${WORKER_CLI:-}" ] || trio_check_model "$WORKER_MODEL" || exit 2',
            'if [ -n "${WORKER_CLI:-}" ]; then',
            '( cd "$WORK_DIR" && printf \'%s\' "$PROMPT_BODY" | command -- "$WORKER_CLI" -p 2>&1 )'
            ' | tee -a "$ITER_LOG" || RC=$?',
        ],
        "ralph-trio/bin/ralph-trio.sh": [
            '[ -n "${PLANNER_CLI:-}" ] || trio_check_model "$PLANNER_MODEL" || exit 2',
            '[ -n "${CODER_CLI:-}" ] || trio_check_model "$CODER_MODEL" || exit 2',
            'if [ -n "${PLANNER_CLI:-}" ]; then',
            'stage_run planner "$WORK_DIR" "$PLAN_LOG" command -- "$PLANNER_CLI" -p || PLAN_RC=$?',
            'if [ -n "${CODER_CLI:-}" ]; then',
            'stage_run coder "$WORK_DIR" "$CODE_LOG" command -- "$CODER_CLI" -p || CODE_RC=$?',
            'if [ -n "${CODER_CLI:-}" ]; then',
            'stage_run coder "$WORK_DIR" "$CODE2_LOG" command -- "$CODER_CLI" -p || CODE_RC=$?',
        ],
        "spec-trio/bin/spec-trio.sh": [
            '[ -n "${PLANNER_CLI:-}" ] || trio_check_model "$PLANNER_MODEL" || exit 2',
            '[ -n "${CODER_CLI:-}" ] || trio_check_model "$CODER_MODEL" || exit 2',
            'if [ -n "${PLANNER_CLI:-}" ]; then',
            'spec_capture_stage planner "$PLAN_LOG" command -- "$PLANNER_CLI" -p || PLAN_RC=$?',
            'if [ -n "${CODER_CLI:-}" ]; then',
            'spec_capture_stage coder "$CODE_LOG" command -- "$CODER_CLI" -p || CODE_RC=$?',
            'if [ -n "${CODER_CLI:-}" ]; then',
            'spec_capture_stage coder "$CODE2_LOG" command -- "$CODER_CLI" -p || CODE_RC=$?',
        ],
    }

    def test_every_override_launch_skips_functions(self):
        name = re.compile(r"(WORKER|PLANNER|CODER)_CLI")
        for rel, expected in self.OVERRIDE_LINES.items():
            with self.subTest(script=rel):
                lines = [line.strip() for line in (ROOT / rel).read_text().splitlines() if name.search(line)]
                self.assertEqual(lines, expected)

if __name__ == "__main__":
    unittest.main()
