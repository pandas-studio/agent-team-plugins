#!/usr/bin/env bash
# common.sh — shared helpers for spec-trio (and ralph-{solo,trio,debate,meta}.sh).
#
# Vendored from the ralph-trio plugin's canonical post-port common.sh
# (Antigravity-era; carries the commit_worktree_changes SHIP-durability fix).
# Re-sync with:  cp ../ralph-trio/lib/common.sh ./lib/common.sh
# then re-append the spec_workspace_root / spec_init_log_dir overrides at the
# bottom and restore this header. spec-trio carries its own snapshot so it has
# no cross-plugin sourcing dependency; tests/smoke-pr5.sh catches breakage on
# re-sync. Drift is acceptable — the workspace/team/promise/worktree helpers are
# a stable interface.
#
# Workspace-root note: spec-trio defaults to $PWD/.spec-trio (see
# spec_workspace_root at the bottom of this file). The ralph-trio variants that
# share this lib keep using $PWD/.ralph-trio. Both honor an explicit
# RALPH_TRIO_WORKSPACE / SPEC_TRIO_WORKSPACE env var if set.
#
# Usage from a bin/ script:
#   SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
#   PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
#   . "$PLUGIN_ROOT/lib/common.sh"
#
# Provides:
#   ralph_workspace_root       -> echo $RALPH_TRIO_WORKSPACE (default $PWD/.ralph-trio)
#   detect_team                -> echo team name
#   ralph_make_run_dir DIR     -> create DIR; a new one is kept out of Git
#   init_log_dir               -> create + echo log dir for current $TEAM
#   ralph_state_dir            -> echo state dir for current $TEAM
#   check_promise FILE         -> rc=0 if <promise>COMPLETE</promise> present
#   enforce_max_iter CUR MAX   -> rc=0 to continue, rc=1 if cap reached
#   parse_runtime SPEC         -> echo seconds (accepts 6h / 30m / 120s / 7200)
#   enforce_max_runtime DEADLINE_TS  -> rc=0 to continue, rc=1 if past deadline
#   with_worktree ITER BASE    -> echo new worktree path
#   merge_or_discard_worktree WT ITER PASSED_FLAG ORIGINAL_DIR
#   ralph_log MSG              -> stderr, prefixed with [ralph TS]

set -uo pipefail

_NAMESPACE_LIB="$PLUGIN_ROOT/lib/namespace.sh"
[ -f "$_NAMESPACE_LIB" ] || { echo "spec-trio: namespace.sh not found at $_NAMESPACE_LIB" >&2; return 1 2>/dev/null || exit 1; }
# shellcheck source=namespace.sh
. "$_NAMESPACE_LIB"
unset _NAMESPACE_LIB

# ralph_workspace_root — resolve the workspace artifact root.
#
# Plugin context: the plugin itself is installed read-only (under
# ~/.claude/plugins/...), so logs and state must live in the user's workspace.
# Default: $PWD/.ralph-trio (mirrors dev-trio's $PWD/.dev-trio).
# Override: set RALPH_TRIO_WORKSPACE to point anywhere else (e.g., on a fast
# disk for heavy worktree runs).
ralph_workspace_root() {
  printf '%s\n' "${RALPH_TRIO_WORKSPACE:-$PWD/.ralph-trio}"
}

# Team namespace — same priority used by .agents-dev/ and .agents-debate/ wrappers:
# $AGENT_TEAM env > tmux @team-name window option > tmux session name > "default"
#
# Defense: the team name flows directly into a filesystem path
# ($WORKSPACE/log/$TEAM, $WORKSPACE/state/$TEAM). lib/namespace.sh rejects an
# explicit AGENT_TEAM outside [A-Za-z0-9][A-Za-z0-9._-]* (hard error) and
# sanitizes a tmux-derived name to that set with a loud warning.
detect_team() {
  agent_team_detect_team
}

