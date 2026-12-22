#!/usr/bin/env bash
# agy-denial.sh — name what headless agy denied (#103).
#
# agy's print mode cannot prompt, so a tool call that no allow-rule covers is
# auto-denied. When that leaves the run with nothing to say, agy exits 0 and
# prints one notice on stderr ("jetski: no output produced — a tool required
# the "command" permission …") that names the permission kind but not the
# target. The target is in agy's own conversation record:
#
#   <agy-home>/brain/<conversation-id>/.system_generated/logs/transcript_full.jsonl
#
# one JSON object per line; a denial is {"status":"ERROR","error":"permission
# check failed for <kind> \"<target>\": …"} with the target quoted Go-style.
# The conversation id is read from the CLI log a wrapper pinned with
# --log-file (message "Created conversation <id> …").
#
# That log is glog's: each line is "<level><mmdd> <time> <thread> <file>.go:
# <line>] <message>". A line is read only as such an event, the header at the
# start of the line and the message right after it. The log also holds text
# agy did not write as an event — an allow rule is printed in full — and a
# phrase found anywhere in a line would let that text stand in for one.
#
# Everything here is best-effort diagnosis: missing or partly written files
# yield fewer lines, never an error, and callers must not let it change a
# run's outcome. The CLI log also carries the user's full allow list, so
# nothing here copies or prints it. Requires jq; Bash 3.2.

_AGY_DENIAL_UUID_RE='^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
_AGY_DENIAL_NOTICE='jetski: no output produced'
# The header as an ERE without backslashes, so `awk -v` passes it unchanged.
# Field widths vary (the thread id is padded); a format this does not match
# yields no event, which reads as "target unknown", never as a wrong target.
_AGY_DENIAL_LOG_PREFIX='^[IWEF][0-9]+ [0-9:.]+ +[0-9]+ [^][:space:]]+[.]go:[0-9]+[]] '

# agy_denial_conversations CLI_LOG — each well-formed conversation id the log
# records, in order. Anything else on such a line (a path, "../x", or trailing
# fields such as "(backend=...)") is dropped before it can become part of a path.
agy_denial_conversations() {
  [ -f "$1" ] && [ -r "$1" ] || return 0
  awk -v pre="$_AGY_DENIAL_LOG_PREFIX" '
    match($0, pre) {
      msg = substr($0, RLENGTH + 1)
      if (msg ~ /^Created conversation [^[:space:]]/) { split(msg, field, /[[:space:]]+/); print field[3] }
    }
  ' "$1" 2>/dev/null \
    | grep -E "$_AGY_DENIAL_UUID_RE" 2>/dev/null \
    | awk '!seen[$0]++' || true
  return 0
}

# _agy_denial_steps CLI_LOG CONVERSATION_ID — JSON array of step numbers the
# CLI log recorded as unapproved tool confirmations for CONVERSATION_ID.
# agy 1.4+ print-mode soft-denials close the stream before writing a step N
# {"status":"ERROR"} entry to transcript_full.jsonl, leaving only the preceding
# PLANNER_RESPONSE and the CLI log's confirmation lines. The denied call is
# then that response's tool call number N - <its step> - 1: each call of a
# parallel batch takes the next step (agy 1.5.9: equal to the ERROR row's
# target in the 4 of 7 read_file denials that had one). agy_denial_targets
# names a run_command by its CommandLine and a read_file by its Path; no
# other tool's call has been recorded to take the argument from. A log
# with no "Tool confirmation" line and one conversation falls back to its
# "soft-denying" lines, whatever one-word tool kind they name.
_agy_denial_steps() {
  [ -f "$1" ] && [ -r "$1" ] || { printf '[]\n'; return 0; }
  awk -v id="$2" -v conv_count="${3:-1}" -v pre="$_AGY_DENIAL_LOG_PREFIX" '
    !match($0, pre) { next }
    { msg = substr($0, RLENGTH + 1) }
    match(msg, /^Tool confirmation for conversation [0-9a-f-]+ step [0-9]+ .*approved=false/) {
      has_conv = 1
      s = substr(msg, RSTART, RLENGTH)
      sub(/^Tool confirmation for conversation /, "", s)
      cid = s; sub(/ step .*$/, "", cid)
      st = s; sub(/^[^ ]+ step /, "", st); sub(/[^0-9].*$/, "", st)
      if (cid == id && st ~ /^[0-9]+$/) conv_steps[++nc] = st + 0
      next
    }
    match(msg, /^Print mode: soft-denying tool confirmation "[A-Za-z]+" at step [0-9]+/) {
      s = substr(msg, RSTART, RLENGTH)
      sub(/^.* at step /, "", s)
      if (s ~ /^[0-9]+$/) soft_steps[++ns] = s + 0
    }
    END {
      printf "["
      use_soft = (!has_conv && conv_count == 1)
      n = has_conv ? nc : (use_soft ? ns : 0)
      for (i = 1; i <= n; i++) {
        v = has_conv ? conv_steps[i] : soft_steps[i]
        printf "%s%d", (i > 1 ? "," : ""), v
      }
      printf "]\n"
    }
  ' "$1" 2>/dev/null || printf '[]\n'
}

