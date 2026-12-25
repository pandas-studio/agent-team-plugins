#!/usr/bin/env bash
# ask-reviewer.sh --no-memories and the models that shadow built-ins.
set -euo pipefail
# shellcheck source=tests/smoke-hardening/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

init_fixture_repo

# ask-reviewer.sh --no-memories must reach codex as a config override, and must be
# refused for a model that has no equivalent switch (before anything is spawned).
STUB_CLI="$TMP/stub-cli"
cat > "$STUB_CLI" <<'STUB'
#!/usr/bin/env bash
# Record every argv slot, one per line, and stdin, which carries the prompt
# for the built-in codex models (#102).
printf '%s\n' "$@" > "$STUB_ARGV"
cat > "$STUB_ARGV.stdin"
# Honour native final capture rather than relying on the old log fallback.
while [ $# -gt 0 ]; do
  if [ "$1" = --output-last-message ]; then
    printf '## Verdict\nSHIP — argv fixture\n' > "$2"
    break
  fi
  shift
done
printf '## Verdict\nSHIP — argv fixture\n'
STUB
chmod +x "$STUB_CLI"
ASK_ERR=""  # where a run's stderr goes; empty: discarded
run_ask_codex() {
  # Clear the previous run's artifacts so a run that spawns nothing cannot pass
  # on them (several cases expect the same argv).
  rm -f "$TMP/argv" "$TMP/argv.stdin" "$TMP/log/smoke/latest-reviewer.final.md"
  (cd "$TMP/repo" && env -u REVIEWER_CLI -u DEV_TRIO_REVIEWER_MODEL \
    -u DEV_TRIO_PM_HOST \
    -u MANIFEST_PARENT_TMP -u REVIEWER_ROLE_FILE -u DEV_TRIO_REVIEW_PROFILE \
    CODEX_CLI="$STUB_CLI" CLAUDE_CLI="$STUB_CLI" STUB_ARGV="$TMP/argv" \
    AGENT_TEAM=smoke TMUX="" DEV_TRIO_LOG_DIR="$TMP/log" \
    AGENT_TEAM_MODELS_CONFIG="$TMP/no-models.json" \
    "$@" "$ROOT/dev-trio/bin/ask-reviewer.sh" "${ASK_ARGS[@]}" >/dev/null 2>"${ASK_ERR:-/dev/null}")
}
final_path() { printf '%s/log/smoke/%s' "$TMP" "$(readlink "$TMP/log/smoke/latest-reviewer.final.md")"; }
# Compare argv slot by slot (one per line) so a merged "-c features.memories=false"
# slot cannot pass for the two slots codex needs. The prompt is not in argv:
# codex gets "-" last and the review prompt, focus included, on stdin.
assert_argv() {
  assert_eq "$(cat "$TMP/argv")" "$(printf '%s\n' "$@" "$(final_path)" -)"
  assert_ok grep -q '^focus$' "$TMP/argv.stdin"
}
# Refusal is rc=2 and must happen before any CLI is spawned.
assert_refused() {
  local rc=0
  run_ask_codex "$@" || rc=$?
  assert_eq "$rc" 2
  assert_fail test -e "$TMP/argv"
}

ASK_ARGS=("focus")
assert_ok run_ask_codex
assert_argv exec --skip-git-repo-check --output-last-message

ASK_ARGS=("focus" --no-memories)
assert_ok run_ask_codex
assert_argv exec --skip-git-repo-check -c features.memories=false --output-last-message

# The env var alone selects the model, without the flag.
ASK_ARGS=("focus")
assert_ok run_ask_codex DEV_TRIO_REVIEWER_MODEL=codex-no-memories
assert_argv exec --skip-git-repo-check -c features.memories=false --output-last-message

ASK_ARGS=(--no-memories "focus")
assert_ok run_ask_codex DEV_TRIO_REVIEWER_MODEL=codex-no-memories
assert_argv exec --skip-git-repo-check -c features.memories=false --output-last-message

assert_refused DEV_TRIO_REVIEWER_MODEL=claude

# Config models shadow built-ins: a hand-edited codex-no-memories (here one that
# dropped the override) must not run under a flag that promises the built-in.
printf '%s\n' '{"models":{"codex-no-memories":{"command":"codex","env_command":"CODEX_CLI",
  "args":["exec","{prompt}"],"final_args":["exec","--output-last-message","{final}","{prompt}"]}}}' \
  > "$TMP/shadow-models.json"
assert_refused AGENT_TEAM_MODELS_CONFIG="$TMP/shadow-models.json"

