#!/usr/bin/env bash
# debate-conductor-doctor.sh — environment probe + stub-CLI convergence smoke.
#
# Usage: debate-conductor-doctor.sh
#
# Checks:
#   1. Required tools on PATH: jq (a hard dependency through lib/registry.sh),
#      tmux, and agy, codex, claude (agent CLIs warn-only — the smoke injects
#      stub CLIs via *_CLI env vars and does not need them).
#   2. Plugin layout intact (debate.sh / tail-role.sh / team-3pane.sh /
#      lib/ask-{generator,critic}.sh / lib/index.sh / lib/roles/*.md / lib/pm.md).
#   3. Convergence stub smoke for `debate.sh --until-converged` (RFC: Phase 1):
#      a. STRENGTHEN  → breaks at first Critic round (round 2), cleans up the
#         pre-touched round files past the convergence point.
#      b. RECONSIDER  → never converges, runs to the round cap.
#      c. placeholder → an errored Critic round that only echoes the role-prompt
#         placeholders (`Verdict: <STRENGTHEN | ...>`) must NOT be read as a
#         STRENGTHEN — guards the canonical-tail anchor against false positives.
#      Completion is read from the attempt ledger, the sole completion record.
#      These fresh debates must record every successful round.
#
# Stub smokes are *necessary but not sufficient* — anything touching the live
# panes (tail-role.sh) or real verdict text needs a real-CLI dry-run on top.
set -uo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "debate-conductor-doctor: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# The completion reader the smoke below asserts with; also the file the layout
# check verifies is present.
# shellcheck source=../lib/index.sh
[ -f "$PLUGIN_ROOT/lib/index.sh" ] && . "$PLUGIN_ROOT/lib/index.sh"

GREEN=$'\033[1;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[1;31m'
DIM=$'\033[2m'
RESET=$'\033[0m'

ok()    { printf '  %s✓%s %s\n'  "$GREEN"  "$RESET" "$1"; }
warn()  { printf '  %s!%s %s\n'  "$YELLOW" "$RESET" "$1"; }
fail()  { printf '  %s✗%s %s\n'  "$RED"    "$RESET" "$1"; FAILED=1; }
note()  { printf '    %s%s%s\n'  "$DIM"    "$1"     "$RESET"; }

FAILED=0

echo "debate-conductor doctor — plugin root: $PLUGIN_ROOT"
echo

echo "1. Required tools"
if command -v jq >/dev/null 2>&1; then ok "jq — $(command -v jq)"
else fail "jq — missing (REQUIRED: the model registry and the attempt ledger need it)"; fi
if command -v tmux >/dev/null 2>&1; then ok "tmux — $(command -v tmux)"
else fail "tmux — missing (REQUIRED for the live panes)"; fi
for t in agy codex claude; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t — $(command -v "$t")"
  else
    case "$t" in
      agy)   env_hint="GENERATOR_CLI or AGY_CLI" ;;
      codex) env_hint="CRITIC_CLI or CODEX_CLI" ;;
      claude) env_hint="GENERATOR_CLI, CRITIC_CLI or CLAUDE_CLI (Codex/agy PM)" ;;
      *)     env_hint="(no documented override)" ;;
    esac
    warn "$t — missing (override via $env_hint; convergence smoke below does not need it)"
  fi
done

echo
echo "2. Plugin layout"
CODEX_AGENT_METADATA="
codex-skills/bootstrap/agents/openai.yaml
codex-skills/run/agents/openai.yaml
codex-skills/continue/agents/openai.yaml
codex-skills/install-pm/agents/openai.yaml
"
for rel in .claude-plugin/plugin.json .codex-plugin/plugin.json .antigravity-plugin/plugin.json \
           bin/debate.sh bin/tail-role.sh bin/team-3pane.sh \
           bin/install-pm.py \
           lib/ask-generator.sh lib/ask-critic.sh lib/pm.md \
           lib/host.sh lib/namespace.sh lib/answer.sh lib/index.sh lib/debate-result.sh lib/selection.sh lib/pm-codex.md lib/pm-agy.md \
           lib/roles/generator.md lib/roles/critic.md \
           claude-skills/bootstrap/SKILL.md claude-skills/run/SKILL.md \
           claude-skills/continue/SKILL.md claude-skills/install-pm/SKILL.md \
           codex-skills/bootstrap/SKILL.md codex-skills/run/SKILL.md \
           codex-skills/continue/SKILL.md codex-skills/install-pm/SKILL.md \
           agy-skills/bootstrap/SKILL.md agy-skills/run/SKILL.md \
           agy-skills/continue/SKILL.md agy-skills/install-pm/SKILL.md \
           $CODEX_AGENT_METADATA; do
  p="$PLUGIN_ROOT/$rel"
  if [ -f "$p" ]; then ok "$rel"
  else fail "$rel — missing at $p"; fi
