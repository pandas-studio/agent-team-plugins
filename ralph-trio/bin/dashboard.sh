#!/usr/bin/env bash
# dashboard.sh — minimal live view for a ralph run.
#
# Usage:
#   dashboard.sh                # auto-detect: tail latest-ralph.log
#   dashboard.sh solo|trio|debate
#
# This is a thin wrapper around `tail -F` with a colored header. The dev-trio
# plugin's dashboard.sh is structured around its researcher/reviewer roles and
# hardcodes those names — it doesn't render ralph logs. Use that one for the trio
# variant's inner ask-reviewer/ask-researcher calls; use this one for the ralph
# outer-loop summary.
#
# Reads logs from $RALPH_TRIO_WORKSPACE/log/<team>/ (default $PWD/.ralph-trio).
set -uo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "dashboard: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
# Print text as written: a caller can turn xpg_echo on (BASH_ENV, BASHOPTS), and
# echo would then act on a backslash in a path or a task (#435).
shopt -u xpg_echo

VARIANT="${1:-}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck disable=SC1091
. "$PLUGIN_ROOT/lib/common.sh" || { echo "ralph-dashboard: failed to load $PLUGIN_ROOT/lib/common.sh" >&2; exit 2; }

TEAM=$(detect_team) || exit 2
LOG_DIR="$(ralph_workspace_root)/log/$TEAM"

case "$VARIANT" in
  ""|any)        TARGET="$LOG_DIR/latest-ralph.log";        TITLE="RALPH (any variant)" ;;
  solo)          TARGET="$LOG_DIR/latest-ralph-solo.log";   TITLE="RALPH-SOLO" ;;
  trio)          TARGET="$LOG_DIR/latest-ralph-trio.log";   TITLE="RALPH-TRIO" ;;
  debate)        TARGET="$LOG_DIR/latest-ralph-debate.log"; TITLE="RALPH-DEBATE" ;;
  *)             echo "usage: $0 [solo|trio|debate|any]" >&2; exit 2 ;;
esac

CYAN=$'\033[1;36m'; DIM=$'\033[2m'; RESET=$'\033[0m'
printf '%s═══════════════════════════════════════════════%s\n' "$CYAN" "$RESET"
printf '%s  %s%s  %s[team: %s]%s\n' "$CYAN" "$TITLE" "$RESET" "$DIM" "$TEAM" "$RESET"
printf '%s═══════════════════════════════════════════════%s\n' "$CYAN" "$RESET"
printf '  log: %s\n' "$TARGET"
printf '  %s(Ctrl-C to exit)%s\n\n' "$DIM" "$RESET"

if [ ! -e "$TARGET" ]; then
  printf '  %s(no runs yet — waiting for first call)%s\n' "$DIM" "$RESET"
  while [ ! -e "$TARGET" ]; do sleep 1; done
fi

exec tail -F "$TARGET"
