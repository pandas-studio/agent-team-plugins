#!/usr/bin/env bash
# team-3pane.sh — apply the debate-conductor 3-pane live-view layout.
#
#   ┌─────────────────┬─────────────────┬─────────────────┐
#   │                 │                 │                 │
#   │  Claude PM      │  Generator      │  Critic         │
#   │  (this pane)    │ stream-gen.log  │ stream-crit.log │
#   │                 │  (live tail)    │  (live tail)    │
#   │                 │                 │                 │
#   └─────────────────┴─────────────────┴─────────────────┘
#
# Primary mode: --here (default) — splits the current tmux window in place.
# Designed to be invoked from inside Claude Code's Bash tool, after the user
# starts a tmux session and runs `claude` in it. Panes inherit cwd from the
# caller, so workspace-relative log paths resolve correctly.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "team-3pane: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TAIL="$SCRIPT_DIR/tail-role.sh"

# New preflight modes have their own parser; never mix them with legacy flags.
for option in "$@"; do
  case "$option" in
    --view=*|--view-only|--team=*|--log-base=*|--log-dir=*)
      exec bash "$SCRIPT_DIR/../lib/prepare-view.sh" "$@" ;;
    --prune|--prune=*)
      exec bash "$SCRIPT_DIR/../lib/prune-views.sh" "$@" ;;
  esac
done

SESSION="debate-conductor"
ATTACH=1

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Apply the debate-conductor 3-pane layout (PM shell + per-role live tails).

Options:
  -n NAME        Team @team-name window option (default: ${SESSION})
                 Used to namespace logs across windows.
  --new-session  Create a new detached tmux session instead of splitting here.
  --no-attach    With --new-session, do not attach.
  --view=MODE    Prepare auto|tmux|none viewing and emit a private context JSON.
  --view-only    Prepare a detached two-role view (no PM pane).
  --team=ID --log-base=ABS  Explicit preflight context (supply both).
  --log-dir=ABS  Manual-only view of a nonstandard continuation directory.
  --prune        Report which detached views can be removed and print the
                 command removing each; removes nothing itself.
  -h, --help     Show this help.
EOF
}

# NEW_SESSION=0 is here-mode: this script primarily runs from inside Claude/tmux.
NEW_SESSION=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    -n) SESSION="$2"; shift 2 ;;
    --here) NEW_SESSION=0; shift ;;
    --new-session) NEW_SESSION=1; shift ;;
    --no-attach) ATTACH=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

case "${DEBATE_CONDUCTOR_PM_HOST:-claude}" in
  claude) PM_LABEL="Claude"; RUN_HINT="/debate-conductor:run" ;;
  codex)  PM_LABEL="Codex";  RUN_HINT="\$debate-conductor:run" ;;
  agy) PM_LABEL="Antigravity"; RUN_HINT="/debate-conductor:run" ;;
  *) echo "error: DEBATE_CONDUCTOR_PM_HOST must be claude, codex or agy" >&2; exit 2 ;;
esac

command -v tmux >/dev/null 2>&1 || { echo "error: tmux not installed" >&2; exit 2; }
[ -x "$TAIL" ] || { echo "error: $TAIL not found or not executable" >&2; exit 2; }

# shellcheck disable=SC2154  # rc is assigned by the trap body itself.
trap 'rc=$?; echo "error: tmux command failed (line $LINENO, exit $rc). Session=$SESSION may be in an inconsistent state — check with: tmux ls" >&2; exit $rc' ERR

# Apply 3-pane split to a given main pane id, in a window already stamped
# with @team-name. Panes inherit cwd from $MAIN — no explicit -c, so logs
# resolve to the user's workspace.
apply_3pane_split() {
  local MAIN="$1"
  if [ "${DEBATE_MANAGED_VIEW:-}" = 1 ]; then
    # The shared --here guard below is unchanged. Only newly created viewer
    # panes use this explicit context and direct-command lifecycle.
    . "$SCRIPT_DIR/../lib/view.sh"
    local gen crit nonce record base cwd team
    VIEW_TMUX=$(command -v tmux)
    VIEW_SOCKET=${TMUX%%,*}
    cwd=$(pwd -P)
    team=$AGENT_TEAM
    base=$DEBATE_LOG_DIR
    gen=$(view_tmux split-window -h -t "$MAIN" -c "$cwd" -P -F '#{pane_id}' 'exec /bin/sleep 86400')
    crit=$(view_tmux split-window -h -t "$gen" -c "$cwd" -P -F '#{pane_id}' 'exec /bin/sleep 86400')
    view_tmux select-layout -t "$MAIN" even-horizontal
    nonce="$$-$RANDOM-$RANDOM"
    record=$(view_make_record here "$team" "${base%/}/$team" "$cwd" "$gen" "$crit" "$nonce")
    view_tmux set-option -w -t "$MAIN" @debate-view "$record"
    view_start_pane "$gen" gen "$nonce" "$team" "$base" "$cwd" "$TAIL"
    view_start_pane "$crit" crit "$nonce" "$team" "$base" "$cwd" "$TAIL"
    view_tmux select-pane -t "$MAIN"
    SPLIT_PANES="$gen $crit"
    return
  fi
  local MID
  MID=$(tmux split-window -h -t "$MAIN" -P -F "#{pane_id}")
  local RIGHT
  RIGHT=$(tmux split-window -h -t "$MID" -P -F "#{pane_id}")
  tmux select-layout -t "$MAIN" even-horizontal
  local gen_cmd crit_cmd
  printf -v gen_cmd '%q %q' "$TAIL" gen
  printf -v crit_cmd '%q %q' "$TAIL" crit
  tmux send-keys -t "$MID"   "$gen_cmd"  Enter
  tmux send-keys -t "$RIGHT" "$crit_cmd" Enter
  tmux select-pane -t "$MAIN"
  SPLIT_PANES="$MID $RIGHT"
}

