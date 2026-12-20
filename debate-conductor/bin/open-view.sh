#!/usr/bin/env bash
# Attach a prepared view in a new local terminal; never launch a debate.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "open-view: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/../lib/view.sh"
CONTEXT="" TERMINAL=auto seen=" "
while [ "$#" -gt 0 ]; do
  key=${1%%=*}
  case "$seen" in *" $key "*) view_error "duplicate $key"; exit 2 ;; esac
  seen="$seen$key "
  case "$1" in
    --context) CONTEXT="${2:?--context needs a file}"; shift 2 ;;
    --terminal=*) TERMINAL=${1#*=}; shift ;;
    -h|--help) echo 'Usage: open-view.sh --context FILE [--terminal=auto|ghostty|terminal]'; exit 0 ;;
    *) view_error "unknown argument $1"; exit 2 ;;
  esac
done
case "$TERMINAL" in auto|ghostty|terminal) ;; *) view_error 'invalid terminal'; exit 2 ;; esac
DATA=$(view_context_read "$CONTEXT") || exit 2
HANDLE=""
# Set once this script has verified the prepared view itself; until then the saved
# "ready-detached" status is only what preparation found, so no attach command is offered.
VIEW_OK=""
emit() {
  jq -cn --arg status "$1" --arg reason "$2" --arg code "$3" --arg terminal "$TERMINAL" \
    --arg handle "$HANDLE" --arg view_ok "$VIEW_OK" --argjson context "$DATA" '{status:$status,reason:$reason,reason_code:$code,
      terminal:$terminal,context_file:$context.context_file,attach_command:$context.attach_command,
      terminal_handle:$handle,tail_commands:$context.tail_commands,view_verified:($view_ok == "1"),
      user_message:(if $status == "attached" and $view_ok == "1" then "Live view is attached. " + $reason
        elif $status == "attached" then
          "A terminal client attached, but the prepared view could no longer be verified after the launch; prepare the view again."
        elif $status == "launch-requested" and $view_ok == "1" then $reason
        elif $status == "launch-requested" then
          $reason + "\nThe prepared view could no longer be verified after the launch, so no attach command is given; prepare the view again."
        elif $context.status == "ready-detached" and $view_ok == "1" then
          "Automatic window opening was not completed: " + $reason +
          "\nThe background view remains ready. In another terminal on the same machine/user, run:\n" + $context.attach_command
        elif $context.status == "ready-detached" then
          "Automatic window opening was not completed: " + $reason +
          "\nThe prepared view could not be verified, so no attach command is given; prepare the view again."
        else $context.user_message end)}'
}
fail() { emit "${3:-open-failed}" "$1" "$2"; exit 2; }
ctx_status=$(printf '%s' "$DATA" | jq -r .status) || fail 'Invalid view context.' setup-failed
[ "$ctx_status" = ready-detached ] || fail 'No detached view was prepared; prepare --view-only first.' no-view manual
VIEW_TMUX=$(printf '%s' "$DATA" | jq -r .tmux_bin) &&
  VIEW_SOCKET=$(printf '%s' "$DATA" | jq -r .socket) &&
  SESSION=$(printf '%s' "$DATA" | jq -r .session) &&
  team=$(printf '%s' "$DATA" | jq -r .team) &&
  log_dir=$(printf '%s' "$DATA" | jq -r .log_dir) || fail 'Invalid view context.' setup-failed
TARGET="=$SESSION"
record=$(view_record "$TARGET:") || fail 'Cannot reach the prepared tmux view.' setup-failed
view_record_matches "$record" "$team" "$log_dir" &&
  rtype=$(printf '%s' "$record" | jq -r .type) &&
  [ "$rtype" = detached ] &&
  view_complete "$TARGET:" "$record" &&
  view_geometry_matches "$TARGET:" "$record" || fail 'View identity or geometry changed; prepare it again.' changed-view
owner=$(view_tmux show-options -qv -t "$TARGET:" @debate-view-owner) || fail 'Cannot verify ownership.' changed-view
case "$owner" in debate-conductor-v1:*) ;; *) fail 'Unmanaged session.' changed-view ;; esac
view_wait_ready "$record" || fail 'Viewers are not ready; prepare the view again.' not-ready
clients=$(view_tmux list-clients -t "$TARGET" -F '#{client_name}') || fail 'Cannot inspect attached clients.' setup-failed
VIEW_OK=1
if [ -n "$clients" ]; then emit attached 'A client is already attached; no duplicate window opened.' ''; exit 0; fi
[ "$(uname -s)" = Darwin ] && [ -z "${SSH_CONNECTION:-}${SSH_TTY:-}" ] || fail 'Open a terminal on the same machine/user and use attach_command.' unsupported-host

chosen=$(view_select_terminal "$TERMINAL") || fail 'Ghostty >=1.3 with AppleScript support is required.' unsupported-terminal
TERMINAL=$chosen
if [ "$TERMINAL" = ghostty ]; then
  SCRIPT="$SCRIPT_DIR/../lib/open-ghostty.applescript"
