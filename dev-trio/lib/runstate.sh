#!/usr/bin/env bash
# runstate.sh — per-invocation run metadata for the dev-trio dashboard.
#
# The dashboard used to re-derive the model, the start time, the focus/query and
# the completion state by parsing the run log's `=== ... ===` framing. That
# framing is interleaved with untrusted text (a focus is written to the log
# *before* the wrapper's own `=== MODEL: ... ===` line), so any of those values
# could be forged by the text being reviewed. This lib publishes them instead,
# as a structured artifact the wrappers own.
#
# One file per invocation, beside the log: <log-without-.log>.run.json.
#
# Schema (schema_version=1):
#   {
#     schema_version: 1,
#     channel,          # log stream: "researcher" | "reviewer". NEVER a model
#                       # id: any CLI can fill any role via the registry, so
#                       # the channel names the log family only. Documents
#                       # written before the role names carry "agy" | "codex"
#                       # and are rejected by runstate_read.
#     wrapper,          # ask-researcher.sh | ask-reviewer.sh
#     variant,          # dev-trio-research | dev-trio-review
#     team,             # namespace dir the artifacts live in
#     run_stem,         # "reviewer-20260919-122406-48531"
#     started_at,       # ISO-8601 with offset
#     started_display,  # the TS stem, what the dashboard has always shown
#     pid,              # diagnostic only — no consumer may derive state from it
#     role,             # resolved role: researcher | reviewer
#     model,            # resolved model id from the registry
#     pm_host,          # claude | codex
#     nested,           # true when dispatched under MANIFEST_PARENT_TMP
#     independence: { basis, model_family, independent },
#                       # review runs only: whether the reviewer's CLI is
#                       # another one than the PM host (dev_trio_independence
#                       # in lib/host.sh works it out). basis is "pm-host";
#                       # model_family is a string or null; independent is
#                       # true, false, or null when the family is. Documents
#                       # written before this field existed, and research
#                       # runs, have no independence key: that is "not
#                       # recorded", which is not the same as null.
#     log_path,         # absolute
#     final_path,       # absolute, or null
#     final_source,     # "native" | "stdout" | "none"
#     result_path,      # absolute *.review.json, or null (research has none)
#     inputs: [ { kind, value?, path?, bytes?, sha256? } ],
#                       # bytes + sha256 (from inputdigest=) stand in for a
#                       # text too large to keep here, e.g. a research context
#     completion: null | { ended_at, exit_code, verdict, reason, timing }
#                       # reason: ok | failed | aborted | result-write-failed
#                       #       | final-write-failed
#                       # timing: { pre_model_s, model_s, post_model_s }, whole
#                       # seconds or null, set from the marks that existed when
#                       # the completion was published:
#                       #   no model start mark  -> all three null
#                       #   start mark only      -> pre_model_s, model_s (up to
#                       #                           publication), post null
#                       #   start and end marks  -> all three
#                       # Each value is null as well when one of its two clock
#                       # readings (`date +%s`) failed; the others still count.
#                       # The clock is the wall clock: a negative value (the
#                       # system clock stepped back) is null.
#                       # pre_model_s runs from the wrapper's first line to the
#                       # model start mark, so it covers argument parsing, the
#                       # snapshot and the prompt. started_at falls inside it,
#                       # stamped once the prompt is built: the setup before
#                       # that is in pre_model_s, not after started_at.
#                       # model_s is the wrapper's one registry call: registry_run
#                       # for a review, registry_run_answer for research, which
#                       # also covers its temp file, `tee` and answer check.
#                       # Documents written before this field existed have no timing key.
#   }
#
# Public API:
#   runstate_begin    <log_path> key=value ...
#   runstate_complete <log_path> exit_code=<n> [verdict=<v>] [reason=<r>]
#                     [pre_model_s=<n>] [model_s=<n>] [post_model_s=<n>]
#   runstate_published <log_path>     # rc=0 iff completion is already published
#   runstate_read     <run_json_path> # validating reader; prints the document
#   runstate_path     <log_path>      # echo the sidecar path
#
# Why not the RFC 0004 manifest: it is published only at manifest_finalize, so a
# live run has none; nested dispatches emit none by contract; it carries no exit
# code; and a research run has no *.review.json. This file is the live artifact
# and IS emitted for nested runs. The manifest stays the archival record.
#
# Best-effort contract: this is a UI artifact. Every write failure warns on
# stderr and returns nonzero, and callers are expected to ignore that rc — a
# dashboard sidecar must never change a wrapper's exit code or abort a review.
# That is the opposite of *.review.json, whose I/O failures are fatal.
#
# Mode 0600 keeps other users out. It does not defend against a same-user
# process that can rewrite these artifacts; nothing here authenticates a writer.
#
# Requires Bash 3.2, POSIX awk/sed and jq 1.6+.

