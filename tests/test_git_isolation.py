"""Fixtures that commit use neither the developer's git config (#315, #372) nor a
repository the environment names (#477)."""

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
from unittest import mock

# As modules: a TestCase class imported by name would be collected here again.
import test_dev_trio_hosts as dev_hosts
import test_registry_jq_status as jq_status
import test_review_ledger as ledger
import test_trio_models as trio_models

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group

ROOT = Path(__file__).resolve().parents[1]
ISOLATED = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
# Written out, not taken from git_isolation, which these tests check.
REPOSITORY_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
                   "GIT_OBJECT_DIRECTORY")
UNSET_SH = ROOT / "tests" / "git-isolation.sh"
DOCTORS = (
    ("ralph-trio", ROOT / "ralph-trio" / "bin" / "ralph-trio-doctor.sh", 2),
    ("spec-trio", ROOT / "spec-trio" / "bin" / "spec-trio-doctor.sh", 1),
)
# The scripts a plugin installs, or runs from an installed plugin, cannot source UNSET_SH.
UNSET_COPIES = (ROOT / "spec-trio" / "tests" / "smoke-pr5.sh", *(script for _, script, _ in DOCTORS))

GIT_SHIM_HELPER = r"""
import json
import os
import sys

log_path = sys.argv[1]
args = sys.argv[2:]

VALUE_OPTS = {
    "-C", "-c", "--git-dir", "--work-tree", "--namespace",
    "--super-prefix", "--config-env",
}
c_options = []
repo_dir = None
subcmd = None
commit_args = []
i = 0
while i < len(args):
    arg = args[i]
    if subcmd is None:
        if arg in VALUE_OPTS and i + 1 < len(args):
            val = args[i + 1]
            if arg == "-C":
                repo_dir = val
            elif arg == "-c":
                c_options.append(val)
            i += 2
            continue
        if arg.startswith("-C") and len(arg) > 2:
            repo_dir = arg[2:]
            i += 1
            continue
        if arg.startswith("-c") and len(arg) > 2:
            c_options.append(arg[2:])
            i += 1
            continue
        if arg.startswith("-"):
            i += 1
            continue
        subcmd = arg
        commit_args = args[i + 1:]
        break
    i += 1

allow_empty = False
for a in commit_args:
    if a == "--":
        break
    if a == "--allow-empty":
        allow_empty = True

record = {
    "argv": args,
    "subcmd": subcmd,
    "c_options": c_options,
    "repo_dir": repo_dir if repo_dir is not None else os.getcwd(),
    "allow_empty": allow_empty,
    "git_config_global": os.environ.get("GIT_CONFIG_GLOBAL"),
    "git_config_nosystem": os.environ.get("GIT_CONFIG_NOSYSTEM"),
}
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(record) + "\n")

if subcmd == "commit" and os.environ.get("FAIL_ALLOW_EMPTY_COMMIT") == "1" and allow_empty:
    sys.exit(99)
"""

GIT_SHIM_SH = """#!/bin/sh
REAL_GIT={real_git}
PYTHON={python}
HELPER={helper}
LOG={log}
prev=""
subcmd=""
for arg in "$@"; do
  if [ -n "$prev" ]; then
    prev=""
    continue
  fi
  case "$arg" in
    -C|-c|--git-dir|--work-tree|--namespace|--super-prefix|--config-env)
      prev="$arg"
      ;;
    -*)
      ;;
    *)
      subcmd="$arg"
      break
      ;;
  esac
done
if [ "$subcmd" = "commit" ] || [ "$subcmd" = "init" ]; then
  rc=0
  "$PYTHON" "$HELPER" "$LOG" "$@" || rc=$?
  if [ "$rc" -eq 99 ]; then
    exit 1
  elif [ "$rc" -ne 0 ]; then
    exit "$rc"
  fi
fi
exec "$REAL_GIT" "$@"
"""