# ralph_make_run_dir DIR — mkdir -p for a path that holds a slash, and a DIR that
# this call creates is kept out of Git by a .gitignore holding `*`, which covers
# itself too. Without it `git add -A` takes the transcripts, and a reviewer told to
# read every untracked file reads them.
# A DIR that was there before is left alone, empty or not: it may be the user's
# (a link, or a workspace set to a source tree), and `*` would hide their files.
# The last mkdir, without -p, tells the two apart: with a look before it, a path
# such as missing/../DIR or a caller's readonly variable gave the wrong answer.
# Known limits, both between the mkdir and the write: a run killed there leaves a
# DIR that no later run adds the file to, and a second run can already use DIR.
ralph_make_run_dir() {
  [ ! -d "$1" ] || return 0
  mkdir -p "${1%/*}" || return
  if ! mkdir "$1" 2>/dev/null; then
    [ ! -d "$1" ] || return 0  # another run was first
    mkdir "$1" || return  # says what is wrong
  fi
  # noclobber keeps a file that is there. The inner subshell's stdout is the file,
  # because after a failed write Bash 3.2 prints the text again on whatever stdout is.
  ( umask 077; set -C; ( printf '*\n' ) > "$1/.gitignore" ) 2>/dev/null || true
  # The run works without the file, so this is only a warning.
  [ -s "$1/.gitignore" ] || printf '%s: could not write %q; Git may list the files of this run\n' "${0##*/}" "$1/.gitignore" >&2 || true
}

# init_log_dir — requires TEAM in env. Echoes the workspace-scoped path.
init_log_dir() {
  : "${TEAM:?init_log_dir: TEAM not set}"
  local d
  d="$(ralph_workspace_root)/log/$TEAM"
  (umask 077; ralph_make_run_dir "$d")
  printf '%s\n' "$d"
}

# ralph_state_dir — requires TEAM in env. Echoes the workspace-scoped state dir.
ralph_state_dir() {
  : "${TEAM:?ralph_state_dir: TEAM not set}"
  local d
  d="$(ralph_workspace_root)/state/$TEAM"
  ralph_make_run_dir "$d"
  printf '%s\n' "$d"
}

# check_promise FILE — rc=0 if the completion marker stands on a line of its
# own. A marker inside other text (a quoted note, the driver's `Task: %s` line
# carrying untrusted task text) does not end the loop.
check_promise() {
  local f="$1"
  [ -f "$f" ] || return 1
  grep -Eq '^[[:space:]]*<promise>COMPLETE</promise>[[:space:]]*$' "$f"
}

# enforce_max_iter CUR MAX — rc=0 ok, rc=1 cap reached.
enforce_max_iter() {
  local cur="$1" max="$2"
  [ "$max" -le 0 ] && return 0   # 0 = unlimited
  [ "$cur" -le "$max" ]
}

# parse_runtime SPEC — accepts "6h", "30m", "120s", or bare integer (seconds).
# rc=1 (with a message on stderr) for anything else — "1d", "1h30m", "90min" —
# so callers can refuse to start instead of silently running with no deadline.
# Callers invoke it in $(...), where an exit would only end the subshell: check
# the rc.
parse_runtime() {
  local spec="$1" num mult=1
  case "$spec" in
    *h) num="${spec%h}"; mult=3600 ;;
    *m) num="${spec%m}"; mult=60 ;;
    *s) num="${spec%s}" ;;
    *)  num="$spec" ;;
  esac
  case "$num" in
    ''|*[!0-9]*)
      echo "invalid --max-runtime '$spec' (expected N, Ns, Nm or Nh)" >&2
      return 1 ;;
  esac
  # Strip leading zeros: $(( 08 )) is an invalid octal literal.
  num="${num#"${num%%[!0]*}"}"
  num="${num:-0}"
  # 9 digits * 3600 stays far inside 64-bit arithmetic, even plus `date +%s`.
  if [ "${#num}" -gt 9 ]; then
    echo "invalid --max-runtime '$spec' (too large)" >&2
    return 1
  fi
  echo $(( num * mult ))
}