if ! command -v jq >/dev/null 2>&1; then
  echo "runstate.sh: jq not found in PATH — required for run metadata" >&2
  return 1 2>/dev/null || exit 1
fi

RUNSTATE_SCHEMA_VERSION=1
# The temporary _runstate_publish is writing, empty otherwise. With
# run_cleanup (run-lifecycle.sh) installed as the EXIT trap, a temporary that
# a trapped signal leaves between mktemp and the rename of a wrapper's publish
# is still named here, and the trap removes it, best-effort (#427); a signal
# during the trap's own publish is not covered. Emptied here because the
# cleanup must never remove a path the environment brought in.
RUNSTATE_TMP=""

_runstate_now_iso() {
  # ISO-8601 with timezone, portable across BSD (macOS) and GNU date.
  date +%Y-%m-%dT%H:%M:%S%z | sed -E 's/([+-][0-9]{2})([0-9]{2})$/\1:\2/'
}

# runstate_path <log_path> — the sidecar path for a run log.
runstate_path() {
  local log_path="$1" dir base
  dir=$(dirname "$log_path")
  base=$(basename "$log_path")
  printf '%s/%s.run.json' "$dir" "${base%.log}"
}

# _runstate_publish <dst> <json> — atomic write, mode 0600. The temporary is
# named straight in RUNSTATE_TMP, never through a local first: a trapped
# signal handled after mktemp returns then finds it there (#427).
_runstate_publish() {
  local dst="$1" json="$2"
  RUNSTATE_TMP=$(mktemp "$dst.tmp.XXXXXX") || {
    RUNSTATE_TMP=""
    echo "runstate: cannot create a temporary file next to $dst" >&2
    return 1
  }
  chmod 600 "$RUNSTATE_TMP" 2>/dev/null || true
  if ! printf '%s\n' "$json" > "$RUNSTATE_TMP"; then
    rm -f "$RUNSTATE_TMP"
    echo "runstate: cannot write $RUNSTATE_TMP" >&2
    RUNSTATE_TMP=""
    return 1
  fi
  # Reject directories (including symlinks to them); the check is best-effort
  # against a concurrent replacement before mv.
  if [ -d "$dst" ] || ! mv "$RUNSTATE_TMP" "$dst"; then
    rm -f "$RUNSTATE_TMP"
    RUNSTATE_TMP=""
    echo "runstate: cannot publish $dst" >&2
    return 1
  fi
  RUNSTATE_TMP=""
}

# _runstate_sha256 <string> — sha256 of the literal string, no newline added.
# Fails rather than printing a bad digest, with or without the caller's pipefail.
_runstate_sha256() {
  local out
  if command -v sha256sum >/dev/null 2>&1; then
    out=$(printf '%s' "$1" | sha256sum) || return 1
  else
    out=$(printf '%s' "$1" | shasum -a 256) || return 1
  fi
  out="${out%% *}"
  [ "${#out}" -eq 64 ] || return 1
  printf '%s\n' "$out"
}

# _runstate_bytes <string> — its length in bytes, not characters.
_runstate_bytes() {
  local LC_ALL=C
  printf '%s\n' "${#1}"
}

