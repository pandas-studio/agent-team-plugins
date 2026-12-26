#!/usr/bin/env bash
# ralph-meta.sh — single-shot post-run audit for a previous Ralph session.
#
# Inspects ralph-*-<TS>.log files + git history since a given timestamp, calls
# ask-reviewer.sh once with a focused review brief, and writes a categorized
# audit Markdown. Optionally re-queues retry candidates into a BACKLOG.md.
#
# This is NOT a loop — it's a one-pass audit you run after Ralph finishes
# (or the next morning after an overnight run). Run from inside your repo.
#
# Usage:
#   ralph-meta.sh --since "2026-05-04 06:00"  [options]
#   ralph-meta.sh --since "2 hours ago"       [options]
#   ralph-meta.sh --since-latest-run          # auto-detect from latest-ralph.log
#
# Options:
#   --variant solo|trio|debate    narrow log scan to one variant (default: any)
#   --rewrite-backlog PATH        if set, append "retry: ..." lines to that BACKLOG.md
#   --base-ref REF                git ref to compare against (default: HEAD's
#                                 first commit before SINCE; falls back to HEAD~10)
#
# Exit status:
#   0  the audit was written, and a requested backlog update succeeded; also
#      --help
#   1  the last line could not be printed (stderr closed), and not 3 or 4
#   2  usage or setup error; the reviewer was not called
#   3  the audit was written, but --rewrite-backlog failed: PATH is not an
#      existing regular file, or a write to it failed. Some items may have been
#      written.
#   4  no usable audit: the reviewer failed, its answer is incomplete or
#      contradicts itself, or the audit file could not be written. The backlog
#      was not touched.
#
# Prerequisites: jq; dev-trio plugin (ask-reviewer.sh via DEV_TRIO_BIN, PATH or `claude plugin list`).

set -uo pipefail
# Restore bash's default IFS before anything else runs (#455). A fresh bash
# never imports IFS from the environment, but a BASH_ENV file runs first and can
# set it. Under an empty IFS, bash 3.2 expands ${a[@]+"${a[@]}"} and ${1+"$@"}
# as one word, and every unquoted expansion here and in the libraries stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "ralph-meta: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
# Print text as written: a caller can turn xpg_echo on (BASH_ENV, BASHOPTS), and
# echo would then act on a backslash in a path or a task (#435).
shopt -u xpg_echo

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
# shellcheck disable=SC1091
. "$PLUGIN_ROOT/lib/common.sh" || { echo "ralph-meta: failed to load $PLUGIN_ROOT/lib/common.sh" >&2; exit 2; }
# shellcheck source=SCRIPTDIR/../lib/plugin-deps.sh
. "$PLUGIN_ROOT/lib/plugin-deps.sh" || { echo "ralph-meta: failed to load lib/plugin-deps.sh" >&2; exit 2; }

SINCE=""
SINCE_LATEST=0
VARIANT=""
REWRITE_BACKLOG=""
BASE_REF=""
REVIEWER_MODEL_OPT=""

# The header above, up to its first line that is not a comment.
usage() { sed -n -e 1d -e '/^#/!q' -e p "$0" >&2; }

needs_value() { echo "$1 needs a value" >&2; exit 2; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --since)            [ "$#" -ge 2 ] || needs_value "$1"; SINCE="$2"; shift 2 ;;
    --since-latest-run) SINCE_LATEST=1; shift ;;
    --variant)          [ "$#" -ge 2 ] || needs_value "$1"; VARIANT="$2"; shift 2 ;;
    --rewrite-backlog)
      [ -n "${2:-}" ] || { echo "--rewrite-backlog needs a path" >&2; exit 2; }
      REWRITE_BACKLOG="$2"; shift 2 ;;
    --base-ref)         [ "$#" -ge 2 ] || needs_value "$1"; BASE_REF="$2"; shift 2 ;;
    --reviewer-model)   [ "$#" -ge 2 ] || exit 2; REVIEWER_MODEL_OPT="$2"; shift 2 ;;
    -h|--help)          usage; exit 0 ;;
    *)                  echo "unknown arg: $1" >&2; usage; exit 2 ;;
  esac