else
  [ -d /System/Applications/Utilities/Terminal.app ] || fail 'Terminal.app is unavailable.' unsupported-terminal
  SCRIPT="$SCRIPT_DIR/../lib/open-terminal.applescript"
fi
command -v osascript >/dev/null || fail 'osascript is unavailable.' unsupported-host
cwd=$(printf '%s' "$DATA" | jq -r .cwd) || fail 'Invalid view context.' setup-failed
CMD="/usr/bin/env -u TMUX -u TMUX_PANE $(view_quote "$VIEW_TMUX") -S $(view_quote "$VIEW_SOCKET") attach-session -t $(view_quote "$TARGET")"
# Ghostty's macOS .shell launcher already prepends `exec -l` (v1.3.1
# src/termio/Exec.zig). It needs an executable, not another exec builtin.
[ "$TERMINAL" = ghostty ] || CMD="exec $CMD"
# After the launch the view is checked again before each result: the tmux server, the
# session or a viewer may be gone by then, or the session replaced by another view.
# The record must equal the one verified before the launch, which already passed
# view_record_matches and the detached-type check; the live state is checked again.
still_verified() {
  local now owner gen crit nonce
  now=$(view_record "$TARGET:") && [ "$now" = "$record" ] &&
    view_complete "$TARGET:" "$now" && view_geometry_matches "$TARGET:" "$now" &&
    owner=$(view_tmux show-options -qv -t "$TARGET:" @debate-view-owner) &&
    case "$owner" in debate-conductor-v1:*) ;; *) false ;; esac &&
    gen=$(printf '%s' "$now" | jq -r .gen) && crit=$(printf '%s' "$now" | jq -r .crit) &&
    nonce=$(printf '%s' "$now" | jq -r .nonce) &&
    view_pane_ready "$gen" gen "$nonce" "$team" "$log_dir" &&
    view_pane_ready "$crit" crit "$nonce" "$team" "$log_dir"
}
# A last client probe that failed leaves the view uninspected, as before the launch.
post_launch_check() { { [ "$probe_ok" = 1 ] && still_verified 2>/dev/null; } || VIEW_OK=""; }
# Each probe records whether list-clients answered; a failure still reads as no client.
probe_clients() {
  if clients=$(view_tmux list-clients -t "$TARGET" -F '#{client_name}' 2>/dev/null); then
    probe_ok=1
  else
    probe_ok="" clients=""
  fi
}
umask 077
ERR="" OUT="" pid="" probe_ok=""
# set -e applies inside the trap: without `|| :` a failed kill or rm would replace
# the exit status (2 after fail) with 1. One rm, so one refused file skips no other.
trap '{ [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null || :; }; [ -z "$ERR" ] || rm -f "$ERR" ${OUT:+"$OUT"} || :' EXIT
ERR=$(mktemp "${CONTEXT%/*}/open-error.XXXXXX") &&
  OUT=$(mktemp "${CONTEXT%/*}/open-output.XXXXXX") ||
  fail 'Cannot create the terminal launcher capture files.' setup-failed
osascript "$SCRIPT" "$CMD" "$cwd" >"$OUT" 2>"$ERR" &
pid=$!
# First Automation consent/cold start may take time. The host tool bounds this
# call; only the AFTER-launch attachment poll is five seconds. Never kill an
# in-flight Apple Event after five seconds and misreport a queued window.
rc=0
wait "$pid" || rc=$?
pid=""
HANDLE=$(cat "$OUT")
code="" reason=""
if [ "$rc" != 0 ]; then
  reason=$(cat "$ERR")
  # osascript can fail without writing to stderr; the user message needs a reason.
  [ -n "$reason" ] || reason='the terminal launcher failed without an error message'
  code=open-failed
  case "$reason" in *-1743*|*'not authorized to send Apple events'*) code=automation-denied ;;
    *'Operation not permitted'*|*'Permission denied'*|*'hiservices-xpcservice'*) code=sandbox-denied ;;
    *-1712*|*'AppleEvent timed out'*) code=automation-timeout ;;
  esac
  # Both launchers create the window before steps that can still fail, so a
  # failed launcher may have opened a window whose client attaches now or a
  # moment later; a native Apple Event timeout may still complete later.
  # Inspect now, then poll as after a success, before reporting failure.
  probe_clients
  if [ -n "$clients" ]; then post_launch_check; emit attached 'Terminal client attachment verified.' ''; exit 0; fi
fi
# About five seconds: SECONDS counts whole seconds.
deadline=$((SECONDS + 5))
while [ "$SECONDS" -lt "$deadline" ]; do
  probe_clients
  if [ -n "$clients" ]; then post_launch_check; emit attached 'Terminal client attachment verified.' ''; exit 0; fi
  # A failed sleep must not end the script under set -e without its JSON.
  sleep 0.1 || break
done
post_launch_check
case "$code" in
  '') emit launch-requested 'Window launch requested; tmux attachment is unconfirmed. Check the new window before attempting another attachment.' attachment-unconfirmed ;;
  automation-timeout) emit launch-requested 'Automation consent may still be pending; the window may appear later. Check the new window/client before attempting another attachment.' automation-timeout ;;
  *) fail "$reason" "$code" ;;
esac
