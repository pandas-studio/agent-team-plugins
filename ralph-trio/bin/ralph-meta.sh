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
#   0  reached the end, and no requested backlog update failed; also --help.
#      Without --rewrite-backlog this does not say that the reviewer answered.
#   1  the last line could not be printed (stderr closed), and not 3
#   2  usage or setup error; no audit was made
#   3  reached the end, but --rewrite-backlog failed: PATH is not an existing
#      regular file, there was no review text, the review or its retry items
#      could not be read, or a write to PATH failed. Some items may have been
#      written.
#
# Prerequisites: dev-trio plugin (ask-reviewer.sh via DEV_TRIO_BIN, PATH or `claude plugin list`).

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

usage() { sed -n '2,32p' "$0" >&2; }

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

TS=$(date +%Y%m%d-%H%M%S)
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
CUTOFF=$(python3 - "$SINCE" <<'PY'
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
    # An earlier run in the same second left a brief under the same name.
    # Reading it while writing it can grow it until the disk is full: uutils
    # tail follows its own output. (No apostrophe in this block: bash 3.2 reads
    # one as a quote inside a process substitution, even in a comment.)
    [ "$f" != "$META_LOG" ] || continue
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
# ${arr[@]+...}: bash 3.2 treats an empty array as unbound under set -u, which
# would kill git log inside the process substitution and report 0 commits.
# tformat (not format) terminates the last line too; `read` drops an
# unterminated final line, which lost the newest commit.
while IFS= read -r line; do
  [ -n "$line" ] && RALPH_COMMITS+=("$line")
done < <(git log ${GIT_RANGE_ARGS[@]+"${GIT_RANGE_ARGS[@]}"} --since="$SINCE" --pretty=tformat:'%h %s' --grep='^ralph' 2>/dev/null)

ralph_log "scope: $TEAM, since=$SINCE, variant=${VARIANT:-any}, base-ref=${BASE_REF:-<none>}"
ralph_log "  ralph logs found: ${#RALPH_LOGS[@]}"
ralph_log "  ralph commits found: ${#RALPH_COMMITS[@]}"

# Build a focus brief for codex
{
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
        ' "$CAND_MANIFEST"
      else
        echo "(legacy: no manifest at $CAND_MANIFEST — falling back to log scrape)"
        head -30 "$l" 2>/dev/null
        echo "..."
        tail -20 "$l" 2>/dev/null
      fi
    done
  fi
  echo
  echo "## Your task (Codex)"
  echo
  echo "Review the ralph commits above. For each commit decide:"
  echo "1. **shipped** — looks correct, keep as-is"
  echo "2. **revert** — should be reverted (state which one and why)"
  echo "3. **retry-with-context** — task was attempted but incomplete or poorly done; suggest"
  echo "   what additional context the next ralph attempt should have"
  echo
  echo "Output format (Markdown):"
  echo
  echo '```'
  echo "## Verdict"
  echo "<one-line summary>"
  echo
  echo "## Shipped"
  echo "- <commit-hash> <subject> — <one-line why>"
  echo
  echo "## Revert"
  echo "- <commit-hash> <subject> — <reason>"
  echo
  echo "## Retry-with-context"
  echo "- <task description> — <what context to add for retry>"
  echo '```'
} > "$META_LOG"

ralph_log "audit brief written: $META_LOG"
ralph_log "calling ask-reviewer.sh ..."

# The brief goes as --with-context, a file the reviewer prompt inlines; inside
# the focus argument it grew with the run past Linux's 128 KiB argument cap (#102).
FOCUS="Audit ralph run since $SINCE for team $TEAM. Read the brief in <remote_context>. Inspect the actual commits via git show, then categorize each into shipped / revert / retry-with-context per the format in the brief."

# read_artifact_paths <stderr file>: set DEV_CODEX_LOG and DEV_CODEX_FINAL from
# the last `(log: <stem>.log, final: <stem>.final.md, result: <stem>.review.json,
# rc=<n>)` line, or leave both empty. An interrupted run's line has no `result:`.
# A path may hold any character the line is written with, so the line is rebuilt
# from the stem and compared whole: a path cut short could name another file.
# Known limit: a directory with `.log, final: ` in its name is refused.
read_artifact_paths() {
  local LC_ALL=C line paths="" stem
  DEV_CODEX_LOG="" DEV_CODEX_FINAL=""
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in '(log: '*', rc='*')') paths="$line" ;; esac
  done < "$1"
  paths="${paths#(log: }"
  paths="${paths%, rc=*}"
  stem="${paths%%.log, final: *}"
  [ "$paths" = "$stem.log, final: $stem.final.md" ] \
    || [ "$paths" = "$stem.log, final: $stem.final.md, result: $stem.review.json" ] \
    || return 0
  DEV_CODEX_LOG="$stem.log" DEV_CODEX_FINAL="$stem.final.md"
}

