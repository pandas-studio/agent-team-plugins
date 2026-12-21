"""Failure cases for manifest and runstate publication (#122)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import process_group


ROOT = Path(__file__).resolve().parents[1]
COPIES = ("dev-trio", "ralph-trio", "spec-trio")
# Bash 3.2 (macOS /bin/bash) and the bash on PATH, once each when they differ.
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))


class PublicationSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="publication safety ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # run_cleanup removes AGY_CLI_LOG_TMPDIR (rm -rf) and RUNSTATE_TMP: a
        # value from the caller's environment must never reach it here.
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("MANIFEST_") and k not in ("AGY_CLI_LOG_TMPDIR", "RUNSTATE_TMP")}

    def shell(self, plugin, script, interpreter="bash", **extra_env):
        return process_group.run(
            [interpreter, "-c", script],
            env=self.env | dict(P=str(ROOT / plugin), R=str(self.root), C=plugin) | extra_env,
            text=True, capture_output=True, timeout=20,
        )

    def test_unique_private_init_does_not_follow_legacy_symlink(self):
        for plugin in COPIES:
            with self.subTest(plugin=plugin):
                sentinel = self.root / f"{plugin}.sentinel"
                sentinel.write_text("keep this")
                legacy = self.root / f"{plugin}.manifest.json.tmp"
                legacy.symlink_to(sentinel)
                result = self.shell(plugin, '''
set -eu
umask 000
. "$P/lib/manifest.sh"
manifest_init test "$R/$C.log"
manifest_add_input kind=mode value=private
printf '%s\n' "$MANIFEST_TMP"
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                current = Path(result.stdout.strip())
                self.assertEqual(current.parent, self.root)
                self.assertTrue(current.name.startswith(f"{plugin}.manifest.json.tmp."))
                self.assertEqual(current.stat().st_mode & 0o777, 0o600)
                self.assertTrue(legacy.is_symlink())
                self.assertEqual(sentinel.read_text(), "keep this")

    def test_failed_rewrites_preserve_parent_manifest(self):
        for plugin in COPIES:
            with self.subTest(plugin=plugin):
                result = self.shell(plugin, '''
set -eu
. "$P/lib/manifest.sh"
manifest_init parent "$R/$C.log"
manifest_add_input kind=old value=unchanged
parent="$MANIFEST_TMP"
cp "$parent" "$R/$C.before"
mv() { return 1; }
if MANIFEST_PARENT_TMP="$parent" manifest_add_role child model ""; then exit 91; fi
unset -f mv
printf() { return 1; }
if manifest_set_verdict SHIP; then exit 92; fi
unset -f printf
printf '%s\n' "$parent"
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                current = Path(result.stdout.strip())
                self.assertEqual(current.read_bytes(), (self.root / f"{plugin}.before").read_bytes())
                self.assertEqual(list(self.root.glob(current.name + ".tmp.*")), [])

    def test_interrupted_rewrite_discards_staging_file(self):
        for plugin in COPIES:
            for nested in (False, True):
                with self.subTest(plugin=plugin, nested=nested):
                    result = self.shell(plugin, '''
set -eu
. "$P/lib/manifest.sh"
manifest_init test "$R/$C-$NESTED.log"
if [ "$NESTED" = nested ]; then
  export MANIFEST_PARENT_TMP="$MANIFEST_TMP"
fi
trap 'manifest_cleanup' EXIT
trap 'exit 143' TERM
mv() { kill -TERM "$$"; sleep 1; }
if [ "$NESTED" = nested ]; then
  manifest_add_role child model ""
else
  manifest_add_input kind=interrupted value=yes
fi
exit 95
''', NESTED="nested" if nested else "standalone")
                    self.assertEqual(result.returncode, 143, result.stderr)
                    primary = list(self.root.glob(
                        f"{plugin}-{'nested' if nested else 'standalone'}.manifest.json.tmp.*"))
                    self.assertEqual(len(primary), 1 if nested else 0)
                    if nested:
                        self.assertEqual(list(self.root.glob(primary[0].name + ".tmp.*")), [])

    def test_manifest_directory_destination_is_not_published(self):
        for plugin in COPIES:
            for linked in (False, True):
                with self.subTest(plugin=plugin, linked=linked):
                    stem = f"{plugin}-{'linked' if linked else 'direct'}"
                    destination = self.root / f"{stem}.manifest.json"
                    directory = self.root / f"{stem}.directory"
                    if linked:
                        directory.mkdir()
                        destination.symlink_to(directory, target_is_directory=True)
                    else:
                        destination.mkdir()
                        directory = destination
                    result = process_group.run(
                        ["bash", "-c", '''
set -eu
. "$P/lib/manifest.sh"
manifest_init test "$R/$S.log"
if manifest_finalize; then exit 93; fi
printf '%s\n' "$MANIFEST_TMP"
'''], env=self.env | dict(P=str(ROOT / plugin), R=str(self.root), S=stem),
                        text=True, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(list(directory.iterdir()), [])
                    retained = Path(result.stdout.strip())
                    self.assertTrue(retained.is_file())
                    self.assertIn(
                        f"temporary manifest still open at {retained}", result.stderr)

    def test_runstate_directory_destination_is_not_published(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                stem = "linked" if linked else "direct"
                destination = self.root / f"{stem}.run.json"
                directory = self.root / f"{stem}.directory"
                if linked:
                    directory.mkdir()
                    destination.symlink_to(directory, target_is_directory=True)
                else:
                    destination.mkdir()
                    directory = destination
                result = process_group.run(
                    ["bash", "-c", '''
set -eu
. "$P/lib/runstate.sh"
if _runstate_publish "$R/$S.run.json" '{"schema_version":1}'; then exit 94; fi
'''], env=self.env | dict(P=str(ROOT / "dev-trio"), R=str(self.root), S=stem),
                    text=True, capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(list(directory.iterdir()), [])
                self.assertEqual(list(self.root.glob(f"{stem}.run.json.tmp.*")), [])

    def test_interrupted_init_leaves_no_temporary(self):
        # #427: a trapped signal handled between manifest_init's mktemp and the
        # end of its jq write must still find the temporary named in
        # MANIFEST_TMP, the variable manifest_cleanup reads. The jq function
        # signals the shell, whose trap runs as soon as kill returns, with the
        # temporary already made and jq not yet run.
        for shell in SHELLS:
            for plugin in COPIES:
                with self.subTest(shell=shell, plugin=plugin):
                    stem = f"{plugin}-init-{SHELLS.index(shell)}"
                    result = self.shell(plugin, '''
set -eu
. "$P/lib/manifest.sh"
trap manifest_cleanup EXIT
trap 'exit 143' TERM
jq() { kill -TERM "$$"; command jq "$@"; }
manifest_init test "$R/$S.log"
exit 95
''', interpreter=shell, S=stem)
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertEqual(list(self.root.glob(f"{stem}.manifest.json.tmp*")), [])

    def test_interrupted_runstate_publish_leaves_no_temporary(self):
        # #427: _runstate_publish names its temporary in RUNSTATE_TMP, which
        # run_cleanup removes. The mv shim signals the shell and returns
        # without renaming, once, when armed: Bash runs the trap only after mv
        # returns, so a shim that renamed would leave nothing to find. Later
        # calls rename, so the trap's own completion is published. "begin" is
        # armed from the start; "complete" only once runstate_begin succeeded.
        shims = self.root / "publish shims"
        shims.mkdir()
        (shims / "mv").write_text(
            "#!/bin/sh\n"
            "for destination do :; done\n"
            "case \"$destination\" in *.run.json)\n"
            "  if [ -e \"$D/armed\" ] && [ ! -e \"$D/fired\" ]; then\n"
            "    : > \"$D/fired\"; kill -TERM \"$PPID\"; exit 0\n"
            "  fi ;;\n"
            "esac\n"
            "exec /bin/mv \"$@\"\n")
        (shims / "mv").chmod(0o755)
        prelude = r"""
