#!/usr/bin/env bash
# tail-role.sh — wait for the latest debate run, then live-tail one role's transcript.
#
# Usage:
#   tail-role.sh <gen|crit>
#
# Pane controls:
#   c       clear the pane (also wipes scrollback)
#   space   pause / resume tailing (debate keeps writing; we just stop showing)
#   q       quit this pane
#
# Colors:
#   - Generator pane uses cyan for round banners.
#   - Critic pane uses magenta.
#   - Verdict tokens (only on critic pane) are colored: STRENGTHEN=green,
#     RECONSIDER=yellow, OVERTURN=red.
#
# What it follows: debate.sh appends every attempt of this role (retries
# included) to one append-only file per debate, `stream-<role>.log`, starting
# each attempt with a header line that begins with \x1e. That file is never
# truncated or replaced, so a single `tail -n +1 -F` shows the whole debate
# exactly once, in order, however the rounds were retried or appended. awk turns
# headers into colored round banners. Round files stay clean markdown and are
# not followed.
#
# Multi-debate handling: latest-debate.json pairs a physical directory with a
# team-wide selection sequence. Polling that snapshot detects even A -> B -> A
# between polls. Missing intermediate selections are reported, not replayed.
# A return to the same directory keeps the existing follower and its offset.
#
# A debate created before streams existed has round files but no stream. The
# pane says so once and shows new rounds after the debate is continued.
#
# Log location: $DEBATE_LOG_DIR (default: $PWD/.debate-conductor/log) / $TEAM /
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "tail-role: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
set +m  # no setpgid/job-control requirement in restricted host environments

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/namespace.sh
. "$SCRIPT_DIR/../lib/namespace.sh" || exit 2
# shellcheck source=../lib/selection.sh
. "$SCRIPT_DIR/../lib/selection.sh" || exit 2

ROLE="${1:-}"
case "$ROLE" in
  gen|crit) ;;
  *) echo "usage: $(basename "$0") <gen|crit>" >&2; exit 2 ;;
esac

TEAM=$(agent_team_detect_team) || exit 2
LOG_BASE="${DEBATE_LOG_DIR:-$PWD/.debate-conductor/log}"
LOG_DIR="${LOG_BASE%/}/$TEAM"

# ANSI color setup
RESET=$'\033[0m'
DIM=$'\033[2m'
CYAN=$'\033[1;36m'
MAGENTA=$'\033[1;35m'
GREEN=$'\033[1;32m'
YELLOW=$'\033[1;33m'
RED=$'\033[1;31m'
BORDER='━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━'

if [ "$ROLE" = "gen" ]; then
  LABEL="GENERATOR"
  ROLE_COLOR="$CYAN"
else
  LABEL="CRITIC"
  ROLE_COLOR="$MAGENTA"
fi

print_header() {
  printf '%s── %s ──%s %s(team: %s)%s\n' "$ROLE_COLOR" "$LABEL" "$RESET" "$DIM" "$TEAM" "$RESET"
  printf '%s── log dir: %s%s\n' "$DIM" "$LOG_DIR" "$RESET"
}

# tmux: enable pane-border-status (bottom) and set this pane's title to a
# sticky controls hint. The border is part of tmux's chrome (not the pane
# content), so the hint never scrolls off when content streams in.
setup_tmux_border() {
  [ -z "${TMUX:-}" ] && return 0
  tmux set-option -w pane-border-status bottom 2>/dev/null || true
  tmux set-option -w pane-border-format ' #{pane_title} ' 2>/dev/null || true
  # xterm OSC 2 — sets tmux pane_title
  printf '\033]2;%s · c=clear · space=pause · q=quit\033\\' "$LABEL"
}

# Save tty state so we can restore on exit. Read mode is set to raw single-char
# with no echo so we can poll keystrokes alongside the symlink watcher.
STTY_SAVE=""
if [ -t 0 ]; then
  STTY_SAVE=$(stty -g </dev/tty 2>/dev/null || true)
