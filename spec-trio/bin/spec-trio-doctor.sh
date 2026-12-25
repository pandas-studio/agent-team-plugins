#!/usr/bin/env bash
# spec-trio-doctor.sh — environment probe + stub smoke for spec-trio.
#
# Usage: spec-trio-doctor.sh
#
# Checks:
#   1. Required tools on PATH: bash, git, jq, sha256sum/shasum.
#   2. Optional tools: tmux (team-name detection), claude (real runs).
#   3. Plugin layout intact (bin/, lib/, lib/roles/, prompts/).
#   4. Cross-plugin dependencies, found as the driver finds them (DEV_TRIO_BIN, then
#      PATH, then `claude plugin list`; the source is shown):
#        - ask-reviewer.sh / ask-researcher.sh from dev-trio plugin (always required
#          unless --dry-run / --autoship / --no-research; warn-not-fail here, but an
#          override that names no such script fails).
#   5. Stub smoke: runs spec-trio.sh --dry-run --max-iter 1 in a temp dir and
#      asserts the three stage manifests are well-formed with the spec-* variant
#      strings and verdict=SHIP on the dry-run reviewer manifest.
#   6. Stub-CLI smoke (Stage 3): the reviewer verdict MUST come from ask-reviewer's
#      --output-last-message (.final.md), not the decoy stdout, and the .final.md
#      MUST land in spec-trio's durable log tree (pinned DEV_TRIO_LOG_DIR).
#   7. Stub-CLI smoke (Stage 1.5): a planner `## NEED RESEARCH` block fetches
#      ask-researcher.sh research pre-coding and grafts it into the first coder prompt;
#      failed research is not injected and (under --autoship) routes to NEEDS-FIX.
#
# Stub smokes are *necessary but not sufficient* — verdict / scope-gate /
# parse-affecting changes need a real-CLI dry-run on top (and the comprehensive
# tests/smoke-pr5.sh which exercises both scope gates plus coverage rollup).
set -uo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "spec-trio-doctor: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
# Print text as written: a caller can turn xpg_echo on (BASH_ENV, BASHOPTS), and
# echo would then act on a backslash in a path or a task (#435).
shopt -u xpg_echo

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

GREEN=$'\033[1;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[1;31m'
DIM=$'\033[2m'
RESET=$'\033[0m'

ok()   { printf '  %s✓%s %s\n' "$GREEN"  "$RESET" "$1"; }
warn() { printf '  %s!%s %s\n' "$YELLOW" "$RESET" "$1"; }
fail() { printf '  %s✗%s %s\n' "$RED"    "$RESET" "$1"; FAILED=1; }
note() { printf '    %s%s%s\n' "$DIM"    "$1"     "$RESET"; }

FAILED=0
if [ -f "$PLUGIN_ROOT/lib/plugin-deps.sh" ]; then
  # shellcheck source=SCRIPTDIR/../lib/plugin-deps.sh
  . "$PLUGIN_ROOT/lib/plugin-deps.sh"
fi

# report_dep VAR PLUGIN SCRIPT NEEDED-FOR MISSING-HINT — resolve SCRIPT the way the
# drivers do (lib/plugin-deps.sh) and report where it came from. Sets DEP_FOUND.
report_dep() {
  local rc=0
  DEP_FOUND=""
  if ! command -v resolve_plugin_script >/dev/null 2>&1; then
    fail "$3 — cannot check: lib/plugin-deps.sh did not load"
    return 1
  fi
  resolve_plugin_script "$1" "$2@pandas-studio" "$3" || rc=$?
  case "$rc" in
    0) DEP_FOUND="$RESOLVED_SCRIPT"
       ok "$3 — $RESOLVED_SCRIPT (via $RESOLVED_SOURCE; $2 plugin; $4)" ;;
    2) fail "$3 — $RESOLVED_WHY (it must name the $2 plugin's bin/ directory)" ;;
    *) warn "$3 — missing: $RESOLVED_WHY ($5)" ;;
  esac
}

echo "spec-trio doctor — plugin root: $PLUGIN_ROOT"
echo

echo "1. Required tools"
for t in bash git jq; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t — $(command -v "$t")"
  else fail "$t — missing (REQUIRED)"; fi
done
if command -v sha256sum >/dev/null 2>&1; then ok "sha256sum — $(command -v sha256sum)"
elif command -v shasum >/dev/null 2>&1; then ok "shasum — $(command -v shasum) (manifest.sh fallback)"
else fail "neither sha256sum nor shasum found — manifest prompt-hashing will fail"; fi

echo
echo "2. Optional tools"
for t in tmux claude codex; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t — $(command -v "$t")"
  else
    case "$t" in
      tmux)   warn "tmux — missing (team-name detection falls back to AGENT_TEAM env / 'default')" ;;
      claude) warn "claude — missing (override via CLAUDE_CLI / PLANNER_CLI / CODER_CLI; doctor's stub smoke uses --dry-run so does not need it)" ;;
      codex)  warn "codex — missing (Codex host defaults cannot run; dry-run remains available)" ;;
    esac
  fi