# _runstate_input <key> <kind> <text> — one inputs[] element as compact JSON.
# Text reaches jq on stdin, never as an argument: a research context can exceed
# Linux's 128 KiB per-argument limit (#118). The here-string appends exactly
# one newline, which the filter drops.
_runstate_input() {
  local key="$1" kind="$2" text="$3" bytes sha
  case "$key" in
    input)
      jq -nc --arg kind "$kind" --rawfile raw /dev/stdin \
        '{kind: $kind, value: $raw[:-1]}' <<<"$text"
      ;;
    inputpath)
      jq -nc --arg kind "$kind" --arg path "$text" '{kind: $kind, path: $path}'
      ;;
    inputdigest)
      bytes=$(_runstate_bytes "$text") || return 1
      sha=$(_runstate_sha256 "$text") || return 1
      jq -nc --arg kind "$kind" --argjson bytes "$bytes" --arg sha256 "$sha" \
        '{kind: $kind, bytes: $bytes, sha256: $sha256}'
      ;;
  esac
}

# What independence=<json> must be: one document, an object with exactly these
# three members, and a family and a verdict that are both null or both set.
# Slurped, so a second document after a valid one is refused, as in
# runstate_read. The stored object is rebuilt from the checked members.
_RUNSTATE_INDEPENDENCE_FILTER='
    select(length == 1)
    | .[0]
    | select(type == "object")
    | select(keys == ["basis", "independent", "model_family"])
    | select(.basis == "pm-host")
    | select(.model_family == null or ((.model_family | type) == "string" and .model_family != ""))
    | select(.independent == null or (.independent | type) == "boolean")
    | select((.model_family == null) == (.independent == null))
    | {basis, model_family, independent}
  '

# runstate_begin <log_path> key=value ...
#   Recognised keys: channel wrapper variant team run_stem started_display pid
#                    role model pm_host nested log_path final_path final_source
#                    result_path independence
#   independence=<json> is the one line dev_trio_independence prints. Without
#   it the document has no independence key; a value of another shape is
#   refused with rc 2.
#   Inputs are passed as repeated input=<kind>:<value> / inputpath=<kind>:<path>
#   so a caller can record the focus/query text and referenced files, or as
#   inputdigest=<kind>:<text> to record only the text's byte count and sha256
#   (the bytes the caller holds, e.g. a context before it goes into a prompt).
runstate_begin() {
  local log_path="${1:-}"
  shift || true
  if [ -z "$log_path" ]; then
    echo "runstate_begin: usage: runstate_begin <log_path> key=value ..." >&2
    return 2
  fi
  local channel="" wrapper="" variant="" team="" run_stem="" started_display=""
  local pid="" role="" model="" pm_host="" nested="false"
  local final_path="" final_source="none" result_path=""
  # A readonly variable of the caller's with either name fails the declaration.
  # Unguarded, its value would be recorded, or the assignment below would end
  # the wrapper.
  local independence="" has_independence=0 || return 1
  local inputs_lines="" element
  local arg k v kind rest
  for arg in "$@"; do
    k="${arg%%=*}"
    v="${arg#*=}"
    case "$k" in
      channel)         channel="$v" ;;
      wrapper)         wrapper="$v" ;;
      variant)         variant="$v" ;;
      team)            team="$v" ;;
      run_stem)        run_stem="$v" ;;
      started_display) started_display="$v" ;;
      pid)             pid="$v" ;;
      role)            role="$v" ;;
      model)           model="$v" ;;
      pm_host)         pm_host="$v" ;;
      nested)          nested="$v" ;;
      final_path)      final_path="$v" ;;
      final_source)    final_source="$v" ;;
      result_path)     result_path="$v" ;;
      independence)    independence="$v"; has_independence=1 ;;
      input|inputpath|inputdigest)
        kind="${v%%:*}"
        rest="${v#*:}"
        element=$(_runstate_input "$k" "$kind" "$rest") || return 1
        inputs_lines="$inputs_lines$element