done
for rel in $CODEX_AGENT_METADATA; do
  p="$PLUGIN_ROOT/$rel"
  if grep -q '^interface:$' "$p" 2>/dev/null \
     && grep -q '^policy:$' "$p" 2>/dev/null \
     && grep -q '^  allow_implicit_invocation: false$' "$p" 2>/dev/null; then
    ok "$rel — Codex metadata policy"
  else
    fail "$rel — expected interface plus policy.allow_implicit_invocation=false"
  fi
done

echo
echo "3. Convergence stub smoke (debate.sh --until-converged)"
if [ "$FAILED" = "1" ]; then
  warn "skipping smoke — prior checks failed"
else
  TMPDIR_SMOKE=$(mktemp -d)
  trap 'rm -rf "$TMPDIR_SMOKE"' EXIT

  # Generator stub: agy receives its prompt on stdin (#147). Emits a short
  # draft for every generation round.
  STUB_GEN="$TMPDIR_SMOKE/stub-gen.sh"
  cat > "$STUB_GEN" <<'STUB'
#!/usr/bin/env bash
if [ "${1:-}" = "auth" ] && [ "${2:-}" = "status" ] && [ "${3:-}" = "--json" ]; then
  echo '{"loggedIn": true, "authMethod": "fixture"}'
  exit 0
fi
if ! { [ "$#" -eq 1 ] && [ "${1:-}" = "-p" ]; } && { [ "$#" -lt 4 ] ||
   [ "${@: -4:1}" != "--input-format" ] || [ "${@: -3:1}" != "text" ] ||
   [ "${@: -2:1}" != "--output-format" ] || [ "${@: -1:1}" != "text" ]; }; then
  echo "stub-gen: expected stdin text flags, got: $*" >&2; exit 2
fi
prompt="$(cat)"
[ -n "$prompt" ] || { echo "stub-gen: empty stdin prompt" >&2; exit 2; }
echo "## Position"
echo "Stub generator draft for the convergence smoke."
STUB
  chmod +x "$STUB_GEN"

  # Critic stub: honor native final capture when requested. The verdict is
  # driven by $STUB_VERDICT so one stub drives all three smoke cases.
  STUB_CRIT="$TMPDIR_SMOKE/stub-crit.sh"
  cat > "$STUB_CRIT" <<'STUB'
#!/usr/bin/env bash
if [ "${1:-}" = "auth" ] && [ "${2:-}" = "status" ] && [ "${3:-}" = "--json" ]; then
  echo '{"loggedIn": true, "authMethod": "fixture"}'
  exit 0
fi
while [ "$#" -gt 0 ]; do
  if [ "$1" = --output-last-message ]; then
    exec > "$2"
    break
  fi
  shift
done
echo "## Verdict"
case "${STUB_VERDICT:-STRENGTHEN}" in
  STRENGTHEN)
    echo "STRENGTHEN — position is sound."
    echo
    echo "Verdict: STRENGTHEN"
    ;;
  RECONSIDER)
    echo "RECONSIDER — a key claim is flawed."
    echo
    echo "Verdict: RECONSIDER"
    ;;
  PLACEHOLDER)
    # Mimics an errored Critic round that only echoes the role prompt: the
    # placeholder forms must NOT be parsed as a real STRENGTHEN verdict.
    echo "<one of: STRENGTHEN / RECONSIDER / OVERTURN> — <one-line reason>"
    echo "Verdict: <STRENGTHEN | RECONSIDER | OVERTURN>"
    ;;