# enforce_max_runtime DEADLINE_TS — rc=0 ok, rc=1 past deadline.
# Caller computes DEADLINE_TS = $(date +%s) + parsed seconds at start.
enforce_max_runtime() {
  local deadline="$1"
  [ "$deadline" -le 0 ] && return 0   # 0 = unlimited
  [ "$(date +%s)" -lt "$deadline" ]
}

# with_worktree ITER BASE — creates a fresh /tmp/ralph-${TEAM}-iter-${ITER}.XXXXXX
# on a new branch ralph/${TEAM}-iter-${ITER}-XXXXXX from BASE, echoes the
# worktree path. rc=1 (nothing echoed) when the worktree can't be created;
# callers must check it. Caller must `cd` into it.
#
# The mktemp suffix makes path and branch unique per call. Team + iter alone
# are shared by every run in the same team (team is `default` outside tmux),
# so an earlier version that force-removed a pre-existing path and deleted a
# pre-existing branch could destroy another live run's work — and, when the
# add failed, still echoed the path so this run worked inside the other one.
# Nothing is removed here: an existing path or branch is simply never reused.
with_worktree() {
  local iter="$1" base="$2"
  : "${TEAM:?with_worktree: TEAM not set}"
  local wt br
  wt=$(mktemp -d "/tmp/ralph-${TEAM}-iter-${iter}.XXXXXX") \
    || { ralph_log "ERROR: mktemp failed for iter $iter worktree"; return 1; }
  br="ralph/${TEAM}-iter-${iter}-${wt##*.}"
  if ! git worktree add -b "$br" "$wt" "$base" >&2; then
    rmdir "$wt" 2>/dev/null || true
    ralph_log "ERROR: git worktree add failed for $br (iter $iter)"
    return 1
  fi
  printf '%s\n' "$wt"
}

# worktree_branch WT ITER — echo the branch with_worktree created for WT: the
# name carries WT's mktemp suffix. Derived from the path, never read back from
# the worktree, because the coder may have switched WT to another branch —
# which must then not be merged, validated as ours, or deleted.
worktree_branch() {
  : "${TEAM:?worktree_branch: TEAM not set}"
  printf 'ralph/%s-iter-%s-%s\n' "$TEAM" "$2" "${1##*.}"
}

# worktree_on_own_branch WT ITER — rc=0 if WT still has its generated branch
# checked out; otherwise logs and rc=1 (callers preserve the worktree).
worktree_on_own_branch() {
  local wt="$1" iter="$2" want have
  want=$(worktree_branch "$wt" "$iter")
  have=$(git -C "$wt" symbolic-ref --short HEAD 2>/dev/null || true)
  [ "$have" = "$want" ] && return 0
  ralph_log "worktree $wt is on '${have:-<no branch>}', not $want (iter $iter); leaving it for inspection"
  return 1
}

# commit_worktree_changes WT ITER — stage+commit any uncommitted worktree edits
# onto the current iteration branch. The coder may leave its changes uncommitted
# in the working tree (the reviewer inspects `git diff HEAD`), so a SHIP verdict
# approves the working-tree state, not just committed history. Committing here —
# BEFORE pre_merge_validate and the ff-merge — ensures those reviewed changes are
# (a) covered by validation's `base...HEAD` diff and (b) preserved by the
# ff-merge, instead of being silently destroyed by the post-merge
# `git worktree remove --force`. No-op when the tree is clean (coder committed
# normally). An explicit ralph identity keeps the commit working even when git
# user.* is unconfigured (e.g. CI / fresh checkout).
commit_worktree_changes() {
  local wt="$1" iter="$2"
  [ -d "$wt" ] || return 0
  [ -n "$(git -C "$wt" status --porcelain 2>/dev/null)" ] || return 0
  # Never auto-commit onto a branch the coder switched to.
  worktree_on_own_branch "$wt" "$iter" || return 1
  git -C "$wt" add -A >&2 || { ralph_log "ERROR: git add -A failed in worktree (iter $iter); preserving worktree"; return 1; }
  git -C "$wt" -c user.name='ralph' -c user.email='ralph@localhost' \
    commit --no-verify -m "ralph iter ${iter}: coder changes (auto-committed at SHIP)" >&2 \
    || { ralph_log "ERROR: failed to auto-commit worktree changes (iter $iter); preserving worktree"; return 1; }
}

