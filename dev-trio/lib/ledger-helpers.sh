#!/usr/bin/env bash
# ledger-helpers.sh <verb> [argument] — the shell functions review_ledger.py
# calls, so the ledger checks a directory and validates a result with the code
# the wrappers use.
#
#   main-worktree        `git worktree list --porcelain -z` for $PWD, passed
#                        through; the output is NUL-separated, so the caller
#                        parses it
#   prepare-dir <path>   dev_trio_prepare_log_dir on an absolute path: checks
#                        it and every ancestor, creates what is missing,
#                        prints the physical path
#   read-result          review_result_read on stdin; prints the document
#
# Exit 2: usage, a missing library or tool, a directory the checks refuse.
# Exit 3: read-result rejected the document. Exit 4: prepare-dir could not
# create a directory. main-worktree fails with the status of the git probe.
set -euo pipefail

ROOT=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd) || exit 2
for _lib in host.sh review-result.sh; do
  if [ ! -f "$ROOT/lib/$_lib" ] || [ ! -r "$ROOT/lib/$_lib" ]; then
    echo "review-ledger: $_lib is not a readable file at $ROOT/lib/$_lib" >&2
    exit 2
  fi
done
. "$ROOT/lib/host.sh"
. "$ROOT/lib/review-result.sh"

usage() {
  echo "usage: ledger-helpers.sh main-worktree | prepare-dir <absolute path> | read-result" >&2
  exit 2
}

case "${1:-}" in
  main-worktree)
    [ "$#" -eq 1 ] || usage
    dev_trio_git_bounded "$PWD" worktree list --porcelain -z || exit $?
    ;;
  prepare-dir)
    [ "$#" -eq 2 ] || usage
    case "$2" in /*) ;; *) usage ;; esac
    _rc=0
    dev_trio_prepare_log_dir "$2" || _rc=$?
    case "$_rc" in
      0) ;;
      3) exit 4 ;;
      *) exit 2 ;;
    esac
    ;;
  read-result)
    [ "$#" -eq 1 ] || usage
    if ! command -v jq >/dev/null 2>&1; then
      echo "review-ledger: jq is required" >&2
      exit 2
    fi
    review_result_read /dev/stdin || exit 3
    ;;
  *)
    usage
    ;;
esac