def _git_version():
    out = subprocess.run(
        ["git", "--version"],
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
    ).stdout
    match = re.search(r"(\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


class GitIsolationTests(unittest.TestCase):
    def test_setup_isolates_the_test_process_and_the_environment_it_passes_on(self):
        temporary = tempfile.TemporaryDirectory(prefix="git isolation ")
        self.addCleanup(temporary.cleanup)
        # A path in a temporary directory: a git command that did follow it
        # would create its repository there.
        repository = {name: str(Path(temporary.name) / name) for name in REPOSITORY_VARS}
        for cls in (dev_hosts.HostTests, jq_status.ReviewerSnapshotTests,
                    ledger.LedgerCase, trio_models.TrioModelsTest):
            with self.subTest(cls.__name__):
                # The caller's own settings, so an isolated caller proves nothing.
                caller = mock.patch.dict(os.environ, repository, GIT_CONFIG_GLOBAL="caller",
                                         GIT_CONFIG_NOSYSTEM="0")
                caller.start()
                self.addCleanup(caller.stop)
                before = dict(os.environ)
                case = cls()
                self.addCleanup(case.doCleanups)
                case.setUp()
                for env in (os.environ, case.env):
                    self.assertEqual({name: env.get(name) for name in ISOLATED}, ISOLATED)
                    self.assertEqual([name for name in REPOSITORY_VARS if name in env], [])
                case.doCleanups()
                self.assertEqual(dict(os.environ), before)


class BystanderRepositoryTests(unittest.TestCase):
    """A repository named by the environment stays as it was while fixtures run (#477)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="git bystander ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        # Not through git_isolation: this must be safe to run while that is broken.
        # A BASH_ENV file could set GIT_DIR again in every bash started here.
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith("GIT_") and name != "BASH_ENV"}
        clean.update(ISOLATED)
        repo = self.root / "bystander"
        # The seed commit must not leave a detached maintenance process changing
        # the bystander's .git directory while we compare its snapshots (#499).
        for args in (["init", "-q", str(repo)],
                     ["-C", str(repo), "-c", "user.name=Original", "-c", "user.email=original@example.com",
                      "-c", "maintenance.auto=false", "commit", "-q", "--allow-empty", "-m", "original"]):
            subprocess.run(["git", *args], check=True, capture_output=True, env=clean)
        self.git_dir = repo / ".git"
        # `git config` writes to the file GIT_CONFIG names, whatever GIT_DIR says.
        self.env = dict(clean, GIT_DIR=str(self.git_dir), GIT_CONFIG=str(self.git_dir / "config"))

    def contents(self):
        return {str(path.relative_to(self.git_dir)): path.read_bytes()
                for path in self.git_dir.rglob("*") if path.is_file()}

    def run_beside(self, argv, cwd=ROOT):
        before = self.contents()
        result = process_group.run(argv, cwd=cwd, env=self.env, capture_output=True, text=True,
                                   timeout=120, stdin=subprocess.DEVNULL)
        after = self.contents()
        self.assertEqual(sorted(name for name in before.keys() | after.keys()
                                if before.get(name) != after.get(name)), [],
                         f"the bystander repository changed\n{result.stdout}{result.stderr}")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_a_new_maintenance_lock_is_still_a_change(self):
        lock = self.git_dir / "objects" / "maintenance.lock"
        with self.assertRaisesRegex(AssertionError, r"maintenance\.lock"):
            self.run_beside([sys.executable, "-c",
                             "from pathlib import Path; import sys; Path(sys.argv[1]).touch()",
                             str(lock)])

    @unittest.skipUnless(shutil.which("jq"), "the fixtures need jq")
    def test_python_fixtures_leave_it_alone(self):
        for directory, test in (
            ("tests", "test_dev_trio_hosts.HostTests.test_extract_git_range_prints_pin_then_label"),
            ("tests", "test_stage_results.StageResultTests.test_summary_without_change"),
            ("tests", "test_plugin_discovery.DriverTests.test_missing_sibling_names_every_step"),
            ("eval-trio/tests", "test_eval_trio.EvalTrioTests."
                                "test_git_materialization_does_not_run_local_filter_or_fsmonitor"),
        ):
            with self.subTest(test):
                result = self.run_beside([sys.executable, "-m", "unittest", test], cwd=ROOT / directory)
                # A skipped test, or none, would leave the repository alone too.
                self.assertRegex(result.stderr, r"(?m)^Ran 1 test in ")
                self.assertRegex(result.stderr, r"(?m)^OK$")

    def test_smoke_library_fixtures_leave_it_alone(self):
        result = self.run_beside(["bash", "-c", (
            'set -euo pipefail; . "$1"; init_fixture_repo; test -d "$TMP/repo/.git"; '
            'git -C "$TMP/repo" rev-list --count HEAD'),
            "_", str(ROOT / "tests" / "smoke-hardening" / "lib.sh")])
        self.assertEqual(result.stdout, "1\n")

    @unittest.skipUnless(shutil.which("jq"), "doctors need jq")
    def test_doctor_fixtures_leave_it_alone(self):
        home = self.root / "home"
        home.mkdir()
        # The siblings come from this checkout, so no real claude lists plugins,
        # and the developer's model config is not read.
        self.env.update(HOME=str(home), DEV_TRIO_BIN=str(ROOT / "dev-trio" / "bin"),
                        DEBATE_CONDUCTOR_BIN=str(ROOT / "debate-conductor" / "bin"),
                        AGENT_TEAM_MODELS_CONFIG=str(self.root / "absent.json"))
        # Each line comes from a smoke that runs after a fixture commit; a doctor
        # that skipped its smokes would leave the repository alone too.
        ran = {
            "ralph-trio": "pre-coding research grafted into the first coder prompt",
            "spec-trio": "P3: Review and Review2 both got the commit range from the iter base",
        }
        for name, script, _ in DOCTORS:
            with self.subTest(doctor=name):
                result = self.run_beside(["bash", str(script)])
                self.assertIn(ran[name], result.stdout)


class ShellUnsetTests(unittest.TestCase):
    """The shell smokes and the doctors unset git's repository variables by name (#477, #482)."""

    def statement(self):
        lines = UNSET_SH.read_text(encoding="utf-8").splitlines(keepends=True)
        return "".join(line for line in lines if not line.startswith("#"))

    def test_no_variable_git_lists_reaches_a_child(self):
        listed = subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True,
                                capture_output=True, text=True).stdout.split()
        self.assertTrue(listed)
        env = {name: value for name, value in os.environ.items() if name != "BASH_ENV"}
        result = process_group.run(
            ["bash", "-c", '. "$1"; exec "$2" -c "import json, os; print(json.dumps(dict(os.environ)))"',
             "_", str(UNSET_SH), sys.executable],
            env=dict(env, **dict.fromkeys(listed, "inherited")), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(set(listed) & json.loads(result.stdout).keys()), [],
                         f"add these to {UNSET_SH.name} and its copies in UNSET_COPIES")

    def test_plugin_scripts_carry_the_same_statement(self):
        self.assertTrue(self.statement().startswith("unset GIT_"))
        for script in UNSET_COPIES:
            with self.subTest(script=script.name):
                self.assertIn("\n" + self.statement(), script.read_text(encoding="utf-8"))

    def test_a_variable_that_cannot_be_unset_stops_the_script(self):
        # Without errexit, so that only the statement's own exit can stop it.
        env = {name: value for name, value in os.environ.items() if name != "BASH_ENV"}
        result = process_group.run(
            ["bash", "-c", 'set +e; readonly GIT_DIR=x; echo before; . "$1"; echo reached',
             "_", str(UNSET_SH)],
            env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout), (1, "before\n"), result.stderr)