"
        ;;
      *) echo "runstate_begin: unknown key '$k'" >&2; return 2 ;;
    esac
  done
  if [ "$has_independence" = 1 ]; then
    independence=$(jq -sc "$_RUNSTATE_INDEPENDENCE_FILTER" 2>/dev/null <<<"$independence") \
      && [ -n "$independence" ] || {
      echo "runstate_begin: independence must be the object dev_trio_independence prints" >&2
      return 2
    }
  fi
  local doc
  # The elements are slurped from stdin into the inputs array, so no input
  # travels as an argument here either (#118). The independence object, when
  # there is one, follows them as the last document.
  doc=$(printf '%s%s' "$inputs_lines" "$independence" | jq -s \
    --arg has_independence "$has_independence" \
    --argjson schema_version "$RUNSTATE_SCHEMA_VERSION" \
    --arg channel "$channel" \
    --arg wrapper "$wrapper" \
    --arg variant "$variant" \
    --arg team "$team" \
    --arg run_stem "$run_stem" \
    --arg started_at "$(_runstate_now_iso)" \
    --arg started_display "$started_display" \
    --arg pid "$pid" \
    --arg role "$role" \
    --arg model "$model" \
    --arg pm_host "$pm_host" \
    --arg nested "$nested" \
    --arg log_path "$log_path" \
    --arg final_path "$final_path" \
    --arg final_source "$final_source" \
    --arg result_path "$result_path" \
    '( if $has_independence == "1" then {inputs: .[:-1], independence: .[-1]}
       else {inputs: .} end ) as $in
     | {
       schema_version: $schema_version,
       channel: $channel,
       wrapper: $wrapper,
       variant: $variant,
       team: $team,
       run_stem: $run_stem,
       started_at: $started_at,
       started_display: $started_display,
       pid: ( if $pid == "" then null else ($pid | tonumber) end ),
       role: $role,
       model: $model,
       pm_host: $pm_host,
       nested: ( $nested == "true" )
     }
     + ( if $has_independence == "1" then {independence: $in.independence} else {} end )
     + {
       log_path: $log_path,
       final_path:  ( if $final_path  == "" then null else $final_path  end ),
       final_source: $final_source,
       result_path: ( if $result_path == "" then null else $result_path end ),
       inputs: $in.inputs,
       completion: null
     }') || {
    echo "runstate_begin: could not build run metadata for $log_path" >&2
    return 1
  }
  _runstate_publish "$(runstate_path "$log_path")" "$doc"
}

# runstate_published <log_path> — rc=0 iff a completion is already published.
# The EXIT-trap backstop uses this so it cannot overwrite a real completion.
runstate_published() {
  local dst
  dst=$(runstate_path "$1")
  [ -f "$dst" ] || return 1
  [ "$(jq -r 'if (.completion // null) == null then "no" else "yes" end' "$dst" 2>/dev/null)" = "yes" ]
}

# runstate_complete <log_path> exit_code=<n> [verdict=<v>] [reason=<r>]
#                   [pre_model_s=<n>] [model_s=<n>] [post_model_s=<n>]
#   Rewrites the same file atomically — no second .done sidecar. Idempotent.
#   The three timing values are optional and never fatal: one that is absent or
#   is not a non-negative integer is published as null, so a timing problem
#   cannot cost the dashboard the completion itself.
runstate_complete() {
  local log_path="${1:-}"
  shift || true
  if [ -z "$log_path" ]; then
    echo "runstate_complete: usage: runstate_complete <log_path> exit_code=<n> ..." >&2
    return 2
  fi
  local exit_code="" verdict="" reason="ok"
  local pre_model_s="" model_s="" post_model_s=""
  local arg k v
  for arg in "$@"; do
    k="${arg%%=*}"
    v="${arg#*=}"
    case "$k" in
      exit_code) exit_code="$v" ;;
      verdict)   verdict="$v" ;;
      reason)    reason="$v" ;;
      pre_model_s)  pre_model_s="$v" ;;
      model_s)      model_s="$v" ;;
      post_model_s) post_model_s="$v" ;;
      *) echo "runstate_complete: unknown key '$k'" >&2; return 2 ;;
    esac
  done
  case "$exit_code" in
    ''|*[!0-9]*) echo "runstate_complete: exit_code must be a non-negative integer: '$exit_code'" >&2; return 2 ;;
  esac
  local dst
  dst=$(runstate_path "$log_path")
  if runstate_published "$log_path"; then
    return 0
  fi
  if [ ! -f "$dst" ]; then
    echo "runstate_complete: no run metadata at $dst — nothing to complete" >&2
    return 1
  fi
  local doc
  doc=$(jq \
    --argjson exit_code "$exit_code" \
    --arg ended_at "$(_runstate_now_iso)" \
    --arg verdict "$verdict" \
    --arg reason "$reason" \
    --arg pre_model_s "$pre_model_s" \
    --arg model_s "$model_s" \
    --arg post_model_s "$post_model_s" \
    'def seconds: if test("\\A[0-9]+\\z") then tonumber else null end;
     .completion = {
       ended_at: $ended_at,
       exit_code: $exit_code,
       verdict: ( if $verdict == "" then null else $verdict end ),
       reason: $reason,
       timing: {
         pre_model_s: ($pre_model_s | seconds),
         model_s: ($model_s | seconds),
         post_model_s: ($post_model_s | seconds)
       }
     }' "$dst" 2>/dev/null) || {
    echo "runstate_complete: could not update $dst" >&2
    return 1
  }
  _runstate_publish "$dst" "$doc"
}