# merge_or_discard_worktree WT ITER PASSED_FLAG ORIGINAL_DIR
# PASSED_FLAG=1 → fast-forward merge into ORIGINAL_DIR's current HEAD; remove worktree.
# PASSED_FLAG=0 → leave branch deleted, remove worktree.
# rc=0 merged (PASSED_FLAG=1) or discarded, and cleaned up; rc=1 nothing landed
# (worktree off its branch, or the fast-forward failed) and the worktree is kept;
# rc=2 merged or discarded, but removing the worktree or its branch failed;
# worktree_leftovers says which of them is left (#114).
merge_or_discard_worktree() {
  local wt="$1" iter="$2" passed="$3" orig="$4"
  local br
  worktree_on_own_branch "$wt" "$iter" || return 1
  br=$(worktree_branch "$wt" "$iter")
  if [ "$passed" = "1" ]; then
    # Without the option a file in the branch replaces an ignored one, such as a transcript.
    if ! git -C "$orig" merge --ff-only --no-overwrite-ignore "$br" >&2; then
      # Keep the worktree too: callers record it as the recovery location.
      ralph_log "merge --ff-only failed for $br; leaving worktree $wt and its branch for inspection"
      return 1
    fi
  fi
  if ! git -C "$orig" worktree remove --force "$wt" >/dev/null 2>&1; then
    ralph_log "could not remove worktree $wt (iter $iter); it is left on disk"
    return 2
  fi
  if [ "$passed" != "1" ] && ! git -C "$orig" branch -D "$br" >/dev/null 2>&1; then
    ralph_log "could not delete branch $br (iter $iter)"
    return 2
  fi
}

# worktree_leftovers WT ITER ORIGINAL_DIR — the fix_plan.md lines naming what
# is left of iteration ITER after a failed merge_or_discard_worktree. Read from
# disk, not inferred from its rc: a coder can remove the worktree, or switch
# it off its branch and delete that branch, before cleanup runs.
worktree_leftovers() {
  local br found=0
  br=$(worktree_branch "$1" "$2")
  if [ -d "$1" ]; then
    printf 'Worktree: %s\n' "$1"
    found=1
  fi
  if git -C "$3" rev-parse -q --verify "refs/heads/$br" >/dev/null 2>&1; then
    printf 'Branch: %s\n' "$br"
    found=1
  fi
  [ "$found" = 1 ] || printf 'Left: nothing (worktree %s and branch %s are gone)\n' "$1" "$br"
}

# ralph_log MSG — stderr with [ralph TS] prefix.
ralph_log() {
  printf '[ralph %s] %s\n' "$(date +%H:%M:%S)" "$*" >&2
}

# pop_top_task BACKLOG_FILE — echoes the first unchecked task line ("- [ ] ...")
# and rewrites the file with that line marked done ("- [x] ..."). Empty echo +
# rc=1 if no pending task remains, rc=2 on read or update failure.
# LC_ALL=C: the backlog is read as bytes, so a byte that is not UTF-8 cannot fail
# awk (#480). Only ASCII whitespace is whitespace.
pop_top_task() {
  local f="$1"
  local task tmp
  task=$(LC_ALL=C awk '/^[[:space:]]*-[[:space:]]*\[ \][[:space:]]+/ { print NR ":" $0; exit }' "$f") || return 2
  [ -n "$task" ] || return 1
  local lineno="${task%%:*}" text="${task#*:}"
  tmp=$(mktemp "$f.XXXXXX") || return 2
  if ! cp -p "$f" "$tmp" ||
     ! LC_ALL=C awk -v ln="$lineno" 'NR==ln { sub(/\[ \]/, "[x]") } { print }' "$f" > "$tmp" ||
     ! mv -f "$tmp" "$f"; then
    rm -f "$tmp"
    return 2
  fi
  # strip leading "- [ ] " from text for caller convenience
  printf '%s\n' "$text" | LC_ALL=C sed -E 's/^[[:space:]]*-[[:space:]]*\[[ x]\][[:space:]]+//'
}