@unittest.skipUnless(shutil.which("jq"), "doctors need jq")
class DoctorGitIsolationTests(unittest.TestCase):
    def _make_git_shim(self, root: Path, log_path: Path) -> Path:
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git, "git not found on PATH")
        shim_dir = root / "shim-bin"
        shim_dir.mkdir(exist_ok=True)
        helper = root / "git_shim_helper.py"
        helper.write_text(GIT_SHIM_HELPER, encoding="utf-8")
        shim = shim_dir / "git"
        shim.write_text(
            GIT_SHIM_SH.format(
                real_git=shlex.quote(real_git),
                python=shlex.quote(sys.executable),
                helper=shlex.quote(str(helper)),
                log=shlex.quote(str(log_path)),
            ),
            encoding="utf-8",
        )
        shim.chmod(0o755)
        return shim_dir

    def _make_poison_config(self, root: Path, prefix: str):
        hooks_dir = root / f"{prefix}-hooks"
        hooks_dir.mkdir()
        hook_log = root / f"{prefix}-hook.log"
        for hook_name in ("pre-commit", "commit-msg", "post-commit"):
            hook = hooks_dir / hook_name
            hook.write_text(
                f"#!/bin/sh\necho {shlex.quote(hook_name)} >> {shlex.quote(str(hook_log))}\nexit 1\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)

        template_dir = root / f"{prefix}-template"
        template_hooks = template_dir / "hooks"
        template_hooks.mkdir(parents=True)
        template_log = root / f"{prefix}-template-hook.log"
        for hook_name in ("pre-commit", "commit-msg", "post-commit"):
            hook = template_hooks / hook_name
            hook.write_text(
                f"#!/bin/sh\necho {shlex.quote(hook_name)} >> {shlex.quote(str(template_log))}\nexit 1\n",
                encoding="utf-8",
            )
            hook.chmod(0o755)

        gpg = root / f"{prefix}-gpg"
        gpg_log = root / f"{prefix}-gpg.log"
        gpg.write_text(
            f"#!/bin/sh\necho gpg >> {shlex.quote(str(gpg_log))}\nexit 1\n",
            encoding="utf-8",
        )
        gpg.chmod(0o755)

        cfg = root / f"{prefix}.gitconfig"
        cfg.write_text(
            "[commit]\n"
            "\tgpgSign = true\n"
            "[tag]\n"
            "\tgpgSign = true\n"
            "[gpg]\n"
            f"\tprogram = {gpg}\n"
            "[core]\n"
            f"\thooksPath = {hooks_dir}\n"
            "[init]\n"
            f"\ttemplateDir = {template_dir}\n",
            encoding="utf-8",
        )
        return cfg, (hook_log, template_log, gpg_log)

    def _base_env(self, home: Path, shim_dir: Path) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["HOME"] = str(home)
        env["PATH"] = f"{shim_dir}{os.pathsep}{env.get('PATH', '')}"
        # Section 4 resolves sibling plugins immediately without running real claude under fake HOME.
        env["DEV_TRIO_BIN"] = str(ROOT / "dev-trio" / "bin")
        env["DEBATE_CONDUCTOR_BIN"] = str(ROOT / "debate-conductor" / "bin")
        return env

    def test_doctors_isolate_git_config_and_flag_every_commit(self):
        supports_git_config_env = _git_version() >= (2, 32)
        for name, script, expected_allow_empty in DOCTORS:
            with self.subTest(doctor=name):
                with tempfile.TemporaryDirectory(prefix=f"doctor-iso-{name}-") as td:
                    root = Path(td)
                    home = root / "home"
                    home.mkdir()
                    git_log = root / "git.jsonl"
                    shim_dir = self._make_git_shim(root, git_log)
                    env = self._base_env(home, shim_dir)

                    poison_logs = []
                    if supports_git_config_env:
                        global_cfg, g_logs = self._make_poison_config(root, "global")
                        system_cfg, s_logs = self._make_poison_config(root, "system")
                        (home / ".gitconfig").write_text(
                            global_cfg.read_text(encoding="utf-8"), encoding="utf-8"
                        )
                        env["GIT_CONFIG_GLOBAL"] = str(global_cfg)
                        env["GIT_CONFIG_SYSTEM"] = str(system_cfg)
                        poison_logs.extend(g_logs)
                        poison_logs.extend(s_logs)

                    result = process_group.run(
                        ["bash", str(script)],
                        env=env, capture_output=True, text=True, timeout=180,
                        stdin=subprocess.DEVNULL,
                    )
                    self.assertEqual(
                        result.returncode, 0,
                        f"{name} doctor failed (rc={result.returncode}):\n{result.stdout}\n{result.stderr}",
                    )

                    for plog in poison_logs:
                        self.assertFalse(
                            plog.exists() and plog.stat().st_size > 0,
                            f"{name} doctor triggered {plog.name}: {plog.read_text() if plog.exists() else ''}",
                        )

                    self.assertTrue(git_log.exists(), f"{name} doctor logged no git commands")
                    records = [
                        json.loads(line)
                        for line in git_log.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    ]
                    inits = [r for r in records if r["subcmd"] == "init"]
                    commits = [r for r in records if r["subcmd"] == "commit"]
                    self.assertTrue(inits, f"{name} doctor logged no git init")
                    self.assertTrue(commits, f"{name} doctor logged no git commits")
                    # A fixture init reads init.templateDir from the user's config
                    # unless the environment is already set; the commit's
                    # -c core.hooksPath=/dev/null would hide a template's hooks.
                    for rec in inits:
                        self.assertEqual(
                            rec["git_config_global"], os.devnull,
                            f"{name} init missing GIT_CONFIG_GLOBAL=/dev/null: {rec}",
                        )
                        self.assertEqual(
                            rec["git_config_nosystem"], "1",
                            f"{name} init missing GIT_CONFIG_NOSYSTEM=1: {rec}",
                        )
                    allow_empty_records = [r for r in commits if r["allow_empty"]]
                    self.assertEqual(
                        len(allow_empty_records), expected_allow_empty,
                        f"{name}: expected {expected_allow_empty} --allow-empty commits, got {len(allow_empty_records)}",
                    )
                    for rec in commits:
                        opts = {}
                        for item in rec["c_options"]:
                            k, _, v = item.partition("=")
                            opts[k.lower()] = v
                        self.assertEqual(
                            opts.get("commit.gpgsign"), "false",
                            f"{name} commit missing -c commit.gpgsign=false: {rec['argv']}",
                        )
                        self.assertEqual(
                            opts.get("core.hookspath"), "/dev/null",
                            f"{name} commit missing -c core.hooksPath=/dev/null: {rec['argv']}",
                        )
                        self.assertEqual(
                            rec["git_config_global"], os.devnull,
                            f"{name} commit missing GIT_CONFIG_GLOBAL=/dev/null: {rec}",
                        )
                        self.assertEqual(
                            rec["git_config_nosystem"], "1",
                            f"{name} commit missing GIT_CONFIG_NOSYSTEM=1: {rec}",
                        )

    def test_doctors_fail_when_seed_commits_fail(self):
        for name, script, expected_allow_empty in DOCTORS:
            with self.subTest(doctor=name):
                with tempfile.TemporaryDirectory(prefix=f"doctor-seed-fail-{name}-") as td:
                    root = Path(td)
                    home = root / "home"
                    home.mkdir()
                    git_log = root / "git.jsonl"
                    shim_dir = self._make_git_shim(root, git_log)
                    env = self._base_env(home, shim_dir)
                    env["FAIL_ALLOW_EMPTY_COMMIT"] = "1"

                    result = process_group.run(
                        ["bash", str(script)],
                        env=env, capture_output=True, text=True, timeout=180,
                        stdin=subprocess.DEVNULL,
                    )
                    self.assertNotEqual(
                        result.returncode, 0,
                        f"{name} doctor exited 0 despite failed seed commit:\n{result.stdout}\n{result.stderr}",
                    )
                    self.assertTrue(git_log.exists(), f"{name} doctor logged no git commands")
                    records = [
                        json.loads(line)
                        for line in git_log.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    ]
                    failed_dirs = {
                        os.path.realpath(r["repo_dir"])
                        for r in records if r["subcmd"] == "commit" and r["allow_empty"]
                    }
                    self.assertEqual(
                        len(failed_dirs), expected_allow_empty,
                        f"{name}: expected {expected_allow_empty} intercepted seed commits, got {failed_dirs}",
                    )
                    reported_dirs = {
                        os.path.realpath(p.strip())
                        for p in re.findall(r"fixture seed commit failed in (.+)", result.stdout)
                    }
                    self.assertEqual(
                        reported_dirs, failed_dirs,
                        f"{name}: expected failure lines for {failed_dirs}, got {reported_dirs}\n{result.stdout}",
                    )


class BystanderRepositorySetupTests(unittest.TestCase):
    def test_seed_commit_does_not_launch_automatic_maintenance(self):
        # Inspect the real git commit rather than trying to catch a transient lock
        # with a timed filesystem scan. Trace only this fixture's commit.
        with tempfile.TemporaryDirectory(prefix="git maintenance trace ") as temporary:
            trace = Path(temporary) / "trace.jsonl"
            real_run = subprocess.run

            def traced_run(argv, **kwargs):
                if argv[0] == "git" and "commit" in argv:
                    kwargs["env"] = dict(kwargs["env"], GIT_TRACE2_EVENT=str(trace))
                return real_run(argv, **kwargs)

            case = BystanderRepositoryTests()
            self.addCleanup(case.doCleanups)
            with mock.patch.object(subprocess, "run", side_effect=traced_run):
                case.setUp()

            events = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(event.get("event") == "start" and
                                "commit" in event.get("argv", []) for event in events))
            self.assertEqual([event.get("argv") for event in events
                              if event.get("event") == "child_start"
                              and "maintenance" in event.get("argv", [])
                              and "--auto" in event.get("argv", [])], [])


if __name__ == "__main__":
    unittest.main()