done

echo
echo "3. Plugin layout"
for rel in bin/spec-trio.sh bin/spec-coverage.sh bin/spec-trio-doctor.sh \
           lib/common.sh lib/manifest.sh lib/plugin-deps.sh lib/registry.sh lib/model-stage.sh lib/spec-helpers.sh lib/verification.sh lib/pm.md lib/pm-codex.md \
           lib/roles/planner.md lib/roles/worker.md lib/roles/reviewer.md \
           prompts/spec.md.template prompts/BACKLOG.md.template prompts/fix_plan.md.template \
           tests/smoke-pr5.sh \
           claude-skills/bootstrap/SKILL.md claude-skills/install-pm/SKILL.md \
           codex-skills/bootstrap/SKILL.md codex-skills/run/SKILL.md codex-skills/install-pm/SKILL.md \
           .claude-plugin/plugin.json .codex-plugin/plugin.json; do
  p="$PLUGIN_ROOT/$rel"
  if [ -f "$p" ]; then ok "$rel"
  else fail "$rel — missing at $p"; fi
done

echo
echo "4. Cross-plugin dependencies"
report_dep DEV_TRIO_BIN dev-trio ask-reviewer.sh "required for the reviewer stage" \
  "install dev-trio plugin: /plugin install dev-trio@pandas-studio; only --dry-run / --autoship can run without it"
REVIEWER_FOUND="$DEP_FOUND"
report_dep DEV_TRIO_BIN dev-trio ask-researcher.sh "Antigravity researcher; required for the NEED RESEARCH branches" \
  "install dev-trio plugin; or pass --no-research"
# The stub smokes below put their stubs first on PATH. An exported override
# would win over them and route a smoke to the real scripts, so drop it here.
unset DEV_TRIO_BIN DEBATE_CONDUCTOR_BIN
# `git -C <fixture>` does not override an exported GIT_DIR, so the stub smokes
# below would commit to the repository it names and set its user.email (#482).
# A copy of tests/git-isolation.sh, which an installed plugin does not have;
# tests/test_git_isolation.py keeps the two the same.
unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT \
  GIT_OBJECT_DIRECTORY GIT_DIR GIT_WORK_TREE GIT_IMPLICIT_WORK_TREE GIT_GRAFT_FILE \
  GIT_INDEX_FILE GIT_NO_REPLACE_OBJECTS GIT_REPLACE_REF_BASE GIT_PREFIX GIT_SHALLOW_FILE \
  GIT_COMMON_DIR || exit 1
# Fixture repos in the stub smokes below must not read the user's git config
# (signing, hooks, templates). Each fixture commit also passes -c overrides for
# git older than 2.32, which ignores GIT_CONFIG_GLOBAL.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1

echo
echo "5. Stub smoke (spec-trio --dry-run --max-iter 1 → 3 manifests)"
if [ "$FAILED" = "1" ]; then
  warn "skipping smoke — prior REQUIRED checks failed"
else
  TMPDIR_SMOKE=$(mktemp -d -t spec-trio-doctor-XXXXXX)
  trap 'rm -rf "$TMPDIR_SMOKE"' EXIT

  # Seed a minimal spec + single-task backlog.
  cat > "$TMPDIR_SMOKE/spec.md" <<'EOF'
