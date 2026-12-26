"""Backlogs, criteria, audits and answers are read as bytes (#480).

Under a UTF-8 locale macOS awk, sed, tr, cut and grep, and GNU grep, fail on or skip a
byte that is not UTF-8. Every case here runs under a UTF-8 locale and under C and must
give the same output, status and file bytes.
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group
from utf8_locale import utf8_locale

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_COPIES = ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")
NBSP, IDEOGRAPHIC = b"\xc2\xa0", b"\xe3\x80\x80"
DROPPED = ("AGENT_TEAM", "AGY_", "BASHOPTS", "BASH_ENV", "CLAUDE_", "CODEX_", "DEBATE_", "DEV_TRIO_",
           "GENERATOR_", "LANG", "LC_", "MANIFEST_", "RALPH_", "REGISTRY_", "SPEC_TRIO_", "TMUX")


class ByteCase(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="byte-readers-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED)}
        # No models.json or git settings of the user.
        self.env.update(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"))
        self.locales = (utf8_locale(), "C")

    def run_in(self, locale, argv, cwd=None, timeout=60, **env):
        return process_group.run([os.fsencode(a) for a in argv], cwd=cwd or self.root,
                                 env=self.env | {"LC_ALL": locale} | env, stdin=subprocess.DEVNULL,
                                 capture_output=True, timeout=timeout)

    def check_shell(self, script, data, expected, after=None, args=(), **env):
        """SCRIPT, with DATA in the file "$1" and ARGS after it, prints EXPECTED; the file
        then holds AFTER (default: DATA). The file is written afresh for each locale."""
        path = self.root / "input"
        for locale in self.locales:
            with self.subTest(locale=locale, data=data):
                path.write_bytes(data)
                r = self.run_in(locale, ["bash", "-o", "pipefail", "-c", script, "test", path, *args], **env)
                self.assertEqual(r.stdout, expected, r.stderr)
                self.assertEqual(path.read_bytes(), data if after is None else after)

    def executable(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)
        return path

    def git_repo(self, message="baseline"):
        repo = self.root / "repo"
        repo.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "test@example.com"], ["config", "user.name", "Fixture"],
                     ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                      "commit", "-q", "--allow-empty", "-m", message]):
            r = self.run_in("C", ["git", "-C", repo, *args])
            self.assertEqual(r.returncode, 0, r.stderr)
        return repo


class BacklogTests(ByteCase):
    # (backlog, task, backlog with the task checked)
    CASES = (
        (b"- [x] caf\xe9 done\n- [ ] next task\n", b"next task", b"- [x] caf\xe9 done\n- [x] next task\n"),
        (b"notes \xff\n- [ ] caf\xe9 deploy\n- [ ] b\n", b"caf\xe9 deploy", b"notes \xff\n- [x] caf\xe9 deploy\n- [ ] b\n"),
        (b"- [ ] first\n- [ ] caf\xe9\n", b"first", b"- [x] first\n- [ ] caf\xe9\n"),
        # Only the ASCII space after the box is a separator; U+00A0 belongs to the task.
        (b"- [ ] " + NBSP + b"x\n", NBSP + b"x", b"- [x] " + NBSP + b"x\n"),
        ("- [ ] 결제 café\n".encode(), "결제 café".encode(), "- [x] 결제 café\n".encode()),
    )

    def test_pop_top_task(self):
        for plugin in ("ralph-trio", "spec-trio"):
            script = '. "$PLUGIN_ROOT/lib/common.sh"; set +e; pop_top_task "$1"; echo "rc=$?"'
            for data, task, after in self.CASES:
                with self.subTest(plugin=plugin):
                    self.check_shell(script, data, task + b"\nrc=0\n", after, PLUGIN_ROOT=str(ROOT / plugin))
            self.check_shell(script, b"- [x] caf\xe9\n", b"rc=1\n", PLUGIN_ROOT=str(ROOT / plugin))

    def test_spec_trio_counts_selects_and_completes(self):
        # Only the guards around the readers are replaced: they need a whole driver run.
        script = r'''
          . "$PLUGIN_ROOT/lib/verification.sh"; set +e
          spec_check_or_stop() { :; }
          spec_publish_backlog() { mv -f "$1" "$BACKLOG_FILE"; }
          BACKLOG_FILE="$1" BACKLOG_TARGET="$1" COMPLETED=0 ITER=1 REVIEW_LOG=r FIX_PLAN_FILE="$1.fix"
          spec_pending_count; echo "rc=$?"
          spec_select_task; echo "rc=$? $TASK"
          spec_complete_task; echo "rc=$?"'''
        for data, task, after in self.CASES:
            count = b"%d" % data.count(b"- [ ] ")
            self.check_shell(script, data, count + b"\nrc=0\nrc=0 " + task + b"\nrc=0\n", after,
                             PLUGIN_ROOT=str(ROOT / "spec-trio"))

    def test_dry_run_counts_every_pending_task(self):
        # GNU grep under a UTF-8 locale left out the task that holds the byte.
        repo = self.git_repo()
        (repo / "spec.md").write_text("# spec\n")
        for driver, spec in (("ralph-trio/bin/ralph-trio.sh", ()), ("ralph-trio/bin/ralph-debate.sh", ()),
                             ("spec-trio/bin/spec-trio.sh", ("--spec", "spec.md"))):
            for locale in self.locales:
                with self.subTest(driver=driver, locale=locale):
                    (repo / "BACKLOG.md").write_bytes(b"- [ ] caf\xe9\n- [ ] b\n- [ ] c\n")
                    state = tempfile.mkdtemp(dir=self.root)
                    r = self.run_in(
                        locale, ["/bin/bash", ROOT / driver, *spec, "--backlog", "BACKLOG.md", "--max-iter", "0", "--dry-run"],
                        cwd=repo, timeout=120, AGENT_TEAM="bytes", TMUX="",
                        PATH=f"{ROOT}/dev-trio/bin:{ROOT}/debate-conductor/bin:{self.env['PATH']}",
                        RALPH_TRIO_WORKSPACE=state, SPEC_TRIO_WORKSPACE=state)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertIn(b"synthetic backlog drained (3 iters)", r.stderr)


class CriteriaTests(ByteCase):
    HELPERS = '. "$PLUGIN_ROOT/lib/spec-helpers.sh"; '
    PLUGIN = str(ROOT / "spec-trio")

    def check_criteria(self, data, expected):
        self.check_shell(self.HELPERS + 'parse_test_criteria "$1"; echo "rc=$?"', data, expected + b"rc=0\n",
                         PLUGIN_ROOT=self.PLUGIN)

    def test_a_byte_does_not_hide_criteria(self):
        section = "## §5 Tests\n### §5.1 A\n".encode()
        self.check_criteria(b"caf\xe9 intro\n" + section, "§5.1\tA\n".encode())
        self.check_criteria(section + "### §5.2. caf".encode() + b"\xe9 works\n" + "### §5.10 Déploiement\n## §6 x\n### §5.11 no\n".encode(),
                            "§5.1\tA\n§5.2\tcaf".encode() + b"\xe9 works\n" + "§5.10\tDéploiement\n".encode())

    def test_only_ascii_whitespace_separates_an_id_from_its_name(self):
        for space in (NBSP, IDEOGRAPHIC):
            self.check_criteria("## §5 T\n### §5.1".encode() + space + b"Login works\n",
                                "§5.1".encode() + space + b"Login\tworks\n")

    def keywords(self, name, locale, **env):
        return self.run_in(locale, ["bash", "-c", self.HELPERS + 'criterion_keywords "$1"; echo "rc=$? ${LC_ALL}"', "test", name],
                           PLUGIN_ROOT=self.PLUGIN, **env).stdout

    def test_keywords_of_a_name_with_the_byte(self):
        for locale in self.locales:
            with self.subTest(locale=locale):
                self.assertEqual(self.keywords(b"Deploy caf\xe9 upload", locale, PATH="/usr/bin:/bin"), b"deploy upload\nrc=0 " + locale.encode() + b"\n")

    @unittest.skipUnless(sys.platform == "darwin", "GNU tr splits accented words in every locale")
    def test_a_valid_accented_name_keeps_its_words_on_macos(self):
        self.assertEqual(self.keywords("Déploiement upload".encode(), self.locales[0], PATH="/usr/bin:/bin"),
                         f"déploiement upload\nrc=0 {self.locales[0]}\n".encode())

    def test_coverage_reports_partial_and_requeues_nothing(self):
        repo = self.git_repo("deploy the service")
        spec = self.root / "spec.md"
        spec.write_bytes("## §5 T\n### §5.1 deploy caf".encode() + b"\xe9\n")
        requeue = self.root / "requeue.md"
        for locale in self.locales:
            with self.subTest(locale=locale):
                requeue.write_bytes(b"")
                r = self.run_in(locale, ["/bin/bash", ROOT / "spec-trio/bin/spec-coverage.sh", "--spec", spec,
                                         "--repo", repo, "--requeue", requeue, "--quiet"])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(b"0 covered \xc2\xb7 1 partial \xc2\xb7 0 not-covered", r.stdout)
                self.assertEqual(requeue.read_bytes(), b"")


class AnswerTests(ByteCase):
    # (answer, does it count as one?). Only ASCII whitespace is whitespace.
    CASES = ((b"\xe9abc", True), (NBSP, True), (IDEOGRAPHIC, True), (b"", False), (b" \n\t\r\n", False))

    def setUp(self):
        super().setUp()
        self.answer = self.root / "answer"
        self.stub = self.executable("stub/model", f'''#!/bin/sh
cat >/dev/null
while [ "$#" -gt 0 ]; do
  if [ "$1" = --final ]; then exec cat {shlex.quote(str(self.answer))} > "$2"; fi
  shift
done
exec cat {shlex.quote(str(self.answer))}
''')
        config = self.root / "models.json"
        config.write_text(json.dumps({"models": {
            "out": {"command": str(self.stub), "args": ["{prompt}"]},
            "native": {"command": str(self.stub), "args": ["{prompt}"], "final_args": ["--final", "{final}", "{prompt}"]}}}))
        self.env["AGENT_TEAM_MODELS_CONFIG"] = str(config)

    def each(self):
        for data, counts in self.CASES:
            self.answer.write_bytes(data)
            for locale in self.locales:
                yield data, 0 if counts else 5, locale

    def test_registry_run_answer(self):
        script = '. "$1/lib/registry.sh"; shift; registry_run_answer "$@"; exit $?'
        for data, rc, locale in self.each():
            for plugin in REGISTRY_COPIES:
                for args in (("out", "P"), ("out", "P", self.root / "final"), ("native", "P", self.root / "final")):
                    with self.subTest(data=data, locale=locale, plugin=plugin, args=args):
                        (self.root / "final").unlink(missing_ok=True)
                        r = self.run_in(locale, ["bash", "-c", script, "test", ROOT / plugin, *args])
                        self.assertEqual(r.returncode, rc, r.stderr)

    def test_debate_roles(self):
        for data, rc, locale in self.each():
            for model in ("out", "native"):
                with self.subTest(data=data, locale=locale, model=model):
                    r = self.run_in(locale, ["/bin/bash", ROOT / "debate-conductor/lib/ask-generator.sh", "--model", model, "topic"],
                                    AGENT_TEAM="bytes", TMUX="")
                    self.assertEqual(r.returncode, rc, r.stderr)
                    if rc == 0:
                        self.assertEqual(r.stdout, data)

    def test_stage_evidence(self):
        repo = self.git_repo()
        script = '. "$1"; ORIGINAL_DIR="$2"; STAGE_IGNORE_PATHS=(); stage_run planner "$2" "$3" cat "$4"; echo "rc=$? $STAGE_EVIDENCE"'
        for data, rc, locale in self.each():
            for plugin in ("ralph-trio", "spec-trio"):
                with self.subTest(data=data, locale=locale, plugin=plugin):
                    r = self.run_in(locale, ["bash", "-c", script, "test", ROOT / plugin / "lib/stage-result.sh",
                                             repo, self.root / "stage.log", self.answer])
                    self.assertEqual(r.stdout, b"rc=0 stdout\n" if rc == 0 else b"rc=5 none\n", r.stderr)

    def test_registry_extract_response(self):
        for plugin in REGISTRY_COPIES:
            with self.subTest(plugin=plugin):
                self.check_shell('. "$PLUGIN_ROOT/lib/registry.sh"; registry_extract_response "$1"; echo "rc=$?"',
                                 b"noise \xff\n=== RESPONSE ===\ncaf\xe9\nb\n=== END (rc=0) ===\nx\n", b"caf\xe9\nb\nrc=0\n",
                                 PLUGIN_ROOT=str(ROOT / plugin))


class RalphMetaTests(ByteCase):
    def test_an_audit_with_a_byte_that_is_not_utf8(self):
        # The items come from the review result, a JSON file: there the byte is U+FFFD. The
        # reviewer's own bytes stay in the final.
        repo = self.git_repo("ralph iter 1: x")
        commit = self.run_in("C", ["git", "-C", repo, "rev-parse", "HEAD"]).stdout.strip()
        final = self.root / "r.final.md"
        final.write_bytes(b"## Verdict\nNEEDS-FIX \xe2\x80\x94 caf\xe9\n\n## Findings\n### Blocker\n- END OF LIST\n### Major\n- " + commit
                          + b" caf\xe9 item \xe2\x80\x94 why\n- " + commit + b" second \xe2\x80\x94 why\n- END OF LIST\n"
                          b"### Minor\n- END OF LIST\n")
        self.executable("bin/ask-reviewer.sh", f'''#!/bin/bash
. "$(dirname "$0")/../lib/review-result.sh"
printf 'caf\\351 warning\\n' >&2
review_result_parse {shlex.quote(str(final))} 0 > {shlex.quote(str(self.root / "r.json"))} &&
  review_receipt_write "$DEV_TRIO_REVIEW_RECEIPT" {shlex.quote(str(self.root / "r.json"))} {shlex.quote(str(final))}
''')
        self.executable("lib/review-result.sh", (ROOT / "dev-trio/lib/review-result.sh").read_text())
        backlog = self.root / "BACKLOG.md"
        for locale in self.locales:
            with self.subTest(locale=locale):
                backlog.write_bytes(b"- [ ] caf\xe9\n")
                state = Path(tempfile.mkdtemp(dir=self.root))
                r = self.run_in(locale, ["/bin/bash", ROOT / "ralph-trio/bin/ralph-meta.sh", "--since", "1 hour ago",
                                         "--rewrite-backlog", backlog], cwd=repo, AGENT_TEAM="bytes", TMUX="",
                                DEV_TRIO_BIN=str(self.root / "bin"), RALPH_TRIO_WORKSPACE=str(state))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual([line for line in backlog.read_bytes().split(b"\n") if line.startswith(b"- ")],
                                 [b"- [ ] caf\xe9", "- [ ] caf\ufffd item — why".encode(), "- [ ] second — why".encode()])
                audits = list(state.rglob("ralph-meta-*.md"))
                self.assertEqual(len(audits), 1)
                self.assertIn("NEEDS-FIX — caf\ufffd\n".encode(), audits[0].read_bytes())


if __name__ == "__main__":
    unittest.main()