CODEX_OUT="$LOG_DIR/ralph-meta-$TS-codex.log"
# ask-reviewer.sh writes the authoritative final review verbatim to a
# reviewer-<ts>.final.md (via `--output-last-message`) and the full streamed
# transcript — bracketed by `=== RESPONSE ===` / `=== END (rc=N) ===` markers —
# to reviewer-<ts>.log, both under the dev-trio plugin's workspace log dir (e.g.
# $PWD/.dev-trio/log/<team>/). Neither lands on stdout, so we capture ask-reviewer's
# stderr and read the paths from the closing line it prints there
# (read_artifact_paths). Prefer the .final.md (clean, and empty when codex died
# before emitting its review — which is exactly when the streamed transcript
# degrades into the echoed role prompt); fall back to the === RESPONSE ===
# section of the log.
CODEX_STDERR=$(mktemp -t ralph-meta-stderr.XXXXXX)
( AGENT_TEAM="$TEAM" "$ASK_REVIEWER" --with-context "$META_LOG" "$FOCUS" </dev/null 2>"$CODEX_STDERR" ) | tee "$CODEX_OUT" >/dev/null || true
cat "$CODEX_STDERR" >> "$CODEX_OUT"
read_artifact_paths "$CODEX_STDERR"
rm -f "$CODEX_STDERR"

RESPONSE_BODY=""
REVIEW_READ_FAILED=0
# LC_ALL=C here and on the retry items below: text is read as bytes, so a byte
# that is not UTF-8 cannot fail awk (#480).
if [ -n "$DEV_CODEX_FINAL" ] && [ -s "$DEV_CODEX_FINAL" ]; then
  RESPONSE_BODY=$(cat "$DEV_CODEX_FINAL") || REVIEW_READ_FAILED=1
elif [ -n "$DEV_CODEX_LOG" ] && [ -f "$DEV_CODEX_LOG" ]; then
  RESPONSE_BODY=$(LC_ALL=C awk '/^=== RESPONSE ===/{flag=1; next} /^=== END/{flag=0} flag' "$DEV_CODEX_LOG" 2>/dev/null) || REVIEW_READ_FAILED=1
fi

{
  echo "# Ralph meta audit — $TEAM @ $TS"
  echo
  echo "Source: \`$META_LOG\`"
  echo "Codex output: \`$CODEX_OUT\`"
  if [ -n "$DEV_CODEX_LOG" ]; then
    echo "ask-reviewer log: \`$DEV_CODEX_LOG\`"
  fi
  if [ -n "$DEV_CODEX_FINAL" ] && [ -s "$DEV_CODEX_FINAL" ]; then
    echo "ask-reviewer final: \`$DEV_CODEX_FINAL\`"
  fi
  echo
  echo "---"
  echo
  if [ -n "$RESPONSE_BODY" ]; then
    printf '%s\n' "$RESPONSE_BODY"
  else
    echo "_(no response body extracted — could not locate ask-reviewer.sh's log file. Inspect \`$CODEX_OUT\` for raw output.)_"
  fi
} > "$AUDIT_MD"

ralph_log "audit MD: $AUDIT_MD"

# Optional: rewrite backlog
BACKLOG_FAILED=0
if [ -n "$REWRITE_BACKLOG" ]; then
  if [ ! -f "$REWRITE_BACKLOG" ]; then
    echo "warning: --rewrite-backlog target does not exist: $REWRITE_BACKLOG" >&2
    BACKLOG_FAILED=1
  elif [ "$REVIEW_READ_FAILED" -ne 0 ] || [ -z "$RESPONSE_BODY" ]; then
    # Without the whole review, "no retry items" is not known. An empty body
    # covers every cause: no answer, or an answer this script did not find.
    ralph_log "no complete review to read; no retry items appended"
    BACKLOG_FAILED=1
  else
    ralph_log "appending retry items to $REWRITE_BACKLOG"
    # Pull the "## Retry-with-context" items from the review in memory: the
    # audit file may be truncated, and awk reads a path like `a=b/x` as an
    # assignment.
    if ! RETRIES=$(printf '%s\n' "$RESPONSE_BODY" \
      | LC_ALL=C awk '/^## Retry-with-context/{flag=1; next} /^## /{flag=0} flag && /^- /'); then
      ralph_log "  failed to extract the retry items"
      BACKLOG_FAILED=1
    elif [ -z "$RETRIES" ]; then
      ralph_log "  no retry-with-context items found in audit"
    else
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
        text="${line#- }"
        if append_to_backlog "$REWRITE_BACKLOG" "$text"; then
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
fi

echo "audit:    $AUDIT_MD" >&2
echo "summary:  $META_LOG" >&2
RC=$?
[ "$BACKLOG_FAILED" -eq 0 ] || RC=3
exit "$RC"