set -euo pipefail
. "$P/lib/runstate.sh"
. "$P/lib/run-lifecycle.sh"
run_cleanup_files() { return 0; }
manifest_cleanup() { return 0; }
manifest_is_nested() { return 1; }
RUNSTATE_LOG=""
LOG="$D/held.log" RUN_TAG=ask-reviewer TS=t TEAM=team PM_HOST=claude FINAL="$D/held.final.md"
run_install_traps
run_begin_metadata reviewer dev-trio-review reviewer codex native
"""
        cases = {
            "begin": "exit 95\n",
            "complete": '[ -n "$RUNSTATE_LOG" ] || exit 96\n: > "$D/armed"\n'
                        'runstate_complete "$RUNSTATE_LOG" exit_code=0\nexit 95\n',
        }
        for index, shell in enumerate(SHELLS):
            for case, tail in cases.items():
                with self.subTest(shell=shell, case=case):
                    directory = self.root / f"{case}-{index}"
                    directory.mkdir()
                    if case == "begin":
                        (directory / "armed").touch()
                    result = process_group.run(
                        [shell, "-c", prelude + tail],
                        env=self.env | dict(P=str(ROOT / "dev-trio"), D=str(directory),
                                            PATH=f"{shims}{os.pathsep}{self.env['PATH']}"),
                        text=True, capture_output=True, timeout=20)
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertTrue((directory / "fired").exists(), result.stderr)
                    self.assertEqual(list(directory.glob("held.run.json.tmp.*")), [])
                    if case == "complete":
                        completion = json.loads((directory / "held.run.json").read_text())["completion"]
                        self.assertEqual((completion["reason"], completion["exit_code"]), ("aborted", 143))

    def test_cleanup_leaves_an_inherited_runstate_tmp_alone(self):
        # RUNSTATE_TMP names only a temporary this shell made: a value the
        # environment brought in, with runstate.sh not sourced, is cleared
        # when run-lifecycle.sh is sourced, and run_cleanup removes nothing.
        sentinel = self.root / "keep me"
        sentinel.write_text("keep")
        for shell in SHELLS:
            with self.subTest(shell=shell):
                result = process_group.run(
                    [shell, "-c", r"""
set -u
. "$P/lib/run-lifecycle.sh"
runstate_published() { return 1; }
runstate_complete() { return 0; }
run_cleanup_files() { :; }
manifest_cleanup() { :; }
RUNSTATE_LOG=""
run_cleanup
"""], env=self.env | dict(P=str(ROOT / "dev-trio"), RUNSTATE_TMP=str(sentinel)),
                    text=True, capture_output=True, timeout=20)
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertEqual(sentinel.read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