# --- #402: the role logs record the focus, the query and the stdin context as
# written, not as echo prints them. Recorded first, compared after, as for #371.
# The researcher runs the built-in codex model on the same stub: its default,
# agy, would add an AGY LOG header under this fixture's agy home. RESEARCHER_CLI
# outranks --model (it is the registry override), so it is cleared as
# run_ask_codex clears REVIEWER_CLI.
run_ask_researcher() { # <stdin context> [VAR=value]...; ASK_ARGS as for run_ask_codex
  local ctx="$1"
  shift
  (cd "$TMP/repo" && printf '%s\n' "$ctx" | env -u RESEARCHER_CLI -u DEV_TRIO_RESEARCHER_MODEL \
    -u DEV_TRIO_PM_HOST -u MANIFEST_PARENT_TMP CODEX_CLI="$STUB_CLI" STUB_ARGV="$TMP/argv" \
    AGENT_TEAM=smoke TMUX="" DEV_TRIO_LOG_DIR="$TMP/log" \
    AGENT_TEAM_MODELS_CONFIG="$TMP/no-models.json" \
    "$@" "$ROOT/dev-trio/bin/ask-researcher.sh" --model codex "${ASK_ARGS[@]}" >/dev/null 2>"${ASK_ERR:-/dev/null}")
}
# p402_block <first line> <end> <file>: the lines after the first line equal to
# <first line>, up to the next line that is <end> (or, for an <end> ending in a
# space, starts with it), then `<end>` — only when that line was found, so a
# block cut short does not compare equal. A missing file is recorded as awk's
# message (`|| :`: a failing capture must not exit before the comparison).
P402_END='
<end>'
p402_block() {
  awk -v a="$1" -v b="$2" '
    on && ($0 == b || (b ~ / $/ && index($0, b) == 1)) { print "<end>"; exit }
    on { print }
    $0 == a { on = 1 }' "$3" 2>&1 || :
}
P402_LABEL=()
P402_GOT=()
P402_WANT=()
p402_record() { # <label> <want> <got>
  P402_LABEL+=("$1")
  P402_WANT+=("$2")
  P402_GOT+=("$3")
}
p402_case() { # <label> <focus/query> <stdin context> [VAR=value]...
  local label="$1" text="$2" ctx="$3" rc
  shift 3
  # An empty BASH_ENV: a caller's startup file could turn xpg_echo back off.
  set -- BASH_ENV= "$@"
  ASK_ARGS=(-- "$text")
  rc=0
  run_ask_codex "$@" || rc=$?
  p402_record "$label: reviewer rc" 0 "$rc"
  p402_record "$label: reviewer focus" "$text$P402_END" \
    "$(p402_block '=== FOCUS ===' '=== PM HOST: ' "$TMP/log/smoke/latest-reviewer.log")"
  rc=0
  run_ask_researcher "$ctx" "$@" || rc=$?
  p402_record "$label: researcher rc" 0 "$rc"
  p402_record "$label: researcher query" "$text$P402_END" \
    "$(p402_block '=== QUERY ===' '=== STDIN CONTEXT ===' "$TMP/log/smoke/latest-researcher.log")"
  p402_record "$label: researcher context" "$ctx$P402_END" \
    "$(p402_block '=== STDIN CONTEXT ===' '=== PM HOST: ' "$TMP/log/smoke/latest-researcher.log")"
}
# P: values that are only option letters, which echo prints as nothing in every bash.
p402_case P -n -e
# X: xpg_echo, which a caller's exported BASHOPTS turns on in bash 4.1 and later
# (3.2 has no BASHOPTS, so there this case passes without the fix too). Under it
# echo rewrites \n and \t and stops at \c. Both wrappers also turn xpg_echo off
# (#498), so this case checks the result of the two together: it no longer fails
# when only one of those printf calls becomes echo again.
p402_case X 'see a\tb C:\new\c tail' 'ctx a\tb C:\new\c tail
next\tline' BASHOPTS=xpg_echo
i=0
FAILED=0
while [ "$i" -lt "${#P402_LABEL[@]}" ]; do
  if [ "${P402_GOT[i]}" = "${P402_WANT[i]}" ]; then
    PASS=$((PASS + 1))
  else
    printf 'FAIL: %s:\n--- expected\n%s\n--- got\n%s\n' "${P402_LABEL[i]}" "${P402_WANT[i]}" "${P402_GOT[i]}" >&2
    FAILED=$((FAILED + 1))
  fi
  i=$((i + 1))
done
assert_eq "$FAILED" 0

# --- #498: a caller reads a run's paths from the closing `(log: …)` line, so it
# must be whole, and start a line, when the log directory's name holds an escape
# that echo acts on under xpg_echo. A BASH_ENV file turns xpg_echo on in every
# bash; bash 3.2 has no BASHOPTS.
printf 'shopt -s xpg_echo\n' > "$TMP/xpg-on.sh"
assert_eq "$(BASH_ENV="$TMP/xpg-on.sh" bash -c 'echo "a\cb"')" a
DIR498="$TMP"'/log498 a\tb\cd'
p498_lines() { # <role> <xpg_echo file or empty>: the run's two path lines on stderr
  local role="$1" rc=0 stem want ASK_ERR="$TMP/err498"
  ASK_ARGS=(-- focus)
  set -- "$2"
  if [ "$role" = reviewer ]; then
    run_ask_codex DEV_TRIO_LOG_DIR="$DIR498" BASH_ENV="$1" || rc=$?
  else
    run_ask_researcher ctx DEV_TRIO_LOG_DIR="$DIR498" BASH_ENV="$1" || rc=$?
  fi
  assert_eq "$rc" 0
  stem="$(readlink "$DIR498/smoke/latest-$role.log")"
  stem="$DIR498/smoke/${stem%.log}"
  want="(log: $stem.log, final: $stem.final.md, rc=0)"
  [ "$role" = researcher ] || want="(log: $stem.log, final: $stem.final.md, result: $stem.review.json, rc=0)"
  assert_eq "$(grep '^(log: ' "$TMP/err498" || :)" "$want"
  assert_eq "$(grep -cF "(raw: tail -F $DIR498/smoke/latest-$role.log)" "$TMP/err498" || :)" 1
}
for role in reviewer researcher; do
  p498_lines "$role" ""
  p498_lines "$role" "$TMP/xpg-on.sh"
done

smoke_done 20-dev-reviewer
