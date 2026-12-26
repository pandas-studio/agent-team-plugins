#!/usr/bin/env bash
# review-ledger.sh — keep review runs as private, immutable records.
#
# Usage:
#   review-ledger.sh open <thread> [--title TEXT]
#   review-ledger.sh record --thread T --round N --summary PATH --exit-status S
#   review-ledger.sh void --thread T --record ID --reason TEXT
#   review-ledger.sh show [--thread T [--record ID]]
#   review-ledger.sh recall [--thread T] [--include-void] -- TEXT
#
# Every command takes --ledger-dir PATH; without it the ledger is
# DEV_TRIO_LEDGER_DIR, then .dev-trio/ledger in this repository's main
# worktree.
#
# A record is what one `ask-reviewer.sh --summary` call printed: send that
# call's stdout to a file of its own and pass it as --summary, with the exit
# status you saw as --exit-status. The two must agree, or the call did not end
# the way its summary says and nothing is recorded.
#
# Exit codes: 0 done; 1 file-system error; 2 usage, an unsupported platform, a
# thread or record that is not there, a ledger that is missing or not private, a
# readonly IFS;
# 3 the summary cannot be recorded, or a read was incomplete; 4 the destination
# holds something else, or something damaged. README.md, "Review ledger".
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "review-ledger: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'

SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || exit 2
PLUGIN_ROOT=$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd) || exit 2
for _file in host.sh review_ledger.py; do
  if [ ! -f "$PLUGIN_ROOT/lib/$_file" ] || [ ! -r "$PLUGIN_ROOT/lib/$_file" ]; then
    echo "review-ledger: $_file is not a readable file at $PLUGIN_ROOT/lib/$_file" >&2
    exit 2
  fi
done
. "$PLUGIN_ROOT/lib/host.sh"
# Before Python starts: POSIX modes cannot establish privacy in a native
# Windows shell, so nothing may be created there.
dev_trio_check_platform || exit 2
if ! command -v python3 >/dev/null 2>&1; then
  echo "review-ledger: python3 is required" >&2
  exit 2
fi
exec python3 -I "$PLUGIN_ROOT/lib/review_ledger.py" "$@"