fi

TAIL_PID=""
FILTER_PID=""
PIPE_STARTING=0
KEY_WAIT=0
PENDING_EXIT=0

handle_signal() {
  # Two windows only record the signal; the code after each acts on it.
  #  - PIPE_STARTING: between fork and $!, so both child PIDs get recorded.
  #  - KEY_WAIT: bash 3.2 runs a trap inside `read -t`, with that read's alarm
  #    still set. Exiting from there runs cleanup under the alarm; when it
  #    fires first, the shell crashes or spins with TERM already ignored.
  if [ "$PIPE_STARTING" = 1 ] || [ "$KEY_WAIT" = 1 ]; then PENDING_EXIT=$1; return 0; fi
  exit "$1"
}

signal_pipeline() {
  local signal="$1" pid
  for pid in "$FILTER_PID" "$TAIL_PID"; do
    [ -z "$pid" ] || kill -s "$signal" -- "$pid" 2>/dev/null || true
  done
}

stop_pipeline() {
  signal_pipeline TERM
  signal_pipeline CONT  # pending TERM kills paused children before output resumes
  [ -z "$TAIL_PID" ] || wait "$TAIL_PID" 2>/dev/null || true
  [ -z "$FILTER_PID" ] || wait "$FILTER_PID" 2>/dev/null || true
  TAIL_PID="" FILTER_PID=""
}

cleanup() {
  trap '' INT TERM HUP
  if [ -n "${DEBATE_VIEW_NONCE:-}" ] && [ -n "${TMUX_PANE:-}" ]; then
    # A retiring process must not erase a replacement viewer's readiness.
    ready=$(tmux show-options -pqv -t "$TMUX_PANE" @debate-view-ready 2>/dev/null || true)
    if printf '%s' "$ready" | jq -e --arg nonce "$DEBATE_VIEW_NONCE" '.nonce == $nonce' >/dev/null 2>&1; then
      tmux set-option -pu -t "$TMUX_PANE" @debate-view-ready 2>/dev/null || true
    fi
  fi
  stop_pipeline
  [ -n "$STTY_SAVE" ] && stty "$STTY_SAVE" </dev/tty 2>/dev/null || true
  printf '\033[?25h' 2>/dev/null || true             # cursor visible
}
trap cleanup EXIT
trap 'handle_signal 130' INT
trap 'handle_signal 143' TERM
trap 'handle_signal 129' HUP

if [ -n "$STTY_SAVE" ]; then
  stty -icanon -echo min 0 time 0 </dev/tty 2>/dev/null || true
fi

setup_tmux_border
print_header
printf '%swaiting for debate to start...%s\n' "$DIM" "$RESET"

shopt -s nullglob

# mawk reads a pipe in large blocks, so stream lines from `tail -F` would sit in
# its input buffer and the pane would stay empty; fflush() only flushes output.
# `-W interactive` makes mawk read line by line. gawk and BSD awk already do.
AWK_STREAM=(awk)
case "$(awk -W version 2>&1 </dev/null || true)" in
  mawk*) AWK_STREAM=(awk -W interactive) ;;
esac

RS_BYTE="$(printf '\036')"
LEGACY_NOTED=""

DIR=""
SEQUENCE=""
PAUSED=0
JQ_NOTED=0
MISSING_NOTED=""

selection_fault() {
  stop_pipeline
  printf '\n%s── selection state invalid (%s) — repair latest-debate.json and restart this pane ──%s\n' "$YELLOW" "$1" "$RESET"
  exit 0
}