done

export DEV_TRIO_PM_HOST="${DEV_TRIO_PM_HOST:-${RALPH_TRIO_PM_HOST:-claude}}"
[ -z "$REVIEWER_MODEL_OPT" ] || export DEV_TRIO_REVIEWER_MODEL="$REVIEWER_MODEL_OPT"

# Cross-plugin dependency check: ask-reviewer.sh comes from the dev-trio plugin
# (lib/plugin-deps.sh finds it without relying on PATH).
DEP_RC=0
resolve_plugin_script DEV_TRIO_BIN dev-trio@pandas-studio ask-reviewer.sh || DEP_RC=$?
[ "$DEP_RC" -eq 0 ] || { plugin_deps_error ralph-meta dev-trio ask-reviewer.sh DEV_TRIO_BIN "$DEP_RC"; exit 2; }
ASK_REVIEWER="$RESOLVED_SCRIPT"
command -v jq >/dev/null 2>&1 || { echo "ralph-meta: jq is required" >&2; exit 2; }
# shellcheck source=/dev/null
. "$(dirname "$ASK_REVIEWER")/../lib/review-result.sh" || {
  echo "ralph-meta: update dev-trio; its lib/review-result.sh is required, looked for beside $ASK_REVIEWER" >&2
  exit 2
}
AUDITOR_ROLE="$PLUGIN_ROOT/lib/roles/auditor.md"
[ -f "$AUDITOR_ROLE" ] || { echo "ralph-meta: auditor role file not found: $AUDITOR_ROLE" >&2; exit 2; }

TEAM=$(detect_team) || exit 2
LOG_DIR=$(init_log_dir)

# Resolve --since-latest-run
if [ "$SINCE_LATEST" = "1" ]; then
  if [ -L "$LOG_DIR/latest-ralph.log" ]; then
    LATEST="$LOG_DIR/$(readlink "$LOG_DIR/latest-ralph.log")"
    if [ -f "$LATEST" ]; then
      # Extract the @ TS line from the summary
      TS_LINE=$(grep -m1 -E '@ [0-9]{8}-[0-9]{6}' "$LATEST" || true)
      if [ -n "$TS_LINE" ]; then
        TS_RAW=$(echo "$TS_LINE" | sed -nE 's/.*@ ([0-9]{8})-([0-9]{6}).*/\1 \2/p')
        # Convert YYYYMMDD HHMMSS → "YYYY-MM-DD HH:MM:SS"
        D="${TS_RAW% *}"; T="${TS_RAW#* }"
        SINCE="${D:0:4}-${D:4:2}-${D:6:2} ${T:0:2}:${T:2:2}:${T:4:2}"
        ralph_log "auto-detected --since '$SINCE' from $LATEST"
      fi
    fi
  fi
  if [ -z "$SINCE" ]; then
    echo "could not auto-detect --since (no latest-ralph.log); pass --since manually" >&2
    exit 2
  fi
fi

[ -z "$SINCE" ] && { echo "--since (or --since-latest-run) is required" >&2; exit 2; }

# The PID keeps two runs in one second apart: an earlier run's audit must not
# pass for this one's.
TS="$(date +%Y%m%d-%H%M%S)-$$"
META_LOG="$LOG_DIR/ralph-meta-$TS.log"
AUDIT_MD="$LOG_DIR/ralph-meta-$TS.md"

# Find ralph log files since the cutoff. Bash 3.2 + BSD find on macOS lack
# `mapfile` and `find -newermt`, so we drive the filter through python3 (which
# we already require for the Stop-hook) and accumulate with while-read.
PATTERN_GLOB="ralph-*-*.log"
[ -n "$VARIANT" ] && PATTERN_GLOB="ralph-$VARIANT-*-*.log"

