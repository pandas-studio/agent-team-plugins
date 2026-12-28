#!/usr/bin/env bash
# repo-fact.sh — fetch one repository fact a reviewer asked for.
#
# A reviewer's NEED CONTEXT section is model output, so its lines are never run
# as they stand. The PM picks the form below that answers a line and passes only
# its values; this script checks them and runs one fixed, read-only command.
# The forms are listed once, in usage().
#
# What is not trusted is the text of the operands: an option, a pathspec or a
# revision expression in one must not change what runs. The user's own git and
# gh configuration, environment and PATH are used as they are.
#
# The command's output and exit status are passed on unchanged. A refusal runs
# no such command: exit 2, with a last stderr line that starts with
# "(repo-fact: ". A readonly IFS is refused with exit 2 before any argument is
# read, with no such line.
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458): a BASH_ENV
# file runs first and can set it. A readonly IFS is refused; the probe runs in a
# subshell because the assignment alone does not report it reliably.
( IFS=x ) 2>/dev/null || { echo "repo-fact: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
# Every pattern below is ASCII. Bash 3.2 matches a bracket range by the
# locale's collation, so under a UTF-8 locale [0-9] or [a-f] would take more.
export LC_ALL=C

usage() {
  cat <<'EOF'
Usage: repo-fact.sh FORM VALUE [PATH]
       repo-fact.sh -h | --help

Checks the values and runs one read-only command:

  pr N                gh pr view N --json number,url,title,state,body,
                        baseRefName,baseRefOid,headRefName,headRefOid
  pr-comments N       gh pr view N --comments
  pr-diff N           gh pr diff N
  pr-checks N         gh pr checks N
  issue N             gh issue view N --json number,url,title,state,body
  issue-comments N    gh issue view N --comments
  run ID              gh run view ID
  run-log-failed ID   gh run view ID --log-failed
  log A..B [PATH]     git log --stat A..B -- [PATH]
  show C [PATH]       git show --stat --patch C -- [PATH]
  file C PATH         the content of PATH in commit C

N        a pull request or issue number: at most 9 digits, no # or leading zero
ID       a workflow run ID: at most 20 digits, no leading zero
A, B, C  commit IDs: 7 to 64 lowercase hexadecimal digits that name exactly one
         object, a commit. Branch and tag names, HEAD~3 and A...B are refused.
PATH     taken literally, no wildcards; not empty and without control
         characters. For log and show it is relative to the
         current directory; for file it is relative to the repository root, or
         to the current directory when it starts with ./ or ../

Quote every value as one single-quoted word. The repository is this directory's,
and for gh the one gh selects here. Nothing is fetched into it: in a partial
clone, log, show and file need Git 2.45.0 or newer.

Environment:
  DEV_TRIO_GH_CLI       gh binary (default: gh)

Exit: the command's own status. When nothing was run: 2, with a last stderr line
  (repo-fact: refused: <reason>)
  (repo-fact: commit not found: <id>)
A 2 without such a line is the command's own, with one exception: a readonly IFS
is refused with exit 2 and "repo-fact: IFS is readonly; refusing to run".
EOF
}

stop() {
  printf '(repo-fact: %s)\n' "$1" >&2 || :
  exit 2
}
refuse() { stop "refused: $1"; }
# Git's own message comes first and need not end its line; the marker's must be its own.
git_failed() { echo >&2 || :; refuse "git failed"; }

# A decimal number without leading zeros, at most $2 digits long.
check_number() {
  case "$1" in ""|0*|*[!0-9]*) refuse "not a number of the expected form" ;; esac
  [ "${#1}" -le "$2" ] || refuse "number too long"
}

check_commit_form() {
  case "$1" in ""|*[!0-9a-f]*) refuse "not a commit ID" ;; esac
  { [ "${#1}" -ge 7 ] && [ "${#1}" -le 64 ]; } || refuse "a commit ID has 7 to 64 digits"
}

check_path() {
  case "$1" in
    "") refuse "empty path" ;;
    *[[:cntrl:]]*) refuse "control character in the path" ;;
  esac
}

