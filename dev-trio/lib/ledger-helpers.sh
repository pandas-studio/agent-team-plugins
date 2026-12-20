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
#   check-paths [--team <dir>] <path>...
#                        the same checks on each absolute path and every
#                        ancestor (a link's owner and ACL included), and the
#                        team-directory rule on <dir>; creates nothing
#   read-result          review_result_read on stdin; prints the document
#
# Exit 2: usage, a missing library or tool, a directory the checks refuse, a
# readonly IFS.
# Exit 3: read-result rejected the document. Exit 4: prepare-dir could not
# create a directory. main-worktree fails with the status of the git probe.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "ledger-helpers: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'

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
  echo "usage: ledger-helpers.sh main-worktree | prepare-dir <absolute path> |" \
    "check-paths [--team <absolute path>] <absolute path>... | read-result" >&2
  exit 2
}

# What dev_trio_prepare_log_dir checks before it creates anything, on paths a
# caller has already resolved.
check_paths() {
  local team="" uid caller private_gid path
  if [ "${1:-}" = --team ]; then
    [ "$#" -ge 2 ] || usage
    case "$2" in /*) ;; *) usage ;; esac
    team="$2"
    shift 2
  fi
  for path in "$@"; do
    case "$path" in /*) ;; *) usage ;; esac
  done
  dev_trio_check_platform || exit 2
  case "$_DEV_TRIO_OS" in
    Darwin|Linux) ;;
    *) echo 'dev-trio: unsupported OS for log validation' >&2; exit 2 ;;
  esac
  uid=$(id -u) || exit 2
  # Only the macOS ACL check needs the caller's name; a Linux process may run
  # under a uid with no account entry (a container), and is checked by uid.
  caller=""
  private_gid=-1
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    caller=$(id -un) || caller=""
    if [ -z "$caller" ]; then
      echo 'dev-trio: cannot identify caller for log ACL validation' >&2
      exit 2
    fi
    private_gid=$(_dev_trio_private_group_gid) || private_gid=-1
  fi
  for path in "$@"; do
    _dev_trio_check_log_ancestors "$path" "" "$uid" "$private_gid" "$caller" || exit 2
  done
  if [ -n "$team" ]; then
    _dev_trio_check_log_ancestors "$team" "$team" "$uid" "$private_gid" "$caller" || exit 2
  fi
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
  check-paths)
    shift
    check_paths "$@"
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