# append_to_backlog FILE LINE — adds a new pending task to the bottom.
append_to_backlog() {
  local f="$1" line="$2"
  printf -- '- [ ] %s\n' "$line" >> "$f"
}

# build_fix_plan_excerpt FILE [TAIL_LINES] — echoes the last TAIL_LINES of
# fix_plan.md with literal closing-tag stripped, ready to be inlined into a
# prompt inside <fix_plan_md> tags. Default tail = 200 lines.
#
# Why an excerpt rather than the whole file: fix_plan grows unboundedly as
# iterations accumulate; injecting the full file every iter blows the context
# window. The agent can still Read the full file via tools if needed — the
# injection just provides a trusted recent-history view.
build_fix_plan_excerpt() {
  local f="$1" tail_lines="${2:-200}"
  [ -f "$f" ] || { echo ""; return 0; }
  local body
  body=$(tail -n "$tail_lines" "$f")
  # Strip our own closing fence so untrusted fix_plan content (possibly written
  # by a prior compromised iteration) can't escape <fix_plan_md> boundary.
  body="${body//<\/fix_plan_md>/[STRIPPED-CLOSING-TAG]}"
  printf '%s\n' "$body"
}

# awk: secret(s) returns the key name when s holds a key name, "=" or ":", and a value of 16
# characters or more, else "". It reads bytes: run it under LC_ALL=C, where a byte that is
# not UTF-8 cannot end the match (#486). The separators are ASCII whitespace and the UTF-8
# bytes of the Unicode spaces. The value is spelled out 16 times: old mawk has no {16}.
# shellcheck disable=SC2016
_SECRET_AWK='
  BEGIN {
    sp = "([ \t\r\v\f]|\302\205|\302\240|\341\232\200|\342\200[\200-\212\250\251\257]|\342\201\237|\343\200\200)*"
    key = "(api[_-]?key|secret[_-]?key|access[_-]?token|aws_secret|private[_-]?key|password)"
    re = key sp "[:=]" sp
    for (i = 0; i < 16; i++) re = re "[a-z0-9_/+=-]"
  }
  function secret(s) {
    s = tolower(s)
    if (!match(s, re)) return ""
    s = substr(s, RSTART, RLENGTH)
    match(s, key)
    return substr(s, RSTART, RLENGTH)
  }'