# Spec — doctor smoke
## §1 Goals
Trivial smoke target — produce a §5.1 plan manifest.
## §5 Test criteria
### §5.1 doctor smoke marker
EOF
  printf -- '- [ ] (§5.1) doctor smoke task\n' > "$TMPDIR_SMOKE/BACKLOG.md"

  pushd "$TMPDIR_SMOKE" >/dev/null
  if ! git -C "$TMPDIR_SMOKE" init -q; then
    fail "fixture git init failed in $TMPDIR_SMOKE"
  elif ! git -C "$TMPDIR_SMOKE" -c user.email=d@test -c user.name=doctor \
    -c commit.gpgsign=false -c core.hooksPath=/dev/null commit --allow-empty -qm seed >/dev/null 2>&1; then
    fail "fixture seed commit failed in $TMPDIR_SMOKE"
  fi
  AGENT_TEAM="doctor-smoke" \
  SPEC_TRIO_WORKSPACE="$TMPDIR_SMOKE/.spec-trio" \
  TMUX="" \
    "$PLUGIN_ROOT/bin/spec-trio.sh" \
      --spec "$TMPDIR_SMOKE/spec.md" \
      --backlog "$TMPDIR_SMOKE/BACKLOG.md" \
      --max-iter 1 --dry-run \
      >"$TMPDIR_SMOKE/smoke.out" 2>"$TMPDIR_SMOKE/smoke.err"
  RC=$?
  popd >/dev/null

  if [ "$RC" -ne 0 ]; then
    fail "spec-trio.sh --dry-run exited rc=$RC"
    note "stderr: $(head -5 "$TMPDIR_SMOKE/smoke.err" 2>/dev/null)"
  else
    ok "spec-trio.sh --dry-run completed (rc=0)"
  fi

  LOG_DIR_SMOKE="$TMPDIR_SMOKE/.spec-trio/log/doctor-smoke"
  if [ ! -L "$LOG_DIR_SMOKE/latest-spec-trio.log" ]; then
    fail "latest-spec-trio.log symlink not created at $LOG_DIR_SMOKE"
  else
    ok "latest-spec-trio.log symlink created"
  fi

  for stage in plan code review; do
    MANIFEST=$(ls "$LOG_DIR_SMOKE"/spec-trio-*-iter-1-${stage}.manifest.json 2>/dev/null | tail -1)
    if [ -z "$MANIFEST" ]; then
      fail "no $stage manifest emitted under $LOG_DIR_SMOKE"
      continue
    fi
    if ! jq . "$MANIFEST" >/dev/null 2>&1; then
      fail "$stage manifest not well-formed JSON: $MANIFEST"
      continue
    fi
    ok "$stage manifest well-formed: $(basename "$MANIFEST")"
    VARIANT=$(jq -r '.variant' "$MANIFEST")
    if [ "$VARIANT" = "spec-$stage" ]; then
      ok "  variant=spec-$stage"
    else
      fail "  variant mismatch: expected spec-$stage, got: $VARIANT"
    fi
  done

  REVIEW_MAN=$(ls "$LOG_DIR_SMOKE"/spec-trio-*-iter-1-review.manifest.json 2>/dev/null | tail -1)
  if [ -n "$REVIEW_MAN" ]; then
    V=$(jq -r '.verdict' "$REVIEW_MAN")
    if [ "$V" = "SHIP" ]; then
      ok "dry-run review verdict=SHIP"
    else
      fail "dry-run review verdict mismatch: expected SHIP, got: $V"
    fi
  fi

  # Confirm workspace-scoped paths landed under TMPDIR_SMOKE (not the plugin root).
  case "$LOG_DIR_SMOKE" in
    "$TMPDIR_SMOKE"/*) ok "logs landed under workspace (not plugin install dir)" ;;
    *) fail "logs landed outside workspace: $LOG_DIR_SMOKE" ;;
  esac
fi

echo
echo "6. Stub-CLI smoke (spec-trio Stage 3 — verdict from reviewer .final.md)"
# Real-logic regression guard for the forward-port: the reviewer's verdict MUST
# come from ask-reviewer.sh's --output-last-message file (reviewer-<TS>.final.md), NOT
# the streamed stdout the dev-trio contract declares unreliable; and that file
# MUST land in spec-trio's durable log tree (pinned DEV_TRIO_LOG_DIR) so it
# survives worktree teardown. Stub ask-reviewer.sh emits a clean SHIP in the
# .final.md while streaming a DECOY NEEDS-FIX on stdout — only parsing the
# .final.md yields SHIP. Runs with --no-strict-scope so a stub planner
# (a plan with no <allowed-paths>) still reaches the reviewer.
if [ "$FAILED" = "1" ]; then
  warn "skipping Stage-3 smoke — prior REQUIRED checks failed"
else
  T2=$(mktemp -d)
  trap 'rm -rf "$TMPDIR_SMOKE" "$T2"' EXIT

  STUB_BIN="$T2/stubbin"
  mkdir -p "$STUB_BIN"
  # Install the shared result reader alongside the fixture dispatcher, just
  # like the dev-trio plugin layout. The model-free driver smoke above/below
  # must exercise the same receipt contract as production.
  REVIEW_RESULT_LIB="$PLUGIN_ROOT/../dev-trio/lib/review-result.sh"
  if [ ! -f "$REVIEW_RESULT_LIB" ]; then
    REVIEW_RESULT_LIB="$(dirname "${REVIEWER_FOUND:-.}")/../lib/review-result.sh"
  fi
  if [ ! -f "$REVIEW_RESULT_LIB" ]; then
    fail "dev-trio review-result.sh missing; update/install dev-trio for reviewer smoke"
    exit 1
  fi
  REVIEW_RESULT_LIB="$(cd "$(dirname "$REVIEW_RESULT_LIB")" && pwd -P)/review-result.sh"
  mkdir -p "$T2/lib"
  ln -s "$REVIEW_RESULT_LIB" "$T2/lib/review-result.sh"
  # Stub mimics the dev-trio ask-reviewer.sh output contract: authoritative review
  # in $FINAL, an unreliable/decoy transcript on stdout, the `(... rc=…)` line on
  # stderr. STUB_MODE selects the scenario. Ignores --with-spec et al.
  cat > "$STUB_BIN/ask-reviewer.sh" <<'STUB'
#!/usr/bin/env bash
set -uo pipefail
TEAM="${AGENT_TEAM:-default}"
LOG_DIR="${DEV_TRIO_LOG_DIR:-$PWD/.dev-trio/log}/$TEAM"
mkdir -p "$LOG_DIR"
TS=$(date +%Y%m%d-%H%M%S)
LOG="$LOG_DIR/reviewer-$TS.log"
FINAL="$LOG_DIR/reviewer-$TS.final.md"
ln -sfn "reviewer-$TS.log" "$LOG_DIR/latest-reviewer.log"
ln -sfn "reviewer-$TS.final.md" "$LOG_DIR/latest-reviewer.final.md"
case "${STUB_MODE:-final-ship}" in
  final-ship)
    # Authoritative final = clean SHIP in codex's native `## Verdict` form.
    # Stream = DECOY NEEDS-FIX: if spec-trio parsed the stream instead of the
    # final, the SHIP assert fails.
    printf '## Verdict\nSHIP — stub: looks good\n' > "$FINAL"
    printf '## Review\nstub stream (do not parse me)\n## Verdict\nNEEDS-FIX — decoy\n'
    ;;
  empty-placeholder)
    # No clean final; the stream carries only the role-prompt placeholder
    # (`<one of: ...>`), which the hardened parse must NOT register.
    : > "$FINAL"
    printf '## Verdict\n<one of: SHIP / NEEDS-FIX / DISCUSS / OUT-OF-SCOPE> — <reason>\n'
    ;;
esac
# shellcheck source=/dev/null
. "$(dirname "$0")/../lib/review-result.sh"
RESULT="${FINAL%.final.md}.review.json"
review_result_parse "$FINAL" 0 "${DEV_TRIO_REVIEW_PROFILE:-default}" > "$RESULT"
review_receipt_write "$DEV_TRIO_REVIEW_RECEIPT" "$RESULT" "$FINAL"
RC=$(jq -r '.exit_code' "$RESULT")
echo "(log: $LOG, final: $FINAL, result: $RESULT, rc=$RC)" >&2
exit "$RC"
STUB
  chmod +x "$STUB_BIN/ask-reviewer.sh"
  # Planner and coder must print something: a stage that exits 0 with empty
  # stdout and no tree change is a failed stage (#88), which would skip the
  # reviewer these cases exist to check. No NEED RESEARCH, no tree change.
  cat > "$STUB_BIN/stub-planner.sh" <<'STUB'
#!/usr/bin/env bash
cat <<'PLAN'
## Plan
1. stub smoke task (spec §5.1)
## Verify
- nothing to verify (stub)
PLAN
STUB
  cat > "$STUB_BIN/stub-coder.sh" <<'STUB'
#!/usr/bin/env bash
echo "coder ran (stub)"
STUB
  chmod +x "$STUB_BIN/stub-planner.sh" "$STUB_BIN/stub-coder.sh"

  # run_spec_case MODE CWD — single-iter spec-trio loop in a fresh git repo with
  # the stubs on PATH and planner/coder stubbed (no real model). --no-strict-
  # scope + --no-research isolates the Stage-3 verdict path.
  run_spec_case() {
    local mode="$1" cwd="$2"
    mkdir -p "$cwd"
    git -C "$cwd" init -q
    git -C "$cwd" config user.email doctor@example.invalid
    git -C "$cwd" config user.name doctor
    printf '# Spec\n## §1 Goals\nstub\n## §5 Test criteria\n### §5.1 marker\n' > "$cwd/spec.md"
    echo seed > "$cwd/seed.txt"
    git -C "$cwd" add -A >/dev/null 2>&1
    git -C "$cwd" -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -qm seed >/dev/null 2>&1 \
      || { fail "fixture seed commit failed in $cwd"; return 1; }
    printf -- '- [ ] (§5.1) stub smoke task\n' > "$cwd/BACKLOG.md"
    (
      cd "$cwd" && \
      AGENT_TEAM="doctor-spec" \
      SPEC_TRIO_WORKSPACE="$cwd/.spec-trio" \
      STUB_MODE="$mode" \
      PLANNER_CLI="$STUB_BIN/stub-planner.sh" CODER_CLI="$STUB_BIN/stub-coder.sh" \
      TMUX="" \
      PATH="$STUB_BIN:$PATH" \
      "$PLUGIN_ROOT/bin/spec-trio.sh" --test-cmd 'git diff --check' --spec "$cwd/spec.md" --backlog "$cwd/BACKLOG.md" \
        --max-iter 1 --no-strict-scope --no-research \
      >"$cwd/spec.out" 2>"$cwd/spec.err"
    )
  }

  review_verdict() {
    local cwd="$1" m
    m=$(ls "$cwd/.spec-trio/log/doctor-spec"/spec-trio-*-iter-1-review.manifest.json 2>/dev/null | tail -1)
    [ -n "$m" ] && jq -r '.verdict' "$m" 2>/dev/null
  }

  review_status() {
    # Echo .status of the review result the iter-1 review manifest links to.
    # A missing or rejected receipt also forces verdict=null, so Case B needs
    # this to show the empty final was actually parsed.
    local cwd="$1" m r
    m=$(ls "$cwd/.spec-trio/log/doctor-spec"/spec-trio-*-iter-1-review.manifest.json 2>/dev/null | tail -1)
    [ -n "$m" ] || return 0
    r=$(jq -r '[.inputs[] | select(.kind == "review-result") | .path][0] // empty' "$m" 2>/dev/null)
    [ -n "$r" ] && jq -r '.status' "$r" 2>/dev/null
  }

  # --- Case A: final-ship — verdict comes from .final.md, not the decoy stream.
  CASE_A="$T2/case-final-ship"
  if run_spec_case final-ship "$CASE_A"; then
    ok "spec-trio loop (final-ship) completed (rc=0)"
  else
    fail "spec-trio loop (final-ship) exited non-zero — see $CASE_A/spec.err"
    note "stderr: $(tail -3 "$CASE_A/spec.err" 2>/dev/null)"
  fi
  VA=$(review_verdict "$CASE_A")
  if [ "$VA" = "SHIP" ]; then
    ok "verdict=SHIP parsed from reviewer .final.md (decoy stdout NEEDS-FIX ignored)"
  else
    fail "expected verdict=SHIP from .final.md, got: ${VA:-<no manifest>} (regression: parsing streamed stdout?)"
  fi
  # Durability: the .final.md must land under spec-trio's pinned workspace dir
  # (CODEX_FINAL_ROOT=$LOG_DIR/codex; ask-reviewer appends /$TEAM), NOT in a stray
  # .dev-trio under the run cwd (which a worktree would tear down).
  if [ -e "$CASE_A/.spec-trio/log/doctor-spec/codex/doctor-spec/latest-reviewer.final.md" ]; then
    ok "reviewer .final.md pinned under spec-trio workspace (survives worktree teardown)"
  else
    fail "reviewer .final.md not found under spec-trio workspace — DEV_TRIO_LOG_DIR not pinned?"
  fi
  if [ -e "$CASE_A/.dev-trio" ]; then
    fail "stray .dev-trio created in run cwd — DEV_TRIO_LOG_DIR redirect leaked"
  else
    ok "no stray .dev-trio in run cwd"
  fi

  # --- Case B: empty-placeholder — the placeholder must NOT register as a verdict.
  CASE_B="$T2/case-empty-placeholder"
  run_spec_case empty-placeholder "$CASE_B" || true
  VB=$(review_verdict "$CASE_B")
  if [ "$VB" = "null" ]; then
    ok "empty final + placeholder stream → verdict=null (hardened parse rejects placeholder)"
  else
    fail "expected verdict=null for placeholder-only stream, got: ${VB:-<no manifest>}"
  fi
  SB=$(review_status "$CASE_B")
  if [ "$SB" = "parse-failed" ]; then
    ok "empty final reached the parser → review result status=parse-failed"
  else
    fail "expected review result status=parse-failed for empty final, got: ${SB:-<no review result>}"
  fi
fi

echo
echo "7. Stub-CLI smoke (spec-trio Stage 1.5 — planner-driven pre-coding research)"
# Regression guard for the planner NEED RESEARCH path: when the PLANNER emits a
# `## NEED RESEARCH` block, spec-trio must fetch research via ask-researcher.sh BEFORE
# Stage 2 and graft it into the FIRST coder prompt. Runs under --autoship (Stage
# 3 skipped → no codex stub needed) and --no-strict-scope with an empty allowlist
# so the orthogonal scope gates (exercised by tests/smoke-pr5.sh) don't interfere
# — the temp repo has no .gitignore, so the .spec-trio/ workspace churn would
# otherwise trip scope-gate-2. This section isolates the Stage 1.5 wiring.
if [ "$FAILED" = "1" ]; then
  warn "skipping Stage-1.5 smoke — prior REQUIRED checks failed"
else
  T7=$(mktemp -d)
  trap 'rm -rf "$TMPDIR_SMOKE" "$T2" "$T7"' EXIT
  S7="$T7/stubbin"
  mkdir -p "$S7"
  cat > "$S7/stub-planner.sh" <<'STUB'
#!/usr/bin/env bash
cat <<'PLAN'
## Plan
1. implement the helper in foo (spec §5.1)
## Verify
- grep helper foo.txt
## NEED RESEARCH
- What is the correct signature of the helper?
PLAN
STUB
  cat > "$S7/ask-researcher.sh" <<'STUB'
#!/usr/bin/env bash
echo "DOCTOR-RESEARCH-ANSWER: helper(x) -> y (agy stub)"
STUB
  cat > "$S7/stub-coder.sh" <<'STUB'
#!/usr/bin/env bash
# Capture the coder prompt (stdin after -p, #102) so the harness can assert the graft.
cat > "$CODER_CAPTURE"
echo "coder ran (stub)"
STUB
  chmod +x "$S7"/*.sh

  run_research_case() {
    # run_research_case CWD TEAM — single-iter --autoship spec-trio loop.
    local cwd="$1" team="$2"
    mkdir -p "$cwd"
    git -C "$cwd" init -q
    git -C "$cwd" config user.email doctor@example.invalid
    git -C "$cwd" config user.name doctor
    printf '# Spec\n## §1 Goals\nstub\n## §5 Test criteria\n### §5.1 marker\n' > "$cwd/spec.md"
    git -C "$cwd" add -A >/dev/null 2>&1
    git -C "$cwd" -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -qm seed >/dev/null 2>&1 \
      || { fail "fixture seed commit failed in $cwd"; return 1; }
    printf -- '- [ ] (§5.1) task that needs research\n' > "$cwd/BACKLOG.md"
    (
      cd "$cwd" && \
      AGENT_TEAM="$team" \
      SPEC_TRIO_WORKSPACE="$cwd/.spec-trio" \
      PLANNER_CLI="$S7/stub-planner.sh" \
      CODER_CLI="$S7/stub-coder.sh" \
      CODER_CAPTURE="$cwd/coder-prompt.txt" \
      TMUX="" \
      PATH="$S7:$PATH" \
      "$PLUGIN_ROOT/bin/spec-trio.sh" --test-cmd 'git diff --check' --spec "$cwd/spec.md" --backlog "$cwd/BACKLOG.md" \
        --max-iter 1 --autoship --no-strict-scope \
      >"$cwd/spec.out" 2>"$cwd/spec.err"
    )
  }

  # --- Case A: research succeeds → fetched pre-coding + grafted into coder prompt.
  CWD7="$T7/run"
  run_research_case "$CWD7" "doctor-research" || { fail "Stage-1.5 smoke run exited non-zero — see $CWD7/spec.err"; note "stderr: $(tail -3 "$CWD7/spec.err" 2>/dev/null)"; }
  RP7=$(ls "$CWD7/.spec-trio/log/doctor-research"/spec-trio-*-iter-1-research-plan.log 2>/dev/null | tail -1)
  if [ -n "$RP7" ] && grep -q "DOCTOR-RESEARCH-ANSWER" "$RP7"; then
    ok "planner NEED RESEARCH → Stage 1.5 fetched agy research pre-coding"
  else
    fail "Stage 1.5 did not run — no research-plan log with the agy answer (planner NEED RESEARCH ignored?)"
  fi
  if grep -q "DOCTOR-RESEARCH-ANSWER" "$CWD7/coder-prompt.txt" 2>/dev/null \
     && grep -q "<research>" "$CWD7/coder-prompt.txt" 2>/dev/null; then
    ok "pre-coding research grafted into the first coder prompt (<research> block)"
  else
    fail "research not grafted into coder prompt — Stage 1.5 → Stage 2 wiring broken"
  fi

  # --- Case B: research FAILS — must NOT inject the error output, and under
  # --autoship must NOT ship (the planner declared the task depends on it).
  cat > "$S7/ask-researcher.sh" <<'STUB'
#!/usr/bin/env bash
echo "FATAL: agy stub failure" >&2
exit 1
STUB
  chmod +x "$S7/ask-researcher.sh"
  CWD7B="$T7/run-fail"
  run_research_case "$CWD7B" "doctor-research-fail" || true
  # Grep for the error OUTPUT, not the `<research>` tag name (the coder role's
  # trust-boundary preamble mentions `<research>` literally).
  if grep -q "FATAL: agy stub failure" "$CWD7B/coder-prompt.txt" 2>/dev/null; then
    fail "failed research (error output) was injected into the coder prompt (should be suppressed)"
  else
    ok "failed research output not injected into coder prompt"
  fi
  MVB=$(ls "$CWD7B/.spec-trio/log/doctor-research-fail"/spec-trio-*-iter-1-review.manifest.json 2>/dev/null | tail -1)
  if [ -n "$MVB" ] && [ "$(jq -r '.verdict' "$MVB" 2>/dev/null)" = "NEEDS-FIX" ]; then
    ok "research-failed under --autoship → NEEDS-FIX (refused to ship research-dependent work)"
  else
    fail "research-failed under --autoship did not route to NEEDS-FIX (verdict: $([ -n "$MVB" ] && jq -r '.verdict' "$MVB" 2>/dev/null || echo '<no manifest>'))"
  fi
fi

echo
echo "8. Stub-CLI smoke (scope-gate robustness — workspace-ignore + retry re-scope)"
# Two regression guards for codex-review findings on the scope gate:
#  P2 — the spec-trio workspace ($PWD/.spec-trio) lives inside the repo; its
#       per-iter logs must NOT trip strict-scope in a repo with no .gitignore.
#  P1 — the research-retry coder (Code2) must be re-scope-checked; a retry that
#       strays outside the allowlist must short-circuit to OUT-OF-SCOPE, not get
#       a SHIP from Review2.
# Both run under default --strict-scope; the planner stub declares allowlist
# `foo.txt`. Test artifacts (out/err/counter) live OUTSIDE the repo so they
# don't themselves count as out-of-scope changes.
if [ "$FAILED" = "1" ]; then
  warn "skipping scope-gate smoke — prior REQUIRED checks failed"
else
  T8=$(mktemp -d)
  trap 'rm -rf "$TMPDIR_SMOKE" "$T2" "$T7" "$T8"' EXIT
  S8="$T8/stubbin"
  mkdir -p "$T8/lib"
  ln -s "$REVIEW_RESULT_LIB" "$T8/lib/review-result.sh"
  mkdir -p "$S8"

  cat > "$S8/stub-planner.sh" <<'STUB'
#!/usr/bin/env bash
cat <<'PLAN'
## Plan
1. touch the helper (spec §5.1)
## Files
- foo.txt — modified
<allowed-paths>
foo.txt
</allowed-paths>
## Verify
- grep x foo.txt
PLAN
STUB
  # P2 coder: only ever touches the allowed path.
  cat > "$S8/coder-inscope.sh" <<'STUB'
#!/usr/bin/env bash
echo x >> foo.txt
echo "coder (in-scope) ran"
STUB
  # P1 coder: 1st call (Stage 2) touches the allowed path; 2nd call (retry/Code2)
  # strays to a NON-allowed path. Counter lives outside the repo.
  cat > "$S8/coder-stray.sh" <<'STUB'
#!/usr/bin/env bash
n=$(cat "$COUNTER" 2>/dev/null || echo 0); n=$((n + 1)); printf '%s' "$n" > "$COUNTER"
if [ "$n" = 1 ]; then echo x >> foo.txt; else echo y >> bar.txt; fi
echo "coder (stray) ran call $n"
STUB
  # P3 coder: commits every call, so the tree is clean when the reviewer runs.
  cat > "$S8/coder-commit.sh" <<'STUB'
#!/usr/bin/env bash
echo x >> foo.txt
git add foo.txt && git -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -qm "coder change"
echo "coder (commit) ran"
STUB
  # Codex stub: final-ship (SHIP in .final.md), need-research (triggers retry),
  # or research-then-ship (first call asks for research, later calls SHIP).
  # FOCUS_CAPTURE (optional) records each call's focus (the last argv slot).
  cat > "$S8/ask-reviewer.sh" <<'STUB'
#!/usr/bin/env bash
set -uo pipefail
if [ -n "${FOCUS_CAPTURE:-}" ]; then
  printf '%s\n' "${@: -1}" >> "$FOCUS_CAPTURE"
fi
MODE="${STUB_MODE:-final-ship}"
if [ "$MODE" = research-then-ship ]; then
  if [ -e "$FOCUS_CAPTURE.asked" ]; then MODE=final-ship; else MODE=need-research; : > "$FOCUS_CAPTURE.asked"; fi
fi
TEAM="${AGENT_TEAM:-default}"
LOG_DIR="${DEV_TRIO_LOG_DIR:-$PWD/.dev-trio/log}/$TEAM"
mkdir -p "$LOG_DIR"
TS=$(date +%Y%m%d-%H%M%S)
FINAL="$LOG_DIR/reviewer-$TS.final.md"
ln -sfn "reviewer-$TS.final.md" "$LOG_DIR/latest-reviewer.final.md"
case "$MODE" in
  need-research) printf '## Verdict\nNEEDS-FIX — needs research\n## NEED RESEARCH\n- what is the helper signature?\n' > "$FINAL" ;;
  *)             printf '## Verdict\nSHIP — stub ok\n' > "$FINAL" ;;
esac
printf '## Verdict\nNEEDS-FIX — decoy stream\n'
# shellcheck source=/dev/null
. "$(dirname "$0")/../lib/review-result.sh"
RESULT="${FINAL%.final.md}.review.json"
review_result_parse "$FINAL" 0 "${DEV_TRIO_REVIEW_PROFILE:-default}" > "$RESULT"
review_receipt_write "$DEV_TRIO_REVIEW_RECEIPT" "$RESULT" "$FINAL"
RC=$(jq -r '.exit_code' "$RESULT")
echo "(final: $FINAL, result: $RESULT, rc=$RC)" >&2
exit "$RC"
STUB
  cat > "$S8/ask-researcher.sh" <<'STUB'
#!/usr/bin/env bash
echo "DOCTOR-RESEARCH-ANSWER: helper(x) -> y"
STUB
  chmod +x "$S8"/*.sh

  run_scope_case() {
    # run_scope_case CWD TEAM CODER MODE [extra spec-trio flags...]
    local cwd="$1" team="$2" coder="$3" mode="$4"; shift 4
    mkdir -p "$cwd"
    git -C "$cwd" init -q
    git -C "$cwd" config user.email doctor@example.invalid
    git -C "$cwd" config user.name doctor
    printf '# Spec\n## §1 Goals\nstub\n## §5 Test criteria\n### §5.1 marker\n' > "$cwd/spec.md"
    git -C "$cwd" add -A >/dev/null 2>&1
    git -C "$cwd" -c commit.gpgsign=false -c core.hooksPath=/dev/null commit -qm seed >/dev/null 2>&1 \
      || { fail "fixture seed commit failed in $cwd"; return 1; }
    printf -- '- [ ] (§5.1) scope task\n' > "$cwd/BACKLOG.md"
    (
      cd "$cwd" && \
      AGENT_TEAM="$team" \
      SPEC_TRIO_WORKSPACE="$cwd/.spec-trio" \
      STUB_MODE="$mode" \
      PLANNER_CLI="$S8/stub-planner.sh" \
      CODER_CLI="$coder" \
      COUNTER="$T8/counter-$team" \
      FOCUS_CAPTURE="$T8/focus-$team" \
      TMUX="" \
      PATH="$S8:$PATH" \
      "$PLUGIN_ROOT/bin/spec-trio.sh" --test-cmd 'git diff --check' --spec "$cwd/spec.md" --backlog "$cwd/BACKLOG.md" \
        --max-iter 1 "$@" \
      >"$T8/$team.out" 2>"$T8/$team.err"
    )
  }

  # --- P2: in-scope coder + ungitignored .spec-trio must NOT be OUT-OF-SCOPE ---
  CASE_P2="$T8/p2"
  # Made here, the log directory gets no .gitignore from the run, as an old one has none.
  mkdir -p "$CASE_P2/.spec-trio/log/scope-p2"
  run_scope_case "$CASE_P2" "scope-p2" "$S8/coder-inscope.sh" final-ship --no-research \
    || { fail "P2 run exited non-zero — see $T8/scope-p2.err"; note "stderr: $(tail -3 "$T8/scope-p2.err" 2>/dev/null)"; }
  RP2=$(ls "$CASE_P2/.spec-trio/log/scope-p2"/spec-trio-*-iter-1-review.manifest.json 2>/dev/null | tail -1)
  VP2=$([ -n "$RP2" ] && jq -r '.verdict' "$RP2" 2>/dev/null)
  if [ "$VP2" = "SHIP" ]; then
    ok "P2: in-scope change with ungitignored .spec-trio → SHIP (workspace logs ignored by scope gate)"
  else
    fail "P2: expected SHIP, got ${VP2:-<no manifest>} (workspace logs tripping strict-scope?)"
  fi

  # --- P1: research-retry coder strays outside allowlist → OUT-OF-SCOPE, no Review2 ---
  CASE_P1="$T8/p1"
  run_scope_case "$CASE_P1" "scope-p1" "$S8/coder-stray.sh" need-research \
    || true   # OUT-OF-SCOPE stops for human attention (rc=4)
  S2P1=$(ls "$CASE_P1/.spec-trio/log/scope-p1"/spec-trio-*-iter-1-scope2.manifest.json 2>/dev/null | tail -1)
  R2P1=$(ls "$CASE_P1/.spec-trio/log/scope-p1"/spec-trio-*-iter-1-review2.manifest.json 2>/dev/null | tail -1)
  VS2=$([ -n "$S2P1" ] && jq -r '.verdict' "$S2P1" 2>/dev/null)
  if [ "$VS2" = "OUT-OF-SCOPE" ]; then
    ok "P1: straying retry coder caught by re-scope → OUT-OF-SCOPE (scope2 manifest)"
  else
    fail "P1: retry scope gate did not fire — scope2 verdict=${VS2:-<no manifest>} (retry coder bypassed the gate?)"
  fi
  if [ -z "$R2P1" ]; then
    ok "P1: Review2 skipped after retry scope violation (no review2 manifest)"
  else
    fail "P1: Review2 ran despite retry scope violation (review2 manifest present) — gate did not short-circuit"
  fi

  # --- P3: a committing coder leaves a clean tree; both reviews must still be
  # pointed at the iteration's commit range, anchored at the iter-base commit ---
  CASE_P3="$T8/p3"
  run_scope_case "$CASE_P3" "scope-p3" "$S8/coder-commit.sh" research-then-ship || true
  P3_BASE=$(git -C "$CASE_P3" rev-list --max-parents=0 HEAD 2>/dev/null)
  P3_HINTS=$(grep -c "range \`$P3_BASE\.\." "$T8/focus-scope-p3" 2>/dev/null)
  if [ "${P3_HINTS:-0}" = "2" ]; then
    ok "P3: Review and Review2 both got the commit range from the iter base"
  else
    fail "P3: expected 2 reviewer focuses with range \`$P3_BASE..\`, got ${P3_HINTS:-0} (see $T8/focus-scope-p3)"
  fi
fi

echo
if [ "$FAILED" = "1" ]; then
  printf '%sspec-trio doctor: FAILED%s — see above\n' "$RED" "$RESET"
  exit 1
else
  printf '%sspec-trio doctor: OK%s\n' "$GREEN" "$RESET"
  printf '%s(stub smoke is necessary but not sufficient — verdict / scope-gate changes still need real-CLI dry-run + tests/smoke-pr5.sh)%s\n' "$DIM" "$RESET"
fi