# runstate_read <run_json_path>
#   Print the document iff it satisfies the schema, else print nothing and
#   return nonzero. A caller MUST treat a nonzero rc as "metadata unavailable"
#   and never fall back to parsing the log for the same values.
#
#   A caller that has to bound what it loads passes the path of its own bounded
#   copy, so the checks below run over exactly the bytes it accepted.
# Slurped so the whole document is one value: a second document appended after
# a valid one must not be readable as "the first one".
_RUNSTATE_READ_FILTER='
    select(length == 1)
    | .[0]
    | select(type == "object")
    | select(.schema_version == 1)
    | select((.channel | type) == "string" and (.channel == "researcher" or .channel == "reviewer"))
    | select((.wrapper | type) == "string")
    | select((.team    | type) == "string")
    | select((.run_stem | type) == "string")
    | select((.started_display | type) == "string")
    | select((.role  | type) == "string")
    | select((.model | type) == "string")
    | select((.nested | type) == "boolean")
    | select((.log_path | type) == "string" and (.log_path | startswith("/")))
    | select(.final_path  == null or ((.final_path  | type) == "string" and (.final_path  | startswith("/"))))
    | select(.result_path == null or ((.result_path | type) == "string" and (.result_path | startswith("/"))))
    | select((.final_source | type) == "string")
    | select((.started_at | type) == "string")
    | select(.pid == null or (.pid | type) == "number")
    | select((.pm_host | type) == "string")
    | select((.variant | type) == "string")
    # Every element the dashboard may render must already be the right shape:
    # a frame is built from this document without re-checking it field by field.
    | select((.inputs | type) == "array")
    | select(.inputs | all(
        type == "object"
        and (.kind | type) == "string"
        and (if has("value") then (.value | type) == "string" else true end)
        and (if has("path")  then (.path  | type) == "string" else true end)
        and (if has("bytes") then
               (.bytes | type) == "number" and .bytes >= 0 and (.bytes | floor) == .bytes
             else true end)
        and (if has("sha256") then
               (.sha256 | type) == "string" and (.sha256 | length) == 64
               and (.sha256 | explode | all((. >= 48 and . <= 57) or (. >= 97 and . <= 102)))
             else true end)
      ))
    | select(has("completion"))
    | select(
        .completion == null
        or (
          (.completion | type) == "object"
          and (.completion.exit_code | type) == "number"
          and (.completion.exit_code | floor) == .completion.exit_code
          and (.completion.ended_at | type) == "string"
          and (.completion.reason | type) == "string"
          and (.completion.verdict == null or (.completion.verdict | type) == "string")
        )
      )
  '

runstate_read() {
  local src="${1:-}"
  [ -n "$src" ] && [ -f "$src" ] && [ -r "$src" ] || return 1
  jq -sce "$_RUNSTATE_READ_FILTER" "$src" 2>/dev/null
}