# agy_denial_targets AGY_HOME CLI_LOG — each denied target as the allow-rule it
# would need, "<kind>(<target>)", unique and in the order agy recorded them.
# A target that is not valid JSON once unquoted (Go's \x.. and \a escapes are
# not) is kept in its raw quoted form rather than dropping the rest. Control
# characters are shown escaped (\n, \t, \u001b), not removed: the target is
# text the model wrote, and deleting them would name a different command.
agy_denial_targets() {
  # The loops below split on the default IFS, whatever the caller's is (#458).
  # Where the declaration fails (a readonly IFS), the caller's stays in effect;
  # `|| :` keeps that from ending a set -e caller.
  local IFS=$' \t\n' 2>/dev/null || :
  local home="$1" log="$2" id transcript steps convs conv_count=0
  convs="$(agy_denial_conversations "$log")"
  for id in $convs; do conv_count=$((conv_count + 1)); done
  for id in $convs; do
    transcript="$home/brain/$id/.system_generated/logs/transcript_full.jsonl"
    [ -f "$transcript" ] && [ -r "$transcript" ] || continue
    steps="$(_agy_denial_steps "$log" "$id" "$conv_count")"
    case "$steps" in \[*\]) ;; *) steps='[]' ;; esac
    jq -Rrn --argjson steps "$steps" '
      def clean: gsub("(?<c>[[:cntrl:]])"; .c | tojson | .[1:-1]);
      def call_target:
        if (.name == "run_command") and (.args.CommandLine | type == "string") then
          "command(\(.args.CommandLine))"
        elif (.name == "read_file") and (.args.Path | type == "string") then
          "read_file(\(.args.Path))"
        else empty end;
      [inputs | fromjson? | select(type == "object")] as $rows
      | ($rows | map(select((.status == "DONE" or .status == "ERROR") and (.step_index | type == "number")) | .step_index)) as $recorded
      | (
          ($rows[] | select(.status == "ERROR") | .error | select(type == "string")
           | capture("^permission check failed for (?<kind>[A-Za-z_]+) (?<q>\"([^\"\\\\]|\\\\.)*\")")?
           | .q as $q | "\(.kind)(\($q | try fromjson catch $q))" | clean),
          ($steps[] as $s
           | select(($recorded | index($s)) == null)
           | ([ $rows[] | select(.type == "PLANNER_RESPONSE" and (.step_index | type == "number") and .step_index < $s) ] | last)
           | select(. != null and (.tool_calls | type == "array"))
           | ($s - .step_index - 1) as $idx
           | select($idx >= 0 and $idx < (.tool_calls | length))
           | .tool_calls[$idx] | select(type == "object") | call_target | clean)
        )
    ' "$transcript" 2>/dev/null || true
  done | awk '!seen[$0]++'
  return 0
}

# Both scanners below read their whole input. An early-exiting `grep -q` at
# the end of a pipeline gets its producer killed by SIGPIPE, and under the
# wrappers' pipefail that turned a match into 141 — or, negated, a mismatch
# into success (measured, bash 3.2.57, a notice followed by 200,000 lines).
#
# _agy_denial_scan: prints "<notices> <other non-blank lines>". LC_ALL=C: what
# it reads is the run's own output, as bytes (#260), so a line is blank only
# when it holds ASCII whitespace.
_agy_denial_scan() {
  LC_ALL=C awk -v notice="$_AGY_DENIAL_NOTICE" '
    index($0, notice) == 1 && /permission/ { n++; next }
    /[^[:space:]]/ { o++ }
    END { printf "%d %d\n", n, o }
  '
}

# agy_denial_notice_in FILE [OFFSET END] — rc 0 iff a line of FILE (or of its
# byte range OFFSET..END) is agy's headless no-output notice about a permission.
agy_denial_notice_in() {
  local file="$1" offset="${2:-}" end="${3:-}" counts
  [ -f "$file" ] && [ -r "$file" ] || return 1
  if [ -n "$offset" ] && [ -n "$end" ]; then
    [ "$end" -gt "$offset" ] || return 1
    # `head` stops at END and `tail` then dies of SIGPIPE, so this pipeline's
    # status is not the answer; the scanner's output, which saw the whole
    # range, is.
    counts="$(tail -c "+$((offset + 1))" "$file" 2>/dev/null \
      | head -c "$((end - offset))" 2>/dev/null | _agy_denial_scan)" || true
  else
    counts="$(_agy_denial_scan < "$file")" || return 1
  fi
  case "$counts" in [0-9]*" "[0-9]*) ;; *) return 1 ;; esac
  [ "${counts%% *}" -gt 0 ]
}

# agy_denial_notice_only FILE — rc 0 iff FILE has at least one such notice and
# no other non-blank line: the whole "answer" of a run that produced nothing.
agy_denial_notice_only() {
  local counts
  [ -f "$1" ] && [ -r "$1" ] || return 1
  counts="$(_agy_denial_scan < "$1")" || return 1
  [ "${counts%% *}" -gt 0 ] && [ "${counts##* }" -eq 0 ]
}

# agy_denial_describe TARGET — one line for a human. unsandboxed(...) rules
# grant nothing in agy 1.2.9, so that kind is not presented as a rule to add.
# A read_file target gets a check to make first: every one recorded so far
# was a path outside the workspace, some of them files that do not exist, and
# nothing here knows the workspace root to say which this one is.
agy_denial_describe() {
  case "$1" in
    unsandboxed\(*) printf '%s (unsandboxed rules are ignored by agy 1.2.9; see the README step on them)\n' "$1" ;;
    read_file\(*) printf '%s (check whether this path is inside the workspace before adding a rule; see the README step on read_file targets)\n' "$1" ;;
    *) printf '%s\n' "$1" ;;
  esac
}