# Called in this shell, not a command substitution: preserve the exact
# observed sequence across both waiting-for-stream and active-follower loops.
observe_selection() {
  local rc=0 delta=0 missed=0 noun="selections" action="continuing current stream"
  debate_selection_read "$LOG_DIR" || rc=$?
  [ "$rc" != 2 ] || return 0
  if [ "$rc" = 3 ]; then
    if [ "$JQ_NOTED" = 0 ]; then
      printf '\n%s── jq unavailable or failed — restore jq; selection polling will retry ──%s\n' "$YELLOW" "$RESET"
      JQ_NOTED=1
    fi
    return 0
  fi
  JQ_NOTED=0
  [ "$rc" = 0 ] || selection_fault 'unreadable or malformed snapshot'
  if [ -n "$SEQUENCE" ]; then
    [ -n "$SELECTION_SEQ" ] || selection_fault 'sequence disappeared'
    [ "$SELECTION_SEQ" -ge "$SEQUENCE" ] || selection_fault 'sequence moved backwards'
    delta=$((SELECTION_SEQ - SEQUENCE))
    if { [ "$delta" = 0 ] && [ "$SELECTION_DIR" != "$DIR" ]; } \
       || { [ "$delta" = 1 ] && [ "$SELECTION_DIR" = "$DIR" ]; }; then
      selection_fault 'sequence and directory disagree'
    fi
    if [ "$delta" -gt 1 ]; then missed=$((delta - 1)); fi
  fi
  [ "$missed" != 1 ] || noun="selection"
  [ -n "$SELECTION_DIR" ] || return 0
  if [ -n "$DIR" ] && [ "$SELECTION_DIR" != "$DIR" ]; then
    # Nothing from the old stream may print after the switch notice.
    stop_pipeline
    if [ "$missed" -gt 0 ]; then
      printf '\n%s── missed %s intermediate debate %s — following latest ──%s\n\n' "$YELLOW" "$missed" "$noun" "$RESET"
    else
      printf '\n%s── new debate run detected — following it ──%s\n\n' "$DIM" "$RESET"
    fi
  elif [ "$missed" -gt 0 ]; then
    # Keep the tail's offset on A -> B -> A; restarting with -n +1 would replay
    # A. Suspend output for the notice and preserve a user's paused state.
    if [ -n "$TAIL_PID" ]; then
      signal_pipeline STOP
    fi
    [ -n "$TAIL_PID" ] || action="waiting for current stream"
    printf '\n%s── missed %s intermediate debate %s — %s ──%s\n\n' "$YELLOW" "$missed" "$noun" "$action" "$RESET"
    if [ -n "$TAIL_PID" ] && [ "$PAUSED" = 0 ]; then
      signal_pipeline CONT
    fi
  fi
  DIR="$SELECTION_DIR"
  SEQUENCE="$SELECTION_SEQ"
  if [ ! -d "$DIR" ]; then
    stop_pipeline
    if [ "$MISSING_NOTED" != "$DIR" ]; then
      printf '\n%s── selected debate directory missing — waiting for it or another selection: %s ──%s\n' "$YELLOW" "$DIR" "$RESET"
      MISSING_NOTED="$DIR"
    fi
  else
    MISSING_NOTED=""
  fi
}

if [ -n "${DEBATE_VIEW_NONCE:-}" ] && [ -n "${TMUX_PANE:-}" ]; then
  ready=$(jq -cn --arg nonce "$DEBATE_VIEW_NONCE" --arg role "$ROLE" --arg team "$TEAM" --arg dir "$LOG_DIR" \
    '{nonce:$nonce,role:$role,team:$team,log_dir:$dir}')
  tmux set-option -p -t "$TMUX_PANE" @debate-view-ready "$ready"
fi