# An older Git does not know GIT_NO_LAZY_FETCH, so in a partial clone it would
# fetch a missing object. Any of these three keys makes a repository one, as in
# pr-context.sh. GIT_CONFIG redirects `git config` only, not the object lookups.
prepare_git() {
  local rc=0
  unset GIT_CONFIG
  export GIT_NO_LAZY_FETCH=1 GIT_LITERAL_PATHSPECS=1
  git config --get-regexp '^(extensions\.partialclone|remote\..*\.(promisor|partialclonefilter))$' >/dev/null || rc=$?
  case "$rc" in
    1) return 0 ;;
    0) ;;
    *) git_failed ;;
  esac
  git --no-lazy-fetch version >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0) ;;
    129) refuse "a partial clone needs Git 2.45.0 or newer" ;;
    *) git_failed ;;
  esac
}

# Set OID to the full ID of the one object that $1 abbreviates. --disambiguate
# looks at object IDs only: a branch may be named like one, and rev-parse
# --verify would take the branch.
resolve_commit() {
  local type
  OID=$(git rev-parse --disambiguate="$1") || git_failed
  case "$OID" in
    "") stop "commit not found: $1" ;;
    *[!0-9a-f]*) refuse "ambiguous commit ID" ;;   # one line per object
    "$1"*) ;;
    # Git drops what follows a full ID: 41 digits can find a 40-digit object.
    *) stop "commit not found: $1" ;;
  esac
  type=$(git cat-file -t "$OID") || git_failed
  [ "$type" = commit ] || refuse "the ID names a $type, not a commit"
}

run_gh() {
  local gh="${DEV_TRIO_GH_CLI:-gh}"
  command -v "$gh" >/dev/null 2>&1 || refuse "gh not found"
  # On a terminal gh would start a pager or a prompt.
  GH_PAGER=cat GH_PROMPT_DISABLED=1 exec "$gh" "$@" </dev/null
}

if [ "$#" -eq 1 ]; then
  case "$1" in -h|--help) usage; exit 0 ;; esac
fi

FORM="${1-}"
case "$FORM" in
  pr|pr-comments|pr-diff|pr-checks|issue|issue-comments|run|run-log-failed) MIN=2 MAX=2 ;;
  log|show) MIN=2 MAX=3 ;;
  file) MIN=3 MAX=3 ;;
  *) refuse "unknown form; see repo-fact.sh --help" ;;
esac
{ [ "$#" -ge "$MIN" ] && [ "$#" -le "$MAX" ]; } || refuse "wrong number of values for $FORM"
VALUE="$2"

case "$FORM" in
  pr|pr-*|issue|issue-*) check_number "$VALUE" 9 ;;
  run|run-*) check_number "$VALUE" 20 ;;
esac
case "$FORM" in
  pr) run_gh pr view "$VALUE" --json number,url,title,state,body,baseRefName,baseRefOid,headRefName,headRefOid ;;
  pr-comments) run_gh pr view "$VALUE" --comments ;;
  pr-diff) run_gh pr diff "$VALUE" ;;
  pr-checks) run_gh pr checks "$VALUE" ;;
  issue) run_gh issue view "$VALUE" --json number,url,title,state,body ;;
  issue-comments) run_gh issue view "$VALUE" --comments ;;
  run) run_gh run view "$VALUE" ;;
  run-log-failed) run_gh run view "$VALUE" --log-failed ;;
esac

# The git forms. Every value is checked before git runs at all.
if [ "$FORM" = log ]; then
  case "$VALUE" in *..*) ;; *) refuse "log needs a range A..B" ;; esac
  FROM="${VALUE%%..*}"
  TO="${VALUE#*..}"   # A...B leaves a dot here, which is no digit
  check_commit_form "$FROM"
  check_commit_form "$TO"
else
  check_commit_form "$VALUE"
fi
[ "$#" -eq 2 ] || check_path "$3"
prepare_git
case "$FORM" in
  log)
    resolve_commit "$FROM"; FROM="$OID"
    resolve_commit "$TO"; TO="$OID"
    shift 2
    exec git --no-pager log --stat "$FROM..$TO" -- ${1+"$1"} ;;
  show)
    resolve_commit "$VALUE"
    shift 2
    exec git --no-pager show --stat --patch "$OID" -- ${1+"$1"} ;;
  file)
    # Not git show: it reads C:README.md..HEAD as a range.
    resolve_commit "$VALUE"
    exec git cat-file blob "$OID:$3" ;;
esac