# Parse $SINCE to an epoch cutoff. Supports:
#   absolute: "YYYY-MM-DD [HH:MM[:SS]]"
#   relative: "N {seconds,minutes,hours,days,weeks} ago"
# (--since-latest-run already normalises to the absolute form upstream.)
# -I: without it, Python imports from the current directory, the project.
CUTOFF=$(python3 -I - "$SINCE" <<'PY'
import re, sys
from datetime import datetime, timedelta
spec = sys.argv[1].strip()
now = datetime.now()
m = re.match(r'^(\d+)\s+(second|minute|hour|day|week)s?\s+ago$', spec)
if m:
    n, unit = int(m.group(1)), m.group(2)
    delta = {'second': timedelta(seconds=n), 'minute': timedelta(minutes=n),
             'hour':   timedelta(hours=n),   'day':    timedelta(days=n),
             'week':   timedelta(weeks=n)}[unit]
    cutoff = now - delta
else:
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            cutoff = datetime.strptime(spec, fmt)
            break
        except ValueError:
            continue
    else:
        sys.exit(2)
print(int(cutoff.timestamp()))
PY
) || { echo "ralph-meta: could not parse --since '$SINCE' (expected 'YYYY-MM-DD [HH:MM[:SS]]' or 'N {minutes,hours,days,weeks} ago')" >&2; exit 2; }

RALPH_LOGS=()
while IFS= read -r f; do
  [ -n "$f" ] && RALPH_LOGS+=("$f")
done < <(
  for f in "$LOG_DIR"/$PATTERN_GLOB; do
    # stdout sidecars duplicate content already present in the stage log.
    [[ "$f" == *.stdout.log ]] && continue
    [ -f "$f" ] || continue
    # Audits are not ralph runs. A brief that reads itself while it is written can
    # grow until the disk is full: uutils tail follows its own output.
    # (No apostrophe in this block: bash 3.2 reads one as a quote inside a
    # process substitution, even in a comment.)
    [[ "${f##*/}" == ralph-meta-* ]] && continue
    # mtime in epoch seconds, portable across BSD (-f) and GNU (-c).
    # GNU stat -f can emit filesystem data before failing on %m. Discard
    # that output before trying the GNU file-mtime form.
    if ! mtime=$(stat -f %m "$f" 2>/dev/null); then
      mtime=$(stat -c %Y "$f" 2>/dev/null) || continue
    fi
    [ -n "$mtime" ] || continue
    [ "$mtime" -ge "$CUTOFF" ] && printf '%s\n' "$f"
  done | sort
)

# Find ralph commits in git history since the cutoff (uses cwd's repo). git's
# own --since parser is liberal enough to consume the same forms above.
# --base-ref scopes the walk to $BASE_REF..HEAD; without it, all ancestors of
# HEAD reachable within --since are considered (legacy behavior).
if [ -n "$BASE_REF" ]; then
  git rev-parse --verify "$BASE_REF" >/dev/null 2>&1 || {
    echo "ralph-meta: --base-ref does not resolve in cwd repo: $BASE_REF" >&2; exit 2;
  }
  GIT_RANGE_ARGS=( "$BASE_REF..HEAD" )
else
  GIT_RANGE_ARGS=()
fi
RALPH_COMMITS=()
# ${arr[@]+...}: bash 3.2 treats an empty array as unbound under set -u.
# %H: the auditor's lists are matched against these hashes. A git that fails is
# not "no commits": outside a repository there is nothing to audit.
COMMITS=$(git log --no-show-signature ${GIT_RANGE_ARGS[@]+"${GIT_RANGE_ARGS[@]}"} --since="$SINCE" --pretty=tformat:'%H %s' --grep='^ralph') \
  || { echo "ralph-meta: git log failed in $PWD; run this inside the repo to audit" >&2; exit 2; }
# --grep also matches a line of the body; only the subject makes a ralph commit.
# Split in memory: a pipe that ends early would leave commits out of the brief and
# out of the check on the answer alike.
rest="$COMMITS"$'\n'
while [ -n "$rest" ]; do
  line="${rest%%$'\n'*}"
  rest="${rest#*$'\n'}"
  case "${line#* }" in ralph*) RALPH_COMMITS+=("$line") ;; esac
done