while true; do
  observe_selection
  if [ -z "$DIR" ]; then sleep 1; continue; fi
  STREAM="$DIR/stream-$ROLE.log"
  if [ ! -f "$STREAM" ]; then
    if [ "$LEGACY_NOTED" != "$DIR" ]; then
      legacy_rounds=( "$DIR"/round-*-"$ROLE"*.md )
      if [ "${#legacy_rounds[@]}" -gt 0 ]; then
        printf '%sThis debate predates live streams: its rounds are in %s/round-*-%s*.md.\nRounds added by /continue will appear here.%s\n' \
          "$DIM" "$DIR" "$ROLE" "$RESET"
        LEGACY_NOTED="$DIR"
      fi
    fi
    sleep 1
    continue
  fi

  # Ordinary pipe, monitor mode disabled: both children keep the assigned
  # process group. Bash's job table still records each pipeline member.
  # `tail -n +1`: replay the stream from the start; every line in it is
  # displayed exactly once per debate.
  #
  # awk:
  #   - a line starting with \x1e is a record written by debate.sh: an attempt
  #     header becomes a colored 3-line round banner; an end record with a
  #     nonzero rc becomes an "attempt failed" line. Model output cannot contain
  #     \x1e (debate.sh deletes it), so model text cannot forge either.
  #   - plain `<!-- debate-round: ... -->` lines (the round file's own marker,
  #     copied into the stream, or one quoted by a model) are dropped
  #   - colors `Verdict: STRENGTHEN|RECONSIDER|OVERTURN` lines (critic only)
  #   - fflush() after every line keeps streaming visible
  # LC_ALL=C: the stream is read as bytes; macOS awk under a UTF-8 locale stops at
  # a byte that is not UTF-8 (#304). [[:space:]] is ASCII whitespace.
  PIPE_STARTING=1
  tail -n +1 -F "$STREAM" 2>/dev/null \
    | LC_ALL=C "${AWK_STREAM[@]}" \
          -v ROLE_COLOR="$ROLE_COLOR" \
          -v RESET="$RESET" \
          -v GREEN="$GREEN" \
          -v YELLOW="$YELLOW" \
          -v RED="$RED" \
          -v BORDER="$BORDER" \
          -v HDR="$RS_BYTE" '
        # A round file marker, as copied into the stream or quoted by a model.
        function is_marker(line) {
          return line ~ /^<!-- debate-round: [0-9]+ (gen|crit)( [^ ]+)? -->[[:space:]]*$/
        }
        # Records written by debate.sh are `R ROLE` then space-separated tokens
        # (MODEL and id= in headers, rc= and id= in end records). Tokens this
        # viewer does not know are ignored (#53).
        index($0, HDR) == 1 && substr($0, 2) ~ /^<!-- debate-round-end: [0-9]+ (gen|crit)( [^ ]+)+ -->$/ {
          # End record: say so only when the attempt failed. It needs exactly
          # one rc= token, and a numeric one.
          payload = substr($0, 2)
          sub(/^<!-- debate-round-end: /, "", payload)
          sub(/ -->$/, "", payload)
          n = split(payload, parts, " ")
          rc = ""
          rcs = 0
          for (i = 3; i <= n; i++)
            if (parts[i] ~ /^rc=/) { rcs++; rc = substr(parts[i], 4) }
          if (rcs == 1 && rc ~ /^[0-9]+$/ && rc != "0") { printf "\n%s── attempt failed (rc=%s) ──%s\n", YELLOW, rc, RESET; fflush() }
          next
        }
        index($0, HDR) == 1 {
          payload = substr($0, 2)
          if (payload !~ /^<!-- debate-round: [0-9]+ (gen|crit)( [^ ]+)* -->[[:space:]]*$/) next
          sub(/^<!-- debate-round: /, "", payload)
          sub(/ -->[[:space:]]*$/,  "", payload)
          n = split(payload, parts, " ")
          m_role  = (parts[2] == "gen") ? "Generator" : "Critic"
          m_model = (n >= 3 && parts[3] !~ /=/) ? parts[3] : ""
          kimi_env = 0
          printf "\n%s%s%s\n", ROLE_COLOR, BORDER, RESET
          if (m_model != "")
            printf "%s  Round %s · %s · %s%s\n", ROLE_COLOR, parts[1], m_role, m_model, RESET
          else
            printf "%s  Round %s · %s%s\n", ROLE_COLOR, parts[1], m_role, RESET
          printf "%s%s%s\n\n", ROLE_COLOR, BORDER, RESET
          fflush()
          next
        }
        is_marker($0) { next }
        {
          if ($0 != "") {
            if ($0 ~ /^• /) { if (kimi_env == 0) kimi_env = 1 }
            else if (kimi_env == 1 && $0 ~ /^  /) { }
            else { kimi_env = -1 }
          }
          vline = $0
          if (kimi_env == 1) {
            if (vline ~ /^• /) sub(/^• [[:space:]]*/, "", vline)
            else if (vline ~ /^  /) sub(/^  /, "", vline)
          }
          if (vline ~ /^Verdict: STRENGTHEN[[:space:]]*$/) { printf "%s%s%s\n", GREEN,  $0, RESET; fflush(); next }
          if (vline ~ /^Verdict: RECONSIDER[[:space:]]*$/) { printf "%s%s%s\n", YELLOW, $0, RESET; fflush(); next }
          if (vline ~ /^Verdict: OVERTURN[[:space:]]*$/)   { printf "%s%s%s\n", RED,    $0, RESET; fflush(); next }
          print; fflush()
        }
      ' &
  FILTER_PID=$!
  # %+ selects this one pipeline, not unrelated processes. Unlike process
  # substitution, both members are waitable even on macOS Bash 3.2.
  TAIL_PID=$(jobs -p %+ 2>/dev/null) || TAIL_PID=""
  PIPE_STARTING=0
  [ "$PENDING_EXIT" = 0 ] || exit "$PENDING_EXIT"

  PAUSED=0
  RETARGETED=0
  while kill -0 "$TAIL_PID" 2>/dev/null && kill -0 "$FILTER_PID" 2>/dev/null; do
    KEY=""
    if [ -n "$STTY_SAVE" ]; then
      # NOTE: integer timeout — macOS default bash 3.2 doesn't support
      # sub-second `-t` values (added in bash 4.0). With 0.5, 3.2 treats it
      # as 0 (instant timeout) and `read` returns empty without ever seeing
      # the keystroke, so c/space/q appear unresponsive.
      KEY_WAIT=1
      KEY_TICK=$SECONDS
      KEY_RC=0
      IFS= read -rs -t 1 -n 1 KEY </dev/tty 2>/dev/null || KEY_RC=$?
      KEY_WAIT=0
      [ "$PENDING_EXIT" = 0 ] || exit "$PENDING_EXIT"
      # The read is also this loop's pacing. A timeout takes its second, so the
      # clock moves; a terminal that cannot be read (closed with no hangup
      # reaching the trap) fails at once, every time. Wait the second here then.
      if [ "$KEY_RC" != 0 ] && [ -z "$KEY" ] && [ "$SECONDS" = "$KEY_TICK" ]; then sleep 1; fi
    else
      sleep 1
    fi

    case "$KEY" in
      c|C)
        # Clear visible buffer + scrollback (\033[3J), reprint header
        printf '\033[H\033[2J\033[3J'
        print_header
        ;;
      q|Q)
        stop_pipeline
        printf '\n%s[quit]%s\n' "$DIM" "$RESET"
        exit 0
        ;;
      ' ')
        if [ "$PAUSED" = "0" ]; then
          signal_pipeline STOP
          PAUSED=1
          printf '\n%s[paused — press space to resume]%s\n' "$YELLOW" "$RESET"
        else
          signal_pipeline CONT
          PAUSED=0
          printf '\n%s[resumed]%s\n' "$DIM" "$RESET"
        fi
        ;;
    esac

    # A new debate: stop following this one before saying so, so nothing from
    # the old pipeline can print after the notice.
    observe_selection
    if [ -z "$TAIL_PID" ]; then
      RETARGETED=1
      break
    fi
  done

  if [ "$RETARGETED" = "0" ]; then
    # The pipeline ended on its own (e.g. tail or awk was killed). Starting a
    # new one would replay the stream from the start and show every line
    # again, so stop and say so instead.
    stop_pipeline
    printf '\n%s── stream follower stopped — restart this pane to follow the debate again ──%s\n' "$YELLOW" "$RESET"
    exit 0
  fi
done