esac
STUB
  chmod +x "$STUB_CRIT"
  SMOKE_MODELS_CONFIG="$TMPDIR_SMOKE/models.json"
  printf '{}\n' > "$SMOKE_MODELS_CONFIG"

  # Run a converge-mode debate with stubbed CLIs in an isolated log dir/team.
  # Echoes the resolved debate dir on the last stdout line for the caller.
  run_smoke() {
    verdict="$1"; cap="$2"; team="$3"
    out="$TMPDIR_SMOKE/$team.out"
    env -u DEBATE_GENERATOR_MODEL -u DEBATE_CRITIC_MODEL \
      -u DEBATE_PRIMARY_GEN -u DEBATE_CONDUCTOR_PM_HOST \
      AGENT_TEAM="$team" \
      AGENT_TEAM_MODELS_CONFIG="$SMOKE_MODELS_CONFIG" \
      DEBATE_LOG_DIR="$TMPDIR_SMOKE/.debate-conductor/log" \
      GENERATOR_CLI="$STUB_GEN" \
      CRITIC_CLI="$STUB_CRIT" \
      STUB_VERDICT="$verdict" \
      TMUX="" \
      "$PLUGIN_ROOT/bin/debate.sh" --until-converged -n "$cap" "smoke: $team" \
      >"$out" 2>"$TMPDIR_SMOKE/$team.err" </dev/null
    rc=$?
    echo "rc=$rc"
    [ "$rc" -eq 0 ] || note "stderr: $(head -3 "$TMPDIR_SMOKE/$team.err" 2>/dev/null)"
  }

  run_external_host_smoke() {
    local host="$1"
    out="$TMPDIR_SMOKE/$host-host.out"
    env -u DEBATE_GENERATOR_MODEL -u DEBATE_CRITIC_MODEL \
      -u DEBATE_PRIMARY_GEN \
      AGENT_TEAM="$host-host" \
      AGENT_TEAM_MODELS_CONFIG="$SMOKE_MODELS_CONFIG" \
      DEBATE_LOG_DIR="$TMPDIR_SMOKE/.debate-conductor/log" \
      DEBATE_CONDUCTOR_PM_HOST="$host" \
      GENERATOR_CLI="$STUB_GEN" \
      CRITIC_CLI="$STUB_CRIT" \
      STUB_VERDICT=STRENGTHEN \
      TMUX="" \
      "$PLUGIN_ROOT/bin/debate.sh" -n 2 "smoke: $host host defaults" \
      >"$out" 2>"$TMPDIR_SMOKE/$host-host.err" </dev/null
    rc=$?
    echo "rc=$rc"
    [ "$rc" -eq 0 ] || note "stderr: $(head -3 "$TMPDIR_SMOKE/$host-host.err" 2>/dev/null)"
  }

  # Highest completed round, from the same ledger the driver uses. A read that
  # fails is a failed check, whatever it printed: it is never compared as a round.
  last_done_round() {
    last_completed_round "$1"
  }

  # --- 3a. STRENGTHEN converges at the first Critic round (round 2) ---
  run_smoke STRENGTHEN 6 conv-strengthen >/dev/null
  DIR_A="$TMPDIR_SMOKE/.debate-conductor/log/conv-strengthen/latest-debate"
  LAST_A=$(last_done_round "$DIR_A") || LAST_A="(ledger read failed)"
  if [ "$LAST_A" = "2" ]; then ok "STRENGTHEN → stops at round 2 (cap was 6)"
  else fail "STRENGTHEN → expected to stop at round 2, last completed round = '${LAST_A:-none}'"; fi
  if grep -q "Converged at round 2" "$TMPDIR_SMOKE/conv-strengthen.out"; then
    ok "convergence notice printed"
  else fail "missing 'Converged at round 2' notice"; fi
  if [ -e "$DIR_A/round-3-gen.md" ]; then
    fail "leftover pre-touched round-3-gen.md not cleaned up"
  else ok "post-convergence empty round files cleaned up"; fi

  # --- 3b. RECONSIDER never converges → runs to the cap ---
  run_smoke RECONSIDER 4 conv-reconsider >/dev/null
  DIR_B="$TMPDIR_SMOKE/.debate-conductor/log/conv-reconsider/latest-debate"
  LAST_B=$(last_done_round "$DIR_B") || LAST_B="(ledger read failed)"
  if [ "$LAST_B" = "4" ]; then ok "RECONSIDER → runs all 4 rounds (no early stop)"
  else fail "RECONSIDER → expected 4 completed rounds, got '${LAST_B:-none}'"; fi
  if grep -q "without a STRENGTHEN verdict" "$TMPDIR_SMOKE/conv-reconsider.out"; then
    ok "non-convergence alert printed"
  else fail "missing non-convergence alert"; fi

  # --- 3c. Placeholder-only Critic must NOT be read as STRENGTHEN ---
  run_smoke PLACEHOLDER 4 conv-placeholder >/dev/null
  DIR_C="$TMPDIR_SMOKE/.debate-conductor/log/conv-placeholder/latest-debate"
  LAST_C=$(last_done_round "$DIR_C") || LAST_C="(ledger read failed)"
  if [ "$LAST_C" = "4" ]; then ok "placeholder verdict → not a false convergence (ran to cap)"
  else fail "placeholder leaked as convergence: stopped at round '${LAST_C:-none}' (expected 4)"; fi

  # --- 3d. Codex PM host defaults Critic to Claude, not Codex itself ---
  run_external_host_smoke codex >/dev/null
  DIR_D="$TMPDIR_SMOKE/.debate-conductor/log/codex-host/latest-debate"
  if grep -q '<!-- debate-round: 2 crit claude -->' "$DIR_D/round-2-crit.md" 2>/dev/null; then
    ok "Codex PM host → default critic model is claude"
  else
    fail "Codex PM host → expected round-2 critic marker to resolve model=claude"
  fi
  run_external_host_smoke agy >/dev/null
  DIR_E="$TMPDIR_SMOKE/.debate-conductor/log/agy-host/latest-debate"
  if grep -q '<!-- debate-round: 1 gen claude -->' "$DIR_E/round-1-gen.md" 2>/dev/null \
      && grep -q '<!-- debate-round: 2 crit codex -->' "$DIR_E/round-2-crit.md" 2>/dev/null; then
    ok "Antigravity PM host → default generator claude, critic codex"
  else
    fail "Antigravity PM host → expected claude generator and codex critic"
  fi
fi

echo
if [ "$FAILED" = "1" ]; then
  printf '%sdebate-conductor doctor: FAILED%s — see above\n' "$RED" "$RESET"
  exit 1
else
  printf '%sdebate-conductor doctor: OK%s\n' "$GREEN" "$RESET"
  printf '%s(stub smoke is necessary but not sufficient — live-pane / real-verdict changes still need a real-CLI dry-run)%s\n' "$DIM" "$RESET"
fi