ralph_log "scope: $TEAM, since=$SINCE, variant=${VARIANT:-any}, base-ref=${BASE_REF:-<none>}"
ralph_log "  ralph logs found: ${#RALPH_LOGS[@]}"
ralph_log "  ralph commits found: ${#RALPH_COMMITS[@]}"

# The brief holds data only. What to do with it is in lib/roles/auditor.md: the
# reviewer is told not to take instructions from <remote_context>.
print_brief() {
  echo "# Ralph audit brief"
  echo
  echo "Team: $TEAM"
  echo "Since: $SINCE"
  echo "Base-ref: ${BASE_REF:-<none>}"
  echo "Variant filter: ${VARIANT:-any}"
  echo
  echo "## Ralph commits in this window"
  if [ "${#RALPH_COMMITS[@]}" -eq 0 ]; then
    echo "(none)"
  else
    for c in "${RALPH_COMMITS[@]}"; do echo "- $c"; done
  fi
  echo
  echo "## Ralph log summaries (per-run)"
  if [ "${#RALPH_LOGS[@]}" -eq 0 ]; then
    echo "(no ralph logs found in $LOG_DIR since $SINCE)"
  else
    # RFC 0004 PR 3: prefer the typed sibling manifest. log scrape is the
    # legacy fallback and emits a deprecation marker so the auditor can see
    # which logs are still on the old contract.
    for l in "${RALPH_LOGS[@]}"; do
      echo
      echo "### $(basename "$l")"
      CAND_MANIFEST="${l%.log}.manifest.json"
      if [ -f "$CAND_MANIFEST" ] && command -v jq >/dev/null 2>&1; then
        jq -r '
          "- run_id:        " + .run_id,
          "- variant:       " + .variant,
          "- parent_run_id: " + (.parent_run_id // "null"),
          "- verdict:       " + (.verdict // "null"),
          "- roles:         " + (if (.roles | length) == 0 then "(none)" else (.roles | map(.name + "=" + .model) | join(", ")) end),
          "- started_at:    " + .started_at,
          "- ended_at:      " + (.ended_at // "<in-flight>")
        ' "$CAND_MANIFEST" || echo "(manifest could not be read: $CAND_MANIFEST)"
      else
        echo "(legacy: no manifest at $CAND_MANIFEST — falling back to log scrape)"
        head -30 "$l" 2>/dev/null
        echo "..."
        tail -20 "$l" 2>/dev/null
      fi
    done
  fi
}
# Built in memory, so that the one write tells whether the whole brief is there. In a
# subshell, here and for the audit: after a failed write Bash 3.2 prints the text again
# on whatever stdout is, and there that is still the file.
BRIEF=$(print_brief)
( printf '%s\n' "$BRIEF" ) > "$META_LOG" || { echo "ralph-meta: could not write the audit brief: $META_LOG" >&2; exit 2; }

ralph_log "audit brief written: $META_LOG"
ralph_log "calling ask-reviewer.sh ..."

# The brief goes as --with-context, a file the reviewer prompt inlines; inside
# the focus argument it grew with the run past Linux's 128 KiB argument cap (#102).
FOCUS="Audit the ralph run since $SINCE for team $TEAM. <remote_context> lists its commits and logs."

# audit_from_result — stdin: the review result (dev-trio lib/review-result.sh),
# then the hashes to account for as a JSON array. $1: the number of run logs.
# stdout: {body, retries} for an audit that can be used, else {bad: reason}.
# The reason never quotes the answer. The answer itself is parsed once, by
# dev-trio; this only checks what its three lists hold.
#   - Every list ends with `- END OF LIST`. That finds a missing or cut list,
#     wherever its section stands, which the parsed lists do not show.
#   - The lists hold the brief's commits, each in one list, and nothing else.
audit_from_result() {
  jq -cn --argjson logs "$1" '
    def items($name):
      map(sub("[ \t]+$"; ""))
      | if length > 0 and .[-1] == "- END OF LIST" then .[:-1]
        else error("the \($name) list is missing or cut short") end
      | map((select(test("[\r\n]") | not)
             | capture("^- (?<id>[0-9a-f]{40,64}|no-commit) (?<what>.*\\S.*) — (?<why>.*\\S.*)$")
             | .text = "\(.what) — \(.why)")
            // error("an item of the \($name) list does not have the required form"));
    def ids: map(.id) | unique;
    def section($title): "", "## \($title)", (if length == 0 then "- None." else .[] | "- \(.id) \(.text)" end);
    input as $result | input as $commits
    | try (
        if $result.status == "ok" and $result.profile == "default" then . else error("the review was not parsed") end
        | $result.findings
        | (.minor // [] | items("shipped")) as $shipped
        | (.blocker // [] | items("revert")) as $revert
        | (.major // [] | items("retry")) as $retry
        | (($revert | ids) + ($retry | ids | map(select(. != "no-commit"))) + ($shipped | ids)) as $seen
        | ($commits - $seen) as $missing
        | if ($missing | length) > 0 then error("commits in no list: \($missing | join(", "))")
          elif ($seen - $commits | length) > 0 then error("a list names a commit that is not in the brief")
          elif ($seen | length) != ($seen | unique | length) then error("a commit is in more than one list")
          elif $logs == 0 and any($retry[]; .id == "no-commit") then error("a retry without a commit, but there are no run logs")
          elif $result.verdict == "DISCUSS" then error("the reviewer could not judge every commit (DISCUSS)")
          elif $result.verdict != (if ($revert + $retry | length) == 0 then "SHIP" else "NEEDS-FIX" end)
            then error("the verdict contradicts the lists")
          else . end
        | {retries: [$retry[].text],
           body: ([("## Verdict", $result.verdict_line),
                   ($shipped | section("Shipped")),
                   ($revert | section("Revert")),
                   ($retry | section("Retry-with-context"))] | join("\n"))}
      ) catch {bad: .}'
}

# The reviewer's logs go under ralph's, as ralph-trio.sh puts them. In dev-trio's
# reviewer channel the dashboard would count each shipped commit as a finding.
CODEX_OUT="$LOG_DIR/ralph-meta-$TS-codex.log"
# CDPATH: with it, cd prints the directory it found for a relative one.
META_DIR=$(CDPATH='' cd -- "$LOG_DIR" && pwd) || { echo "ralph-meta: cannot use the log directory: $LOG_DIR" >&2; exit 2; }
RECEIPT=$(review_receipt_create "$META_DIR/receipt") || { echo "ralph-meta: could not create a review receipt in $LOG_DIR" >&2; exit 2; }
unset DEV_TRIO_REVIEW_PROFILE  # auditor.md uses the default verdicts
REVIEW_RC=0
AGENT_TEAM="$TEAM" DEV_TRIO_LOG_DIR="$META_DIR/meta" DEV_TRIO_REVIEW_RECEIPT="$RECEIPT" \
  REVIEWER_ROLE_FILE="$AUDITOR_ROLE" \
  "$ASK_REVIEWER" --with-context "$META_LOG" "$FOCUS" </dev/null >"$CODEX_OUT" 2>&1 || REVIEW_RC=$?
REVIEW_DATA=$(review_result_from_receipt "$RECEIPT" "$REVIEW_RC") || REVIEW_DATA=""
rm -f "$RECEIPT"

# Everything that is taken from the answer is read here, before the audit is
# published: after this, a failure can only be a write.
NO_AUDIT="" REVIEW_FINAL="" AUDIT_BODY="" RETRIES=""
if [ -z "$REVIEW_DATA" ]; then
  NO_AUDIT="ask-reviewer.sh ended with status $REVIEW_RC and no review result"
else
  REVIEW_FINAL=$(printf '%s\n' "$REVIEW_DATA" | jq -r .final_path) || REVIEW_FINAL=""
  if [ "$REVIEW_RC" -ne 0 ]; then
    NO_AUDIT="ask-reviewer.sh ended with status $REVIEW_RC"
  elif ! AUDIT_DATA=$({ printf '%s\n' "$REVIEW_DATA"
                        printf '%s\n' ${RALPH_COMMITS[@]+"${RALPH_COMMITS[@]}"} | jq -Rn '[inputs | select(. != "") | split(" ")[0]]'
                      } | audit_from_result "${#RALPH_LOGS[@]}") \
    || ! NO_AUDIT=$(printf '%s\n' "$AUDIT_DATA" | jq -r '.bad // ""') \
    || ! RETRIES=$(printf '%s\n' "$AUDIT_DATA" | jq -r '.retries // [] | .[]') \
    || ! AUDIT_BODY=$(printf '%s\n' "$AUDIT_DATA" | jq -r '.body // ""') \
    || [ -z "$NO_AUDIT$AUDIT_BODY" ]; then
    NO_AUDIT="the review result could not be checked"
  fi
fi

# publish_audit — write the audit beside its final name and rename it, so a file
# of that name is always a whole audit. mv would move into a directory there.
publish_audit() {
  local tmp
  tmp=$(mktemp "$LOG_DIR/.ralph-meta-audit.XXXXXX") || return 1
  if ( printf '# Ralph meta audit — %s @ %s\n\nSource: `%s`\nCodex output: `%s`\nask-reviewer final: `%s`\n\n---\n\n%s\n' \
       "$TEAM" "$TS" "$META_LOG" "$CODEX_OUT" "$REVIEW_FINAL" "$AUDIT_BODY" ) > "$tmp" \
     && [ ! -d "$AUDIT_MD" ] && mv -f "$tmp" "$AUDIT_MD" && [ -f "$AUDIT_MD" ]; then
    return 0
  fi
  rm -f "$tmp"
  return 1
}
[ -n "$NO_AUDIT" ] || publish_audit || NO_AUDIT="the audit file could not be written: $AUDIT_MD"

if [ -n "$NO_AUDIT" ]; then
  echo "no usable audit: $NO_AUDIT" >&2
  [ -z "$REWRITE_BACKLOG" ] || echo "backlog:  not touched: $REWRITE_BACKLOG" >&2
  echo "reviewer: $CODEX_OUT" >&2
  [ -z "$REVIEW_FINAL" ] || echo "final:    $REVIEW_FINAL" >&2
  echo "summary:  $META_LOG" >&2
  exit 4
fi
ralph_log "audit MD: $AUDIT_MD"

# Optional: rewrite backlog
BACKLOG_FAILED=0
if [ -n "$REWRITE_BACKLOG" ]; then
  if [ ! -f "$REWRITE_BACKLOG" ]; then
    echo "warning: --rewrite-backlog target does not exist: $REWRITE_BACKLOG" >&2
    BACKLOG_FAILED=1
  elif [ -z "$RETRIES" ]; then
    ralph_log "no retry-with-context items in the audit"
  else
    ralph_log "appending retry items to $REWRITE_BACKLOG"
    if ! printf '\n## meta-audit retries (added %s by ralph-meta)\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$REWRITE_BACKLOG"; then
      ralph_log "  failed to write the section header"
      BACKLOG_FAILED=1
    fi
    # Count each item as it is written: RETRIES is model-written text, which
    # echo can cut short (xpg_echo stops at `\c`). Split it without a
    # here-string, whose temp file can fail and end the loop early.
    appended=0 failed=0
    rest="$RETRIES"$'\n'
    while [ -n "$rest" ]; do
      line="${rest%%$'\n'*}"
      rest="${rest#*$'\n'}"
      if append_to_backlog "$REWRITE_BACKLOG" "$line"; then
        appended=$((appended + 1))
      else
        failed=$((failed + 1))
      fi
    done
    ralph_log "  appended $appended items"
    if [ "$failed" -ne 0 ]; then
      ralph_log "  failed to append $failed items"
      BACKLOG_FAILED=1
    fi
  fi
fi

echo "audit:    $AUDIT_MD" >&2
echo "summary:  $META_LOG" >&2
RC=$?
[ "$BACKLOG_FAILED" -eq 0 ] || RC=3
exit "$RC"