# pre_merge_validate WT BASE ITER_BRANCH MAX_DIFF_LINES
# Runs sanity checks on the worktree branch before fast-forward merging.
# rc=0 → safe to merge, rc=1 → block merge (caller should discard). A check that
# could not run blocks too. BASE is the commit the worktree was created from: a
# name such as HEAD would mean the worktree's own tip here, and an empty diff.
# Checks (each failure prints to stderr):
#   1. git diff --check         (whitespace errors, conflict markers)
#   2. diff line count cap      (default MAX_DIFF_LINES=10000; override per call)
#   3. forbidden pattern scan   (likely-secret strings introduced by the diff)
# Callers keep that stderr in a log a later model call may read, so no line of the
# diff is printed, and git's own messages, which can quote content, are dropped.
pre_merge_validate() {
  local wt="$1" base="$2" iter_branch="$3" max_lines="${4:-10000}"
  local fail=0 have from n_lines found
  # The user's diff settings must not decide what is checked.
  local diff=(git -C "$wt" -c core.quotePath=false diff --no-ext-diff --no-textconv --no-color)

  # 0. the worktree must still be on its iteration branch — otherwise the
  # checks below would validate whatever history the coder switched to.
  if ! have=$(git -C "$wt" symbolic-ref --short HEAD 2>/dev/null) || [ "$have" != "$iter_branch" ]; then
    ralph_log "  validate FAIL: worktree is on '${have:-<no branch>}', not $iter_branch"
    return 1
  fi
  if ! from=$(git -C "$wt" merge-base "$base" HEAD 2>/dev/null); then
    ralph_log "  validate FAIL: no common commit with the base $base"
    return 1
  fi

  # 1. whitespace / conflict marker check
  if ! "${diff[@]}" --check "$from" HEAD -- >/dev/null 2>&1; then
    ralph_log "  validate FAIL: git diff --check (whitespace errors or conflict markers)"
    # git prints each reported line after its message, as "+<line>".
    "${diff[@]}" --check "$from" HEAD -- 2>/dev/null \
      | LC_ALL=C awk "$_SECRET_AWK"'
          /^\+/ { next }
          { print "    " (/^"/ || secret($0) != "" ? "(line withheld)" : $0) }' >&2 || true
    fail=1
  fi

  # 2. diff size cap
  if ! n_lines=$(set -o pipefail; "${diff[@]}" "$from" HEAD -- 2>/dev/null | wc -l | tr -d ' '); then
    ralph_log "  validate FAIL: could not measure the diff"
    fail=1
  elif ! [ "$n_lines" -le "$max_lines" ]; then   # a cap that is no number refuses too
    ralph_log "  validate FAIL: diff is $n_lines lines (cap=$max_lines). Likely runaway iter; refusing merge."
    fail=1
  fi

  # 3. forbidden pattern scan (added lines only)
  # Pattern is intentionally narrow: looks for what *looks* like a secret being
  # introduced (added line containing one of these tokens followed by =/: and
  # a long-ish value). False positives are acceptable — operator can override.
  # --text reads files git calls binary, by a NUL or by an attribute. ">" marks an
  # added line, so no content can pass for a header. A name git had to quote is
  # withheld: its escapes could hide a value from secret().
  if ! found=$(
    set -o pipefail
    git -C "$wt" -c core.quotePath=false diff-tree -r -M -p -U0 --text \
      --output-indicator-new='>' "$from" HEAD -- 2>/dev/null \
      | LC_ALL=C tr '\000' '\001' \
      | LC_ALL=C awk "$_SECRET_AWK"'
          /^\+\+\+ / {
            sub(/\t$/, "")   # git ends a name that holds a space with a tab
            path = /^\+\+\+ "/ || secret($0) != "" ? "(file name withheld)" : substr($0, 7)
          }
          /^@@ / { split(substr($3, 2), at, ","); n = at[1] - 1 }
          /^[> ]/ { n++ }
          /^>/ && (k = secret($0)) != "" && ++hits <= 5 { print "    " path ":" n ": " k }'
  ); then
    ralph_log "  validate FAIL: the secret scan could not run"
    fail=1
  elif [ -n "$found" ]; then
    ralph_log "  validate FAIL: suspected secret added in diff (first 5; values not shown):"
    printf '%s\n' "$found" >&2
    fail=1
  fi

  return "$fail"
}

# sha256_file FILE — echo hex digest, portable across macOS/Linux.
# On stdin: given a name that holds a backslash, both tools print one before the digest.
sha256_file() {
  local f="$1"
  [ -f "$f" ] || { echo ""; return 1; }
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 < "$f" | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum < "$f" | awk '{print $1}'
  else
    echo "" ; return 1
  fi
}

# spec_workspace_root — spec-trio's workspace override, parallel to
# ralph_workspace_root. Default: $PWD/.spec-trio. Override: SPEC_TRIO_WORKSPACE.
# Kept as a separate function (rather than reshaping ralph_workspace_root) so
# ralph-* scripts that source this vendored copy continue to use .ralph-trio.
spec_workspace_root() {
  printf '%s\n' "${SPEC_TRIO_WORKSPACE:-$PWD/.spec-trio}"
}

# spec_init_log_dir — spec-trio variant of init_log_dir.
spec_init_log_dir() {
  : "${TEAM:?spec_init_log_dir: TEAM not set}"
  local d
  d="$(spec_workspace_root)/log/$TEAM"
  (umask 077; ralph_make_run_dir "$d")
  printf '%s\n' "$d"
}
