"""spec-forge gate and lint (RFC 0005 PR 1).

Every case starts from tests/fixtures/valid, copied into a temporary directory,
and changes one thing. A lint case asserts the exact set of rule IDs reported,
so a mutation aimed at one rule fails loudly if it trips another.
"""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[1]
ROOT = PLUGIN.parent
sys.path.insert(0, str(ROOT / "tests"))
from utf8_locale import utf8_locale

CLI = PLUGIN / "bin/spec-forge"
VALID = PLUGIN / "tests/fixtures/valid"
DRAFTS = ("spec.md", "BACKLOG.md", "report.md")


def scrubbed_path():
    dirs = ["/usr/bin", "/bin"]
    for tool in ("jq", "git"):
        found = shutil.which(tool)
        if found and os.path.dirname(found) not in dirs:
            dirs.append(os.path.dirname(found))
    return os.pathsep.join(dirs)


class SpecForgeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="spec-forge-test."))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {
            "PATH": scrubbed_path(),
            "HOME": str(self.tmp / "home"),
            "TMPDIR": str(self.tmp),
            "SPEC_TRIO_BIN": str(ROOT / "spec-trio/bin"),
            "DEBATE_CONDUCTOR_BIN": str(ROOT / "debate-conductor/bin"),
            "LANG": "C.UTF-8",
            # The fixture commit must not pick up the system git config (#315).
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.decision = self.tmp / "design-decision.md"
        shutil.copy(VALID / "decision.md", self.decision)

    def run_cli(self, *args, env=None):
        merged = dict(self.env, **(env or {}))
        return subprocess.run([str(CLI), *args], cwd=self.tmp, env=merged,
                              capture_output=True, text=True, timeout=60)

    def gate(self, *extra):
        return self.run_cli("gate", "--decision", str(self.decision),
                            "--workspace", str(self.tmp / "ws"), *extra)

    def edit(self, path, old, new):
        text = path.read_text()
        self.assertIn(old, text, f"fixture lacks {old!r}")
        path.write_text(text.replace(old, new, 1))


class GateTest(SpecForgeCase):
    def test_confirmed_decision_opens_a_private_run(self):
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        run = Path(result.stdout.strip())
        self.assertEqual(run.parent, (self.tmp / "ws/runs").resolve())
        for path in (run, run.parent, run.parent.parent):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
        self.assertEqual((run / "decision.md").read_bytes(), self.decision.read_bytes())
        meta = json.loads((run / "run.json").read_text())
        self.assertEqual(meta["schema_version"], 1)
        self.assertEqual(meta["run_id"], run.name)
        self.assertEqual(meta["decision"]["path"], str(self.decision.resolve()))
        self.assertEqual(meta["decision"]["sha256"],
                         hashlib.sha256(self.decision.read_bytes()).hexdigest())
        self.assertIsNone(meta["debate"])

    def test_each_run_is_fresh(self):
        first, second = self.gate(), self.gate()
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertNotEqual(first.stdout, second.stdout)

    def test_existing_workspace_and_runs_permissions_are_unchanged(self):
        workspace = self.tmp / "shared"
        runs = workspace / "runs"
        runs.mkdir(parents=True)
        workspace.chmod(0o755)
        runs.chmod(0o775)
        result = self.run_cli("gate", "--decision", str(self.decision),
                              "--workspace", str(workspace))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(workspace.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(runs.stat().st_mode), 0o775)
        self.assertEqual(stat.S_IMODE(Path(result.stdout.strip()).stat().st_mode), 0o700)

