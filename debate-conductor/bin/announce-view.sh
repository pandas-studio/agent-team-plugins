#!/usr/bin/env bash
# Claude host-visible viewing notice, not a permission or security boundary.
# Skill hooks persist for the session; ignore everything except debate dispatch.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
# Silent exit 0: this PreToolUse hook must never block the tool call.
( IFS=x ) 2>/dev/null || {
  [ -t 0 ] || command -p cat >/dev/null 2>&1 || :  # never leave the host a closed pipe
  exit 0
}
IFS=$' \t\n'
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
input=$(cat) || exit 0
# Every jq read below is a checked assignment with jq's stderr suppressed: this
# notice is redundant, so a read that fails ends the hook with rc 0 and no output.
command=$(jq -r '.tool_input.command // ""' <<<"$input" 2>/dev/null) || exit 0
tool_name=$(jq -r '.tool_name // ""' <<<"$input" 2>/dev/null) || exit 0
[[ $tool_name == Bash ]] || exit 0
. "$ROOT/lib/view.sh"
# Match an actual runner first token, not grep/cat/echo mentioning the runner.
command="${command#"${command%%[![:space:]]*}"}"
case "$command" in
  run-debate.sh\ *|"$ROOT/bin/run-debate.sh"\ *|"$(view_quote "$ROOT/bin/run-debate.sh")"\ *|\""$ROOT/bin/run-debate.sh"\"\ *) ;;
  *) exit 0 ;;
esac
[[ $command == *--host=* ]] || exit 0
context_ids=$(jq -cn --arg command "$command" \
  '[$command | scan("debate-view-context\\.[A-Za-z0-9]+")] | unique' 2>/dev/null) || exit 0
transcript=$(jq -r '.transcript_path // ""' <<<"$input" 2>/dev/null) || exit 0
if [[ -f $transcript && ! -L $transcript && -r $transcript ]]; then
  if result=$(jq -ncR --argjson ids "$context_ids" -f "$ROOT/lib/view-message.jq" "$transcript" 2>/dev/null) &&
      result_type=$(jq -r 'type' <<<"$result" 2>/dev/null) && [[ $result_type == object ]]; then
    # No permissionDecision: the normal host permission checks still apply.
    # A failed read is no notice: print nothing rather than an empty one, and
    # exit 0 rather than letting errexit fail the hook.
    message=$(jq -r '.user_message' <<<"$result" 2>/dev/null) || exit 0
    [[ -n $message ]] || exit 0
    notice=$(jq -n --arg message "$message" '{systemMessage:$message}' 2>/dev/null) || exit 0
    printf '%s\n' "$notice"
    exit 0
  fi
fi
# This is only a redundant host notice. Missing/unreadable/compacted transcript
# must never block inference; the skill still sends its ordinary chat message.
exit 0
