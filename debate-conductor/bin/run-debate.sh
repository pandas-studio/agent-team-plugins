#!/usr/bin/env bash
# Skill dispatch boundary: no environment assignments in the host Bash rule.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "run-debate: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/../lib/view.sh"
. "$SCRIPT_DIR/../lib/debate-result.sh"
. "$SCRIPT_DIR/../lib/host.sh"

usage() {
  echo 'Usage: run-debate.sh --host=claude|codex|agy --context FILE [--continue-from ABS] -- ENGINE_ARGS...'
  echo '       run-debate.sh --read-receipt --context FILE'
}
HOST="" CONTEXT="" CONTINUE="" READ=0
seen=" "
while [ "$#" -gt 0 ]; do
  key=${1%%=*}
  case "$key" in
    --context|--host|--continue-from|--read-receipt)
      case "$seen" in *" $key "*) view_error "duplicate $key"; exit 2 ;; esac
      seen="$seen$key " ;;
  esac
  case "$1" in
    --context) CONTEXT="${2:?--context needs a file}"; shift 2 ;;
    --host=*) HOST=${1#*=}; shift ;;
    --continue-from) CONTINUE="${2:?--continue-from needs a directory}"; shift 2 ;;
    --read-receipt) READ=1; shift ;;
    --) shift; break ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
if [ "$READ" = 0 ]; then
  case "$HOST" in claude|codex|agy) ;; *) view_error 'dispatch requires --host=claude, --host=codex or --host=agy'; exit 2 ;; esac
fi
DATA=$(view_context_read "$CONTEXT") || exit 2
DIR=${CONTEXT%/*}
RECEIPT="$DIR/receipt.json"
if [ "$READ" = 1 ]; then
  [ "$#" = 0 ] && [ -z "$CONTINUE" ] || { usage >&2; exit 2; }
  [ ! -L "$DIR/dispatch.started" ] && [ -d "$DIR/dispatch.started" ] &&
    view_private_file "$DIR/dispatch-status.json" &&
    jq -e '.exit_code == 0' "$DIR/dispatch-status.json" >/dev/null &&
    view_private_file "$RECEIPT" || { view_error 'incomplete dispatch or missing receipt'; exit 2; }
  RESULT=$(debate_receipt_read "$RECEIPT") || { view_error 'invalid receipt'; exit 2; }
  result_parent=$(printf '%s' "$RESULT" | jq -r '.debate_dir | split("/") | .[:-1] | join("/")') ||
    { view_error 'invalid receipt'; exit 2; }
  context_log_dir=$(printf '%s' "$DATA" | jq -r .log_dir) || { view_error 'invalid context'; exit 2; }
  [ "$result_parent" = "$context_log_dir" ] || {
    view_error 'receipt does not belong to the prepared log directory'; exit 2; }
  printf '%s\n' "$RESULT"
  exit 0
fi
[ "$#" -gt 0 ] || { usage >&2; exit 2; }
# Intentionally reject reserved tokens even in a value position. Do not turn
# this into position-aware parsing: debate.sh accepts flags at any position. Do
# not stop at the engine's own `--` either: in `--context -- --continue-from=X`
# it is the value of --context, and what follows is still an option (#307).
for arg in "$@"; do
  case "$arg" in --continue-from|--continue-from=*) view_error 'use the runner continuation option, never a forwarded --continue-from'; exit 2 ;; esac
done
KIND=$(printf '%s' "$DATA" | jq -r .kind) &&
  LOG_DIR=$(printf '%s' "$DATA" | jq -r .log_dir) || { view_error 'invalid context'; exit 2; }
ARGS=("$@")
if [ -n "$CONTINUE" ]; then
  case "$CONTINUE" in /*) ;; *) view_error 'continuation must be absolute'; exit 2 ;; esac
  # Checked as given, as debate.sh checks it (#373), before it is resolved:
  # `cd && pwd -P` would drop a trailing newline from the name and hide a link
  # through a directory others may write. The physical path it prints is what
  # is compared and forwarded.
  # The check creates a missing directory; a missing debate is an error.
  [ -d "$CONTINUE" ] || { view_error 'continuation directory not found'; exit 2; }
  _continue_rc=0
  CONTINUE=$(debate_conductor_prepare_log_dir "$CONTINUE") || _continue_rc=$?
  case "$_continue_rc" in 0) ;; 3) exit 1 ;; *) exit 2 ;; esac
  [ "${CONTINUE%/*}" = "$LOG_DIR" ] || { view_error 'continuation is outside the prepared log directory'; exit 2; }
  ARGS=(--continue-from "$CONTINUE" "$@")
elif [ "$KIND" = log-dir ]; then
  view_error 'raw log-directory contexts are continuation-only'; exit 2
elif [ -L "$LOG_DIR" ]; then
  # Prepared before the link was made, or by a version that accepted one: the
  # receipt would name the directory it leads to and be refused after the debate.
  view_error 'the team log directory is a link; make it a real directory and prepare a fresh context'; exit 2
fi
if [ "$KIND" = team ]; then
  AGENT_TEAM=$(printf '%s' "$DATA" | jq -r .team) &&
    DEBATE_LOG_DIR=$(printf '%s' "$DATA" | jq -r .log_base) || { view_error 'invalid context'; exit 2; }
fi
# A local keeps the workspace path out of the engine's environment, whatever
# names the caller exports. The claim stays before the cd, as before: a
# relative PATH entry must not resolve mkdir inside the workspace.
claim_and_enter() {
  local cwd
  cwd=$(printf '%s' "$DATA" | jq -r .cwd) || { view_error 'invalid context'; return 2; }
  (umask 077; mkdir "$DIR/dispatch.started") 2>/dev/null || { view_error 'context has already been dispatched; prepare a fresh context for a retry'; return 2; }
  cd "$cwd"
}
claim_and_enter || exit $?
[ "$KIND" != team ] || export AGENT_TEAM DEBATE_LOG_DIR
export DEBATE_RECEIPT="$RECEIPT" DEBATE_CONDUCTOR_PM_HOST="$HOST"
child=""
stop_dispatch() {
  local status="$1"
  trap '' INT TERM HUP
  # Asynchronous children can inherit ignored SIGINT. TERM reaches debate.sh's
  # own cleanup path; wait so a cancelled PM tool does not orphan a paid round.
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  exit "$status"
}
trap 'stop_dispatch 143' TERM
trap 'stop_dispatch 130' INT
trap 'stop_dispatch 129' HUP
"$SCRIPT_DIR/debate.sh" "${ARGS[@]}" <&0 &
child=$!
rc=0
wait "$child" || rc=$?
child=""
(
  umask 077
  tmp=$(mktemp "$DIR/dispatch-status.XXXXXX")
  jq -cn --argjson rc "$rc" '{exit_code:$rc}' > "$tmp"
  mv "$tmp" "$DIR/dispatch-status.json"
)
exit "$rc"