    def test_workspace_dot_does_not_change_cwd_permissions(self):
        self.tmp.chmod(0o755)
        result = self.run_cli("gate", "--decision", str(self.decision), "--workspace", ".")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(stat.S_IMODE(self.tmp.stat().st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(Path(result.stdout.strip()).stat().st_mode), 0o700)

    def decision_mutating_tool(self, name, replacement):
        tools = self.tmp / "tools"
        tools.mkdir(exist_ok=True)
        source = self.tmp / "replacement.md"
        source.write_text(replacement)
        tool = tools / name
        real_tool = shutil.which(name, path=self.env["PATH"])
        self.assertIsNotNone(real_tool)
        tool.write_text(f'#!/bin/sh\ncp "$GATE_REPLACEMENT" "$GATE_SOURCE"\nexec "{real_tool}" "$@"\n')
        tool.chmod(0o755)
        return {"PATH": str(tools) + os.pathsep + self.env["PATH"],
                "GATE_REPLACEMENT": str(source), "GATE_SOURCE": str(self.decision)}

    def test_source_change_after_validation_does_not_change_published_snapshot(self):
        original = self.decision.read_bytes()
        invalid = original.decode().replace("상태: 확정", "상태: 미결정")
        # od is invoked after validation and before publication; its stub
        # changes the original at that precise boundary.
        env = self.decision_mutating_tool("od", invalid)
        result = self.run_cli("gate", "--decision", str(self.decision),
                              "--workspace", str(self.tmp / "ws"), env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.decision.read_text(), invalid)
        run = Path(result.stdout.strip())
        self.assertEqual((run / "decision.md").read_bytes(), original)
        metadata = json.loads((run / "run.json").read_text())
        self.assertEqual(metadata["decision"]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertFalse(list(self.tmp.glob("spec-forge-gate.*")))

    def test_source_change_before_validation_cannot_make_invalid_snapshot_valid(self):
        valid = self.decision.read_text()
        self.decision.write_text(valid.replace("상태: 확정", "상태: 미결정"))
        # The placeholder scan is the first validation command; swap the
        # source immediately before it while leaving the captured bytes alone.
        env = self.decision_mutating_tool("grep", valid)
        result = self.run_cli("gate", "--decision", str(self.decision),
                              "--workspace", str(self.tmp / "ws"), env=env)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("must start with 확정", result.stderr)
        self.assertEqual(self.decision.read_text(), valid)
        self.assertFalse((self.tmp / "ws/runs").exists())
        self.assertFalse(list(self.tmp.glob("spec-forge-gate.*")))

    def assert_refused(self, needle, *extra):
        result = self.gate(*extra)
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(needle, result.stderr)
        self.assertFalse((self.tmp / "ws/runs").exists() and any((self.tmp / "ws/runs").iterdir()))

    def test_undecided_status_is_refused(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인",
                  "- 상태: 미결정 — 사용자 선택이 확인된 뒤 확정으로 변경")
        self.assert_refused("must start with 확정")

    def test_missing_status_is_refused(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인\n", "")
        self.assert_refused("required field '상태' is missing")

    def test_placeholder_is_refused(self):
        self.edit(self.decision, "`python3 -m unittest tests.test_reports -v`", "__ACCEPTANCE_COMMAND__")
        self.assert_refused("placeholder __ACCEPTANCE_COMMAND__")

    def test_empty_required_field_is_refused(self):
        self.edit(self.decision,
                  "- 허용할 인터페이스 변경·호환성 요구: `GET /reports/{id}` 응답 형식 유지. `?refresh=1` 추가 허용.",
                  "- 허용할 인터페이스 변경·호환성 요구:")
        self.assert_refused("'허용할 인터페이스 변경·호환성 요구' is empty")

    def test_indented_continuation_fills_a_field(self):
        self.edit(self.decision,
                  "- 허용할 인터페이스 변경·호환성 요구: `GET /reports/{id}` 응답 형식 유지. `?refresh=1` 추가 허용.",
                  "- 허용할 인터페이스 변경·호환성 요구:\n  `GET /reports/{id}` 응답 형식 유지.")
        self.assertEqual(self.gate().returncode, 0)

    def test_indented_status_uses_first_nonempty_value(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인",
                  "- 상태:\n  확정 — 2026-10-06 사용자 확인\n  추가 설명")
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_indented_unconfirmed_status_is_refused(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인",
                  "- 상태:\n  미결정\n  확정 예정")
        self.assert_refused("must start with 확정")

    def test_commented_status_is_not_read(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인\n", "<!--\n- 상태: 확정 — 2026-10-06 사용자 확인\n-->\n")
        self.assert_refused("4: field '상태' " + "is inside an HTML comment or a code fence")
        self.assert_refused("required field '상태' is missing")

    def test_fenced_status_is_not_read(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인\n", "```\n- 상태: 확정 — 2026-10-06 사용자 확인\n```\n")
        self.assert_refused("4: field '상태' " + "is inside an HTML comment or a code fence")

    def test_field_with_a_comment_marker_is_refused(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인", "- 상태: <!-- 확정 --> 미결정")
        self.assert_refused("3: field '상태' " + "is inside an HTML comment or a code fence")
        self.decision.write_text(self.decision.read_text().replace(
            "- 상태: <!-- 확정 --> 미결정", "- 상태: 확정 <!-- 2026-10-06 -->"))
        self.assert_refused("3: field '상태' " + "is inside an HTML comment or a code fence")

    def test_commented_value_does_not_fill_a_field(self):
        self.edit(self.decision,
                  "- 허용할 인터페이스 변경·호환성 요구: `GET /reports/{id}` 응답 형식 유지. `?refresh=1` 추가 허용.",
                  "- 허용할 인터페이스 변경·호환성 요구: <!-- 나중에\n  `GET /reports/{id}` 유지 -->")
        self.assert_refused("field '허용할 인터페이스 변경·호환성 요구' " + "is inside an HTML comment or a code fence")

    def test_comment_line_inside_a_value_keeps_the_field_open(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인", "- 상태:\n<!-- 검토 메모 -->\n  확정 — 2026-10-06 사용자 확인")
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_indented_fence_fills_a_field(self):
        self.edit(self.decision, "- 수용 기준과 실제 검사 명령: `python3 -m unittest tests.test_reports -v`",
                  "- 수용 기준과 실제 검사 명령:\n  ```\n  python3 -m unittest tests.test_reports -v\n  ```")
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_code_span_comment_marker_cannot_hide_a_visible_field(self):
        self.decision.write_text("`<!--`\n- 상태: 미결정\n`-->`\n\n" + self.decision.read_text())
        self.assert_refused("2: field '상태' is inside an HTML comment or a code fence")

    def test_field_in_an_indented_fence_is_refused(self):
        self.edit(self.decision, "- 상태: 확정 — 2026-10-06 사용자 확인\n", " ```\n- 상태: 확정 — 2026-10-06 사용자 확인\n ```\n")
        self.assert_refused("4: field '상태' is inside an HTML comment or a code fence")

    def test_hidden_field_after_an_earlier_mention_of_its_label_is_refused(self):
        self.decision.write_text(self.decision.read_text() + "<!-- 상태 메모: - 상태: 미결정 -->\n")
        self.assert_refused("field '상태' is inside an HTML comment or a code fence")

    def test_empty_indented_fence_does_not_fill_a_field(self):
        self.edit(self.decision, "- 수용 기준과 실제 검사 명령: `python3 -m unittest tests.test_reports -v`", "- 수용 기준과 실제 검사 명령:\n  ```\n  ```")
        self.assert_refused("'수용 기준과 실제 검사 명령' is empty")

    def test_blank_indented_fence_does_not_fill_a_field(self):
        self.edit(self.decision, "- 수용 기준과 실제 검사 명령: `python3 -m unittest tests.test_reports -v`", "- 수용 기준과 실제 검사 명령:\n  ```\n    \n  ```")
        self.assert_refused("'수용 기준과 실제 검사 명령' is empty")

    def test_duplicate_field_is_refused(self):
        self.decision.write_text(self.decision.read_text() + "- 수용 기준과 실제 검사 명령: `true`\n")
        self.assert_refused("appears 2 times")

    def test_missing_file_and_bad_arguments(self):
        self.decision.unlink()
        self.assertEqual(self.gate().returncode, 2)
        self.assertEqual(self.run_cli("gate").returncode, 2)
        self.assertEqual(self.run_cli("gate", "--bogus").returncode, 2)
        self.assertEqual(self.run_cli("audit").returncode, 2)
        self.assertEqual(self.run_cli("gate", "--help").returncode, 0)

    def debate(self, critic=True):
        debate_dir = self.tmp / "debate-20261001-090000"
        debate_dir.mkdir()
        if critic:
            (debate_dir / "round-2-crit.md").write_text("Verdict: STRENGTHEN\n")
        receipt = self.tmp / "receipt.json"
        receipt.write_text(json.dumps({
            "schema_version": 1, "debate_dir": str(debate_dir.resolve()), "last_round": 2,
            "critic_round": 2 if critic else None,
            "critic_file": "round-2-crit.md" if critic else None}))
        return debate_dir, receipt

    def test_debate_receipt_is_recorded(self):
        debate_dir, receipt = self.debate()
        result = self.gate("--debate-receipt", str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        meta = json.loads((Path(result.stdout.strip()) / "run.json").read_text())
        self.assertEqual(meta["debate"], {
            "receipt": str(receipt.resolve()), "debate_dir": str(debate_dir.resolve()),
            "critic_round": 2, "critic_file": "round-2-crit.md"})

    def test_debate_without_critic_round_warns(self):
        _, receipt = self.debate(critic=False)
        result = self.gate("--debate-receipt", str(receipt))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no completed critic round", result.stderr)

    def test_moved_debate_transcripts_are_refused(self):
        debate_dir, receipt = self.debate()
        shutil.rmtree(debate_dir)
        self.assert_refused("transcripts moved", "--debate-receipt", str(receipt))

    def test_missing_debate_conductor_is_refused(self):
        _, receipt = self.debate()
        result = self.run_cli("gate", "--decision", str(self.decision), "--workspace",
                              str(self.tmp / "ws"), "--debate-receipt", str(receipt),
                              env={"DEBATE_CONDUCTOR_BIN": str(self.tmp / "nowhere")})
        self.assertEqual(result.returncode, 2)
        self.assertIn("DEBATE_CONDUCTOR_BIN", result.stderr)


class LintTest(SpecForgeCase):
    def setUp(self):
        super().setUp()
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.run_dir = Path(result.stdout.strip())
        for name in DRAFTS:
            shutil.copy(VALID / name, self.run_dir / name)

    def lint(self, env=None):
        return self.run_cli("lint", "--run", str(self.run_dir), env=env)

    def rules(self):
        result = self.lint()
        report = json.loads((self.run_dir / "lint.json").read_text())
        found = {v["rule"] for v in report["violations"]}
        self.assertEqual(result.returncode, 5 if found else 0, result.stdout + result.stderr)
        self.assertEqual(report["ok"], not found)
        lines = [l for l in result.stdout.splitlines() if l]
        self.assertEqual(len(lines), len(report["violations"]))
        return found

    def spec(self, old, new):
        self.edit(self.run_dir / "spec.md", old, new)

    def backlog(self, old, new):
        self.edit(self.run_dir / "BACKLOG.md", old, new)

    def report(self, old, new):
        self.edit(self.run_dir / "report.md", old, new)

    def test_valid_draft_is_clean(self):
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        report = json.loads((self.run_dir / "lint.json").read_text())
        self.assertTrue(report["ok"])
        self.assertEqual(sorted(report["files"]), sorted(DRAFTS))
        self.assertEqual(stat.S_IMODE((self.run_dir / "lint.json").stat().st_mode), 0o600)

    def test_criteria_match_spec_trio_parser(self):
        out = subprocess.run(
            ["bash", "-c", '. "$1"; parse_test_criteria "$2" | cut -f1',
             "_", str(ROOT / "spec-trio/lib/spec-helpers.sh"), str(self.run_dir / "spec.md")],
            capture_output=True, text=True, check=True).stdout.split()
        self.assertEqual(out, ["§5.1", "§5.2"])

    def test_violation_line_format(self):
        self.spec("- `python3 -m unittest tests.test_reports.CacheTest -v`", "- the cache is hit")
        result = self.lint()
        self.assertEqual(result.stdout.strip(),
                         "spec.md:28: S4 §5.1 has no command; quote at least one check in backticks")

    def test_F1_missing_file(self):
        (self.run_dir / "report.md").unlink()
        self.assertEqual(self.rules(), {"F1"})

    def test_S1_missing_section(self):
        self.spec("## §6 Non-goals\n", "")
        self.report("| §6 | 채택 대안·기각 대안과 이유 |\n", "")
        self.assertEqual(self.rules(), {"S1"})

    def test_S1_duplicate_and_out_of_order(self):
        (self.run_dir / "spec.md").write_text((self.run_dir / "spec.md").read_text() + "\n## §2 Again\n")
        self.assertEqual(self.rules(), {"S1"})
        self.assertIn("duplicate section ## §2", self.lint().stdout)

    def test_S2_no_criteria(self):
        self.spec("### §5.1 Cache hit", "### Cache hit")
        self.spec("### §5.2 Refresh bypass", "### Refresh bypass")
        self.backlog("(§2, §3.1, §5.1)", "(§2, §3.1)")
        self.backlog("(§3.2, §5.2)", "(§3.2)")
        self.report("| §5.1 | 수용 기준과 실제 검사 명령 |\n| §5.2 | acceptance |\n", "")
        self.assertEqual(self.rules(), {"S2"})

    def test_S2_fenced_criterion_counted_by_spec_trio(self):
        self.spec("python3 -m unittest tests.test_reports.RefreshTest -v\n",
                  "python3 -m unittest tests.test_reports.RefreshTest -v\n### §5.9 not a criterion\n")
        self.assertEqual(self.rules(), {"S2"})
        self.assertIn("spec-trio counts §5.9", self.lint().stdout)

    def test_S2_fenced_heading_hides_criterion_from_spec_trio(self):
        self.spec("### §5.2 Refresh bypass", "```text\n## §9 example\n```\n\n### §5.2 Refresh bypass")
        self.assertEqual(self.rules(), {"S2"})
        self.assertIn("spec-trio does not see §5.2", self.lint().stdout)

    def test_S2_commented_duplicate_is_reported_at_its_own_line(self):
        self.spec("### §5.1 Cache hit",
                  "<!--\n### §5.1 Old example\n-->\n### §5.1 Cache hit")
        result = self.lint()
        self.assertEqual(result.returncode, 5, result.stderr)
        violations = json.loads((self.run_dir / "lint.json").read_text())["violations"]
        self.assertEqual({v["rule"] for v in violations}, {"S2"})
        commented_line = (self.run_dir / "spec.md").read_text().splitlines().index("### §5.1 Old example") + 1
        self.assertEqual([(v["line"], v["rule"]) for v in violations], [(commented_line, "S2")])

    def test_S2_fenced_duplicate_is_not_confused_with_real_criterion(self):
        self.spec("python3 -m unittest tests.test_reports.RefreshTest -v\n",
                  "python3 -m unittest tests.test_reports.RefreshTest -v\n### §5.1 example\n")
        self.assertEqual(self.rules(), {"S2"})
        self.assertIn("spec-trio counts §5.1", self.lint().stdout)

    def test_S2_commented_h2_hides_real_criteria_even_with_matching_id(self):
        self.spec("### §5.1 Cache hit",
                  "<!--\n### §5.1 Old\n## §6 Old\n-->\n### §5.1 Cache hit")
        self.assertEqual(self.rules(), {"S2"})
        output = self.lint().stdout
        self.assertIn("spec-trio counts §5.1", output)
        self.assertIn("spec-trio does not see §5.1", output)
        self.assertIn("spec-trio does not see §5.2", output)

    def test_raw_criterion_before_section_five_does_not_shift_line_matching(self):
        self.spec("## §2 Interfaces", "<!--\n### §5.1 old note\n-->\n## §2 Interfaces")
        self.assertEqual(self.rules(), set())

    def test_S1_heading_in_a_longer_fence_does_not_count(self):
        self.spec("## §6 Non-goals", "````\n```\n## §6 Non-goals")
        (self.run_dir / "spec.md").write_text((self.run_dir / "spec.md").read_text() + "````\n")
        self.assertEqual(self.rules(), {"S1", "P1"})

    def test_S3_duplicate_criterion(self):
        self.spec("## §6 Non-goals", "### §5.1 Cache hit again\n\n- `true`\n\n## §6 Non-goals")
        self.assertEqual(self.rules(), {"S3"})

    def test_S4_criterion_without_command(self):
        self.spec("- `python3 -m unittest tests.test_reports.CacheTest -v`", "- the cache is hit")
        self.assertEqual(self.rules(), {"S4"})

    def test_S4_commented_command_does_not_count(self):
        self.spec("- `python3 -m unittest tests.test_reports.CacheTest -v`",
                  "<!-- `python3 -m unittest tests.test_reports.CacheTest -v` -->")
        self.assertEqual(self.rules(), {"S4"})

    def test_B1_near_miss_task(self):
        self.backlog("- [x] (§4)", "* [ ] (§5.1) Also check the cache.\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B1"})

    def test_B1_fenced_task(self):
        self.backlog("- [x] (§4)", "```\n- [ ] (§5.1) example\n```\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B1"})

    def test_commented_tasks_are_rejected_and_do_not_cover_criteria(self):
        backlog = self.run_dir / "BACKLOG.md"
        backlog.write_text("# Backlog\n<!-- example\n- [ ] (§5.1) example\n"
                           "```\n- [ ] (§5.2) example -->\n")
        result = self.lint()
        self.assertEqual(result.returncode, 5, result.stderr)
        violations = json.loads((self.run_dir / "lint.json").read_text())["violations"]
        self.assertEqual({v["rule"] for v in violations}, {"B1", "B4"})
        commented = [v for v in violations if "inside an HTML comment" in v["message"]]
        self.assertEqual([v["line"] for v in commented], [3, 5])
        self.assertEqual(len([v for v in violations if v["rule"] == "B4"]), 2)

    def test_inline_commented_citation_does_not_cover_a_criterion(self):
        self.backlog("(§3.2, §5.2)", "(§3.2) <!-- (§5.2) -->")
        self.assertEqual(self.rules(), {"B4"})

    def test_closed_comment_does_not_hide_later_real_task(self):
        self.backlog("- [x] (§4)", "<!-- example\nignored\n-->\n- [ ] (§5.1) real\n- [x] (§4)")
        self.assertEqual(self.rules(), set())

    def test_longer_fence_is_not_closed_by_a_shorter_one(self):
        path = self.run_dir / "BACKLOG.md"
        path.write_text("````\n```\n" + path.read_text() + "````\n")
        self.assertEqual(self.rules(), {"B1", "B4"})

    def test_tilde_fence_is_not_closed_by_backticks(self):
        self.backlog("- [x] (§4)", "~~~\n```\n- [ ] (§5.1) example\n~~~\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B1"})

    def test_longer_closing_fence_closes(self):
        self.backlog("- [x] (§4)", "```\nexample\n`````\n- [ ] (§5.1) real\n- [x] (§4)")
        self.assertEqual(self.rules(), set())

    def test_fence_closer_with_text_does_not_close(self):
        self.backlog("- [x] (§4)", "```\n``` not a closer\n- [ ] (§5.1) example\n```\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B1"})

    def test_B1_no_pending_task(self):
        path = self.run_dir / "BACKLOG.md"
        path.write_text(path.read_text().replace("- [ ]", "- [x]"))
        self.assertEqual(self.rules(), {"B1", "B4"})

    def test_B2_task_without_citation(self):
        self.backlog("- [x] (§4)", "- [ ] Tidy up.\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B2"})

    def test_seeded_spec_trio_backlog_rows_cite_in_parentheses(self):
        """spec-trio's bootstrap BACKLOG shows the citation form this lint reads.

        Its rows carry `(replace this)` placeholders (P2) until filled in, but
        none may read as uncited (B2): a row written by following the template
        must pass B2 once the placeholder text is replaced.
        """
        template = ROOT / "spec-trio/prompts/BACKLOG.md.template"
        (self.run_dir / "BACKLOG.md").write_text(template.read_text())
        self.lint()
        report = json.loads((self.run_dir / "lint.json").read_text())
        self.assertNotIn("B2", {v["rule"] for v in report["violations"]})
        filled = template.read_text().replace("(replace this) ", "")
        (self.run_dir / "BACKLOG.md").write_text(filled)
        self.lint()
        report = json.loads((self.run_dir / "lint.json").read_text())
        self.assertEqual({v["rule"] for v in report["violations"]} & {"B2", "P2"}, set())

    def test_B3_unknown_citation(self):
        self.backlog("- [x] (§4)", "- [ ] (spec §7.1) Something else.\n- [x] (§4)")
        self.assertEqual(self.rules(), {"B3"})

    def test_B4_uncited_criterion(self):
        self.backlog("(§3.2, §5.2)", "(spec §3.2)")
        self.assertEqual(self.rules(), {"B4"})

    def test_requeue_citation_form_counts(self):
        self.backlog("(§3.2, §5.2)", "(§3.2)")
        self.backlog("- [x] (§4)", "- [ ] (spec coverage gap §5.2) Refresh bypass\n- [x] (§4)")
        self.assertEqual(self.rules(), set())

    def test_P1_missing_row(self):
        self.report("| §3.2 | 허용할 인터페이스 변경·호환성 요구 |\n", "")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_unknown_label(self):
        self.report("| §5.2 | acceptance |", "| §5.2 | the user said so |")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_row_for_undefined_section(self):
        self.report("| §6 |", "| §7 | 채택 대안·기각 대안과 이유 |\n| §6 |")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_missing_table(self):
        self.report("## Provenance", "## Origins")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_commented_report_does_not_count(self):
        path = self.run_dir / "report.md"
        path.write_text("<!--\n" + path.read_text() + "-->\n")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_report_in_a_longer_fence_does_not_count(self):
        path = self.run_dir / "report.md"
        path.write_text("````\n```\n" + path.read_text() + "````\n")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_commented_heading_hides_the_table(self):
        self.report("## Provenance", "<!-- ## Provenance -->")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_commented_row_does_not_cover_a_section(self):
        row = "| §3.2 | 허용할 인터페이스 변경·호환성 요구 |"
        self.report(row, "<!-- " + row + " -->")
        self.assertEqual(self.rules(), {"P1"})
        self.report("<!-- " + row + " -->", "<!--\n" + row + "\n-->")
        self.assertEqual(self.rules(), {"P1"})

    def test_P1_comment_inside_a_row_is_not_a_label(self):
        self.report("| §5.2 | acceptance |", "| §5.2 | acceptance <!-- , the user said so --> |")
        self.assertEqual(self.rules(), set())

    def test_P1_closed_comment_does_not_hide_later_rows(self):
        self.report("## Provenance", "<!-- drafting notes -->\n\n## Provenance")
        self.assertEqual(self.rules(), set())

    def test_draft_change_during_lint_does_not_change_checked_digest(self):
        spec = self.run_dir / "spec.md"
        original = spec.read_bytes()
        invalid = original.decode().replace("## §6 Non-goals", "## Non-goals")
        replacement = self.tmp / "replacement.md"
        replacement.write_text(invalid)
        # sort first runs after every draft has been scanned and before the
        # digests are taken; its stub replaces spec.md at that boundary.
        tools = self.tmp / "tools"
        tools.mkdir()
        real_sort = shutil.which("sort", path=self.env["PATH"])
        self.assertIsNotNone(real_sort)
        (tools / "sort").write_text(f'#!/bin/sh\ncp "{replacement}" "{spec}"\nexec "{real_sort}" "$@"\n')
        (tools / "sort").chmod(0o755)

        result = self.lint(env={"PATH": str(tools) + os.pathsep + self.env["PATH"]})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(spec.read_text(), invalid)
        report = json.loads((self.run_dir / "lint.json").read_text())
        self.assertTrue(report["ok"])
        self.assertEqual(report["files"]["spec.md"], hashlib.sha256(original).hexdigest())
        # A rerun reads the replacement: §6 is gone, and so is the target of its row.
        self.assertEqual(self.rules(), {"S1", "P1"})

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 file")
    def test_unreadable_draft_is_an_io_failure(self):
        spec = self.run_dir / "spec.md"
        spec.chmod(0)
        self.addCleanup(spec.chmod, 0o600)
        result = self.lint()
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("cannot read", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse((self.run_dir / "lint.json").exists())

    def test_lint_json_directory_is_not_written_into(self):
        target = self.run_dir / "lint.json"
        target.mkdir()
        result = self.lint()
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertIn("is a directory or a symbolic link", result.stderr)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(list(self.run_dir.glob("lint.json.tmp.*")), [])

    def test_lint_json_symlink_is_not_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        target = self.run_dir / "lint.json"
        target.symlink_to(outside)
        result = self.lint()
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(target.is_symlink())
        self.assertEqual(list(self.run_dir.glob("lint.json.tmp.*")), [])

    def test_P2_template_placeholder(self):
        self.spec("- Background job processing (alternative B, rejected).",
                  "- Background job processing (alternative B, rejected).\n- <thing this spec does not address>")
        self.assertEqual(self.rules(), {"P2"})

    def test_P2_upper_snake_placeholder(self):
        self.report("- 없음", "- __OPEN_QUESTION__")
        self.assertEqual(self.rules(), {"P2"})

    def test_sourced_lint_reads_every_draft_whatever_the_callers_ifs(self):
        # bin/spec-forge restores IFS itself, so only a direct call shows this
        # (#458). The placeholder is there because the loop that looks for them
        # reports no P2 and still succeeds when the file list is one word.
        self.report("- 없음", "- __OPEN_QUESTION__")
        script = ('SPEC_FORGE_ROOT="$1"; for lib in common plugin-deps lint; do . "$1/lib/$lib.sh"; done; '
                  'eval "$3"; sf_lint --run "$2"; rc=$?; printf "IFS=%q\\n" "${IFS-unset}"; exit "$rc"')

        def lint_under(before):
            (self.run_dir / "lint.json").unlink(missing_ok=True)
            result = subprocess.run(["/bin/bash", "-uc", script, "_", str(PLUGIN), str(self.run_dir), before],
                                    cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=60)
            *lines, ifs = result.stdout.splitlines()
            report = json.loads((self.run_dir / "lint.json").read_text())
            return (result.returncode, lines, result.stderr, report["files"], report["violations"]), ifs

        expected, _ = lint_under(r"IFS=$' \t\n'")
        self.assertEqual(expected[0], 5, expected)
        self.assertEqual({v["rule"] for v in expected[4]}, {"P2"})
        self.assertEqual(sorted(expected[3]), sorted(DRAFTS))
        for before, after in (("IFS=", "''"), ("IFS=:", ":")):
            with self.subTest(before=before):
                self.assertEqual(lint_under(before), (expected, f"IFS={after}"))

    def test_a_non_utf8_byte_in_a_criterion_name_is_linted_under_a_utf8_locale(self):
        # #480: macOS cut and awk fail on the byte under a UTF-8 locale.
        spec = self.run_dir / "spec.md"
        text = spec.read_bytes()
        head = b"### \xc2\xa75.1 "
        self.assertEqual(text.count(head), 1)
        spec.write_bytes(text.replace(head, head + b"caf\xe9 "))
        for name in (utf8_locale(), "C"):
            with self.subTest(locale=name):
                result = self.lint(env={"LC_ALL": name})
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_a_unicode_space_after_an_id_is_a_malformed_id(self):
        # spec-trio's parser and the lint scan must split a heading alike (#480).
        text = (self.run_dir / "spec.md").read_text(encoding="utf-8")
        for space in ("\u00a0", "\u3000"):
            (self.run_dir / "spec.md").write_text(text.replace("### §5.2 ", "### §5.2" + space), encoding="utf-8")
            for name in (utf8_locale(), "C"):
                with self.subTest(space=space, locale=name):
                    self.assertIn("S2 malformed ", self.lint(env={"LC_ALL": name}).stdout)

    def test_a_violation_that_quotes_a_non_utf8_byte_is_printed(self):
        spec = self.run_dir / "spec.md"
        text = spec.read_bytes()
        head = b"### \xc2\xa75.1 "
        spec.write_bytes(text.replace(head, b"### \xc2\xa75.1caf\xe9 "))
        reports = []
        for name in (utf8_locale(), "C"):
            result = subprocess.run([str(CLI), "lint", "--run", str(self.run_dir)], cwd=self.tmp,
                                    env=dict(self.env, LC_ALL=name), capture_output=True, timeout=60)
            count = len(json.loads((self.run_dir / "lint.json").read_text())["violations"])
            self.assertEqual((result.returncode, len(result.stdout.splitlines())), (5, count), result.stderr)
            reports.append(result.stdout)
        self.assertEqual(reports[0], reports[1])
        self.assertIn(b"caf\xe9", reports[0])

    def test_not_a_run_directory(self):
        (self.run_dir / "run.json").unlink()
        self.assertEqual(self.lint().returncode, 2)

    def test_missing_spec_trio(self):
        result = self.lint(env={"SPEC_TRIO_BIN": str(self.tmp / "nowhere")})
        self.assertEqual(result.returncode, 2)
        self.assertIn("SPEC_TRIO_BIN", result.stderr)

    def test_spec_forge_host_overrides_other_plugins_host_environment(self):
        tools = self.tmp / "host-tools"
        tools.mkdir()
        calls = self.tmp / "plugin-list-calls"
        for host in ("claude", "codex"):
            tool = tools / host
            tool.write_text(f'#!/bin/sh\nprintf "{host}\\n" >> "$PLUGIN_CALLS"\n'
                            f'printf "%s\\n" "$PLUGIN_{host.upper()}_LIST"\n')
            tool.chmod(0o755)
        codex_plugin = self.tmp / "home/.codex/plugins/cache/pandas-studio/spec-trio/0.1.0"
        codex_plugin.parent.mkdir(parents=True)
        shutil.copytree(ROOT / "spec-trio", codex_plugin)
        claude_list = json.dumps([{"id": "spec-trio@pandas-studio", "enabled": True,
                                   "scope": "user", "installPath": str(ROOT / "spec-trio")}])
        codex_list = json.dumps({"installed": [{"pluginId": "spec-trio@pandas-studio",
                                                "installed": True, "enabled": True,
                                                "version": "0.1.0"}]})
        for host, conflicting in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(host=host):
                calls.unlink(missing_ok=True)
                overrides = {"PATH": str(tools) + os.pathsep + self.env["PATH"],
                             "SPEC_TRIO_BIN": "", "SPEC_FORGE_PM_HOST": host,
                             "SPEC_TRIO_PM_HOST": conflicting, "RALPH_TRIO_PM_HOST": conflicting,
                             "PLUGIN_CALLS": str(calls), "PLUGIN_CLAUDE_LIST": claude_list,
                             "PLUGIN_CODEX_LIST": codex_list}
                result = self.lint(env=overrides)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls.read_text().splitlines(), [host])
                # Sourcing the helpers in a longer-lived shell must not leak
                # spec-forge's temporary host choice into the caller.
                script = ('. "$1/lib/common.sh"; . "$1/lib/plugin-deps.sh"; '
                          'sf_resolve SPEC_TRIO_BIN spec-trio@pandas-studio spec-coverage.sh || exit; '
                          'printf "%s|%s\\n" "$SPEC_TRIO_PM_HOST" "$RALPH_TRIO_PM_HOST"')
                resolved = subprocess.run(["/bin/bash", "-c", script, "_", str(PLUGIN)],
                                          cwd=self.tmp, env=self.env | overrides, text=True,
                                          capture_output=True, timeout=60)
                self.assertEqual(resolved.returncode, 0, resolved.stderr)
                self.assertEqual(resolved.stdout.strip(), f"{conflicting}|{conflicting}")


class SpecTrioCompatibilityTest(SpecForgeCase):
    """A clean draft is accepted by the spec-trio tools that will consume it."""

    def test_spec_trio_accepts_the_valid_draft(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        for name in ("spec.md", "BACKLOG.md"):
            shutil.copy(VALID / name, repo / name)
        git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=self.env)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "init"], cwd=repo,
                       check=True, env=self.env)
        env = dict(self.env, SPEC_TRIO_WORKSPACE=str(self.tmp / "spec-trio-ws"))
        dry = subprocess.run([str(ROOT / "spec-trio/bin/spec-trio.sh"), "--spec", "spec.md",
                              "--backlog", "BACKLOG.md", "--max-iter", "1", "--dry-run"],
                             cwd=repo, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("pending=2", dry.stdout + dry.stderr)
        cov = subprocess.run([str(ROOT / "spec-trio/bin/spec-coverage.sh"), "--spec", "spec.md"],
                             cwd=repo, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(cov.returncode, 0, cov.stdout + cov.stderr)
        self.assertIn("§5.1", cov.stdout)
        self.assertIn("§5.2", cov.stdout)


if __name__ == "__main__":
    unittest.main()