# ---- --here guard (#100) ----------------------------------------------------
# Kept identical in debate-conductor/bin/team-3pane.sh and
# dev-trio/bin/team-layout.sh. A layout is only ever built from a one-pane
# window, and @team-layout ("<layout> <pane ids>") is written only once it is
# complete, so a re-run can tell a finished layout from a half-built or
# hand-split window. Every tmux call targets $HERE_PANE's window.

# here_panes — the window's pane ids, sorted, space-separated.
here_panes() {
  tmux list-panes -t "$HERE_PANE" -F '#{pane_id}' | sort | tr '\n' ' '
}

# here_guard LAYOUT — rc 0: build the layout (one-pane window); rc 3: this
# team's LAYOUT is already complete here; rc 2: refused, with a hint on stderr;
# rc 1: a tmux read failed. Callers use `|| rc=$?`, which turns errexit and the
# ERR trap off in here, so every read checks its own status.
here_guard() {
  local layout="$1" tag record live n rec_ids others p
  tag=$(tmux show-options -wqv -t "$HERE_PANE" '@team-name') &&
    record=$(tmux show-options -wqv -t "$HERE_PANE" '@team-layout') &&
    live=$(here_panes) || {
    printf 'error: cannot read the state of the tmux window of %s\n' "$HERE_PANE" >&2
    return 1
  }
  n=$(printf '%s' "$live" | wc -w | tr -d ' ')
  if [ -n "$tag" ] && [ "$tag" != "$SESSION" ]; then
    printf 'error: this window belongs to team %s, not %s.\n' "$tag" "$SESSION" >&2
    printf 'Open a new tmux window (prefix + c) and run this there.\n' >&2
    printf 'To reuse this window instead, close its other panes, then run:\n' >&2
    printf '  tmux set-option -wu -t %s @team-name; tmux set-option -wu -t %s @team-layout\n' \
      "$HERE_PANE" "$HERE_PANE" >&2
    return 2
  fi
  [ "$n" != 1 ] || return 0
  if [ "$tag" = "$SESSION" ] && [ "${record%% *}" = "$layout" ]; then
    # shellcheck disable=SC2086  # the record is a space-separated id list
    rec_ids=$(printf '%s\n' ${record#* } | sort | tr '\n' ' ')
    [ "$rec_ids" != "$live" ] || return 3
  fi
  others=""
  for p in $live; do [ "$p" = "$HERE_PANE" ] || others="$others $p"; done
  printf 'error: this window already has other panes (%s) that are not a complete %s layout for team %s.\n' \
    "${others# }" "$layout" "$SESSION" >&2
  printf 'Open a new tmux window (prefix + c) and run this there, or close the other panes first:\n' >&2
  for p in $others; do printf '  tmux kill-pane -t %s\n' "$p" >&2; done
  return 2
}

# here_stamp LAYOUT PANE... — record the finished layout, but only if the
# window holds exactly these panes (another run may have split it meanwhile).
here_stamp() {
  local layout="$1" want now
  shift
  want=$(printf '%s\n' "$@" | sort | tr '\n' ' ')
  now=$(here_panes) || return 1
  if [ "$now" != "$want" ]; then
    printf 'error: the window changed while the layout was being built; not recording it.\n' >&2
    printf 'Re-run to see what to close, or open a new tmux window.\n' >&2
    return 2
  fi
  tmux set-option -w -t "$HERE_PANE" '@team-layout' "$layout $*"
}
# here_lock — serialize the guard, the build and the stamp per window: two
# runs that both saw one pane would otherwise both split it. A lock directory
# holding the owner's pid, not `tmux wait-for -L`, so it can be inspected and
# removed by hand. Released at exit by the EXIT trap, which bash also runs on
# TERM, HUP and INT; a run that dies without running it (SIGKILL, a crash, or
# any signal before the trap is installed) leaves the lock behind.
# The pid file is what is owned: it is created with noclobber (O_EXCL, a
# shell redirection), because uutils' mkdir (Ubuntu 26.04's default) is not
# atomic: two concurrent runs both succeeded in 131 of 200 races, measured.
# noclobber refuses only an existing regular file, so any existing entry is
# refused before the redirection: a FIFO there would block it.
# A held lock is never taken over, and what it records is not read: two runs
# that both saw the same dead owner would each remove it, the second removing
# the first's live claim (#222). After the wait the lock is reported instead,
# and a new tmux window, which has its own lock, is the way on.
here_lock() {
  local wid i=0
  wid=$(tmux display-message -p -t "$HERE_PANE" '#{window_id}') || return 1
  HERE_LOCK="${TMPDIR:-/tmp}/agent-team-layout.$(id -u).$(printf '%s %s' "${TMUX%%,*}" "$wid" | cksum | cut -d' ' -f1)"
  until mkdir "$HERE_LOCK" 2>/dev/null && [ ! -e "$HERE_LOCK/pid" ] && [ ! -L "$HERE_LOCK/pid" ] \
      && (set -C; echo "$$" > "$HERE_LOCK/pid") 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -ge 100 ]; then
      printf 'error: the layout lock for this window (%q) is still held: another layout run is setting up this window, or one was killed before it could release the lock.\n' \
        "$HERE_LOCK" >&2
      printf 'Retry when it finishes, or open a new tmux window (prefix + c) and run this there; remove the lock once no layout run for this window is active.\n' >&2
      return 2
    fi
    sleep 0.1
  done
  trap 'rm -rf "$HERE_LOCK"' EXIT
}
# -----------------------------------------------------------------------------

if [ "$NEW_SESSION" = "0" ]; then
  [ -n "${TMUX:-}" ] || {
    cat >&2 <<EOF
error: not inside a tmux session.

Start tmux first, then run this script (or invoke /debate-conductor:bootstrap):

    tmux new-session -s debate
    # inside tmux:
    claude
    # inside claude:
    /debate-conductor:bootstrap

Alternatively, use --new-session to create a detached session here.
EOF
    exit 2
  }
  HERE_PANE="${TMUX_PANE:-}"
  if [ -z "$HERE_PANE" ]; then
    HERE_PANE=$(tmux display-message -p '#{pane_id}' 2>/dev/null) || HERE_PANE=""
  fi
  [ -n "$HERE_PANE" ] && tmux display-message -t "$HERE_PANE" -p '#S' >/dev/null 2>&1 || {
    echo "error: cannot reach tmux server from \$TMUX=$TMUX" >&2; exit 2; }
  lock_rc=0
  here_lock || lock_rc=$?
  [ "$lock_rc" = 0 ] || exit "$lock_rc"
  guard_rc=0
  here_guard debate-3pane || guard_rc=$?
  if [ "$guard_rc" = 3 ]; then
    echo "✓ 3-pane layout already present (team: ${SESSION}). Run ${RUN_HINT} in the ${PM_LABEL} pane."
    exit 0
  fi
  [ "$guard_rc" = 0 ] || exit "$guard_rc"
  tmux set-option -w -t "$HERE_PANE" '@team-name' "$SESSION"
  tmux rename-window -t "$HERE_PANE" "$SESSION"
  apply_3pane_split "$HERE_PANE"
  # shellcheck disable=SC2086  # two pane ids
  here_stamp debate-3pane "$HERE_PANE" $SPLIT_PANES || exit $?
  echo "✓ 3-pane split applied (team: ${SESSION}). Run ${RUN_HINT} in the ${PM_LABEL} pane."
  exit 0
fi

# --new-session path: detached session; primarily for headless smoke testing.
if tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "Session '$SESSION' already exists — attaching."
else
  MAIN_P=$(tmux new-session -d -s "$SESSION" -n "$SESSION" -P -F "#{pane_id}")
  tmux set-option -w -t "$SESSION" '@team-name' "$SESSION"
  apply_3pane_split "$MAIN_P"
  # Recorded like a --here layout, so a later --here in it is a no-op (#100).
  HERE_PANE="$MAIN_P"
  # shellcheck disable=SC2086  # two pane ids
  here_stamp debate-3pane "$MAIN_P" $SPLIT_PANES || exit $?
  tmux send-keys -t "$MAIN_P" "# debate-conductor ready for ${PM_LABEL} (team: ${SESSION}). Run ${RUN_HINT} to start." Enter
fi

if [ "$ATTACH" = "1" ]; then
  if [ -n "${TMUX:-}" ]; then
    tmux switch-client -t "$SESSION"
  else
    tmux attach -t "$SESSION"
  fi
else
  echo "✓ Session '$SESSION' ready (detached). Attach with:  tmux attach -t $SESSION"
fi
