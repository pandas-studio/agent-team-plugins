#!/usr/bin/env bash
# A model's env_command names a variable of the caller's environment, read as it
# was when the wrapper started — never one the wrapper or the registry assigned
# on the way (#317). Each case runs a wrapper in a clean environment (env -i)
# with a one-model config: `command` is the fallback stub, env_command names the
# variable under test, and the caller sets it (or not) to the override stub.
set -euo pipefail
# shellcheck source=tests/smoke-hardening/lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

S="$TMP/e317"
mkdir -p "$S/work"
for role in override fallback; do
  cat > "$S/$role" <<STUB
#!/usr/bin/env bash
cat > /dev/null
: > "$S/ran-$role"
env > "$S/env-$role"
[ -z "\${E317_FAIL:-}" ] || exit 1
printf '## Verdict\nSHIP — fine\n\n## Findings\n\n### Blocker\n- None.\n\n### Major\n- None.\n\n### Minor / Nit\n- None.\n'
STUB
  chmod +x "$S/$role"
done

# e317_run <wrapper> <host> <env_command> <fallback: stub|missing> [VAR=value | -x | -a]...
# Prints what ran: override, fallback, or none, then rc=<status>.
e317_run() {
  local wrapper="$1" host="$2" name="$3" fallback="$S/fallback" rc=0 bash_flags=() vars=() arg
  [ "$4" = stub ] || fallback="$S/missing-fallback"
  shift 4
  for arg in "$@"; do
    case $arg in -x|-a) bash_flags+=("$arg") ;; *) vars+=("$arg") ;; esac
  done
  rm -f "$S/ran-override" "$S/ran-fallback" "$S/env-override" "$S/env-fallback"
  jq -n --arg cmd "$fallback" --arg env "$name" \
    '{version:1, models:{m317:{command:$cmd, env_command:$env, prompt_via:"stdin", args:[]}}, roles:{}}' \
    > "$S/models.json"
  local script="$ROOT/dev-trio/bin/ask-reviewer.sh" arg1='fixture review'
  [ "$wrapper" = reviewer ] || { script="$ROOT/dev-trio/bin/ask-researcher.sh"; arg1='the research question'; }
  (cd "$S/work" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    AGENT_TEAM=e317 TMUX= DEV_TRIO_LOG_DIR="$S/log" DEV_TRIO_AGY_HOME="$DEV_TRIO_AGY_HOME" \
    AGENT_TEAM_MODELS_CONFIG="$S/models.json" DEV_TRIO_PM_HOST="$host" \
    DEV_TRIO_REVIEWER_MODEL=m317 DEV_TRIO_RESEARCHER_MODEL=m317 \
    ${vars[@]+"${vars[@]}"} /bin/bash ${bash_flags[@]+"${bash_flags[@]}"} "$script" "$arg1" \
    < /dev/null > "$S/out" 2> "$S/err") || rc=$?
  if [ -e "$S/ran-override" ] && [ -e "$S/ran-fallback" ]; then printf 'both'
  elif [ -e "$S/ran-override" ]; then printf 'override'
  elif [ -e "$S/ran-fallback" ]; then printf 'fallback'
  else printf 'none'
  fi
  printf ' rc=%s\n' "$rc"
}

# Every case is run first and its outcome printed, then asserted: a run on code
# without the fix shows every case that fails, not only the first.
CASES=()
GOT=()
WANT=()
e317_case() { # <want> <label> <e317_run args...>
  local want="$1" label="$2" got
  shift 2
  got=$(e317_run "$@")
  printf '%-64s %s\n' "$label" "$got"
  CASES+=("$label"); GOT+=("$got"); WANT+=("$want")
}

# A name the wrapper or the registry assigns, set by the caller to the override.
# The fallback does not exist, so a preflight (codex host) that resolved the
# fallback exits 2 before dispatch, and a dispatch that ran it runs nothing.
for host in claude codex; do
  for name in LOG RESULT LATEST_TMP OWN_RESULT_TMP OWN_TRANSCRIPT_TMP OWN_FROZEN_TRANSCRIPT \
              OWN_TRANSCRIPT_SNAP RESULT_TMP TRANSCRIPT_TMP PROMPT FOCUS ROLE \
              id def envvar val cmd prompt bin _REGISTRY_ENV_X; do
    e317_case 'override rc=0' "reviewer $host: $name set" reviewer "$host" "$name" missing "$name=$S/override"
  done
  for name in LOG QUERY PROMPT env_name; do
    e317_case 'override rc=0' "researcher $host: $name set" researcher "$host" "$name" missing "$name=$S/override"
  done
  # Not set by the caller: the configured command runs, whatever the wrapper holds.
  for name in LOG PROMPT DEV_TRIO_LOGIN_CHECK RANDOM; do
    e317_case 'fallback rc=0' "reviewer $host: $name unset" reviewer "$host" "$name" stub
  done
  for name in QUERY DEV_TRIO_LOGIN_CHECK; do
    e317_case 'fallback rc=0' "researcher $host: $name unset" researcher "$host" "$name" stub
  done
done

# Planted snapshot state is not read as the caller's environment.
e317_case 'override rc=0' 'reviewer: planted scalars, LOG set' reviewer claude LOG missing \
  "LOG=$S/override" "_REGISTRY_ENV_NAMES=LOG" "_REGISTRY_ENV_VALUES=$S/fallback"
e317_case 'fallback rc=0' 'reviewer: planted scalars, CUSTOM_CLI unset' reviewer claude CUSTOM_CLI stub \
  "_REGISTRY_ENV_NAMES=CUSTOM_CLI" "_REGISTRY_ENV_VALUES=$S/override"
# Names the enumeration has to survive: not identifiers, or two words.
e317_case 'override rc=0' 'reviewer: X-Y and "X RANDOM" in the environment' reviewer claude CUSTOM_CLI missing \
  "CUSTOM_CLI=$S/override" 'X-Y=1' 'X RANDOM=1'
e317_case 'fallback rc=0' 'reviewer: "X RANDOM" exported, env_command RANDOM' reviewer claude RANDOM stub 'X RANDOM=1'
e317_case 'fallback rc=0' 'reviewer: "X\nRANDOM" exported, env_command RANDOM' reviewer claude RANDOM stub \
  $'X\nRANDOM=1'
e317_case 'fallback rc=0' 'researcher: "X\nRANDOM" exported, env_command RANDOM' researcher claude RANDOM stub \
  $'X\nRANDOM=1'
# An exported function named compgen does not replace the builtin.
e317_case 'override rc=0' 'reviewer: exported function compgen' reviewer claude CUSTOM_CLI missing \
  "CUSTOM_CLI=$S/override" 'BASH_FUNC_compgen%%=() {  echo HOME
}'
# SHELLOPTS follows the flags the snapshot changes, so it is not copied.
e317_case 'fallback rc=0' 'reviewer: env_command SHELLOPTS, exported' reviewer claude SHELLOPTS stub \
  'SHELLOPTS=braceexpand:hashall:interactive-comments'
# A value of one newline is set, as before: the codex preflight looks for that
# name, finds no such CLI and stops (rc 2) rather than run the fallback.
e317_case 'none rc=2' 'reviewer codex: CUSTOM_CLI is one newline' reviewer codex CUSTOM_CLI stub \
  CUSTOM_CLI=$'\n'
# The two array names are refused while a snapshot is in use.
for name in _REGISTRY_ENV_NAMES _REGISTRY_ENV_VALUES; do
  e317_case 'none rc=3' "reviewer: env_command $name" reviewer claude "$name" stub "$name=$S/override"
done
# A name outside ASCII does not end the run, whatever the locale's collation.
e317_case 'override rc=0' 'reviewer: non-ASCII name, UTF-8 locale' reviewer claude CUSTOM_CLI missing \
  "CUSTOM_CLI=$S/override" $'\xc3\xa9=1' LC_ALL=en_US.UTF-8
# Under xtrace and allexport the lookup still reads the caller's value. Only what
# ran is compared under xtrace: the trace reaches the transcript, so the review
# does not parse (rc 3, the same on aca87e2 with a name nothing shadows).
e317_case 'override rc=*' 'reviewer: bash -x, LOG set' reviewer claude LOG missing "LOG=$S/override" \
  E317_SECRET=zz9secretvalue -x
cp "$S/err" "$S/err-xtrace" || :
e317_case 'override rc=0' 'reviewer: bash -a, LOG set' reviewer claude LOG missing "LOG=$S/override" -a
cp "$S/env-override" "$S/env-allexport" || :

# WANT is a case pattern.
e317_matches() {
  # shellcheck disable=SC2254
  case $1 in $2) return 0 ;; esac
  return 1
}
# Every mismatch is printed first; the one assertion after the loop fails the
# part if any was found. (smoke_at reads the frame of an assert_* caller, so it
# is reached only through assert_ok.)
i=0
FAILED=0
while [ "$i" -lt "${#CASES[@]}" ]; do
  if e317_matches "${GOT[i]}" "${WANT[i]}"; then
    PASS=$((PASS + 1))
  else
    printf 'FAIL: %s: expected %s, got %s\n' "${CASES[i]}" "${WANT[i]}" "${GOT[i]}" >&2
    FAILED=$((FAILED + 1))
  fi
  i=$((i + 1))
done
assert_eq "$FAILED" 0

# The refusal names the reason; on the codex host it comes from the preflight,
# before anything is started (on the claude host, dispatch writes it to the log).
for name in _REGISTRY_ENV_NAMES _REGISTRY_ENV_VALUES; do
  assert_eq "$(e317_run reviewer codex "$name" stub "$name=$S/override")" 'none rc=3'
  assert_ok grep -q "env_command $name, a name the wrapper's entry snapshot of the environment reserves" "$S/err"
done
# No environment value reaches the trace, and no snapshot copy reaches the CLI.
assert_ok grep -q 'dev_trio_env_snapshot' "$S/err-xtrace"
# Tracing is back on after the copy (the next assignment is traced), and was off
# inside it.
# absent <grep args> <file>: grep read the file and found no match (status 1);
# a read error is not absence.
absent() {
  local rc=0
  grep -q "$@" || rc=$?
  [ "$rc" -eq 1 ]
}
assert_ok grep -q '^++* *RUN_T0=' "$S/err-xtrace"
assert_ok absent '_REGISTRY_ENV_VALUES+=' "$S/err-xtrace"
assert_ok absent zz9secretvalue "$S/err-xtrace"
assert_ok test -s "$S/env-allexport"
assert_ok absent '^_REGISTRY_ENV_' "$S/env-allexport"

# The researcher's failure hint prints the caller's value of the env_command,
# not the wrapper's own variable of that name (the hint writes values with %q),
# and prints no such assignment when the caller set none.
QUESTION_Q=$(printf '%q' 'the research question')
for name in QUERY env_name; do
  e317_run researcher claude "$name" missing "$name=$S/override" E317_FAIL=1 > /dev/null
  assert_ok grep -Fq "read-only setup check" "$S/err"
  assert_ok grep -Fq " $name=$(printf '%q' "$S/override")" "$S/err"
  assert_ok absent -F "$QUESTION_Q" "$S/err"
  assert_ok absent -F 'env_name=env_name' "$S/err"
  e317_run researcher claude "$name" missing E317_FAIL=1 > /dev/null
  assert_ok grep -Fq "read-only setup check" "$S/err"
  assert_ok absent -F " $name=" "$S/err"
done

# A caller that takes no snapshot reads the live variable, as before, even with
# the array names planted as scalars; and a value of one newline is taken as
# set in both modes.
jq -n '{version:1, models:{m317:{command:"fallback-cmd", env_command:"CUSTOM_CLI", prompt_via:"stdin", args:[]}}, roles:{}}' \
  > "$S/models.json"
assert_eq "$(env AGENT_TEAM_MODELS_CONFIG="$S/models.json" CUSTOM_CLI=live-cmd \
  _REGISTRY_ENV_NAMES=CUSTOM_CLI _REGISTRY_ENV_VALUES=planted-cmd \
  bash -c '. "$1/dev-trio/lib/registry.sh"; registry_resolve_command m317' _ "$ROOT")" live-cmd
# Both wrappers hold the same snapshot function; the snapshot mode below runs it.
e317_function() { sed -n '/^dev_trio_env_snapshot() {$/,/^}$/p' "$ROOT/dev-trio/bin/$1"; }
SNAPSHOT_FN=$(e317_function ask-reviewer.sh)
assert_ok test -n "$SNAPSHOT_FN"
assert_eq "$(e317_function ask-researcher.sh)" "$SNAPSHOT_FN"
for mode in live snapshot; do
  out=$(env AGENT_TEAM_MODELS_CONFIG="$S/models.json" CUSTOM_CLI=$'\n' E317_MODE="$mode" \
    E317_FN="$SNAPSHOT_FN" bash -c '
    set -euo pipefail
    if [ "$E317_MODE" = snapshot ]; then
      eval "$E317_FN"
      dev_trio_env_snapshot "$-"
    fi
    . "$1/dev-trio/lib/registry.sh"
    taken=0; _registry_env_snapshot_taken || taken=$?
    printf "taken=%s " "$taken"
    registry_resolve_command m317 | od -An -c | tr -s " " | sed "s/ *\$//"' _ "$ROOT")
  if [ "$mode" = snapshot ]; then
    assert_eq "$out" 'taken=0  \n \n'
  else
    assert_eq "$out" 'taken=1  \n \n'
  fi
done
# The detector needs no external tool and no unshadowed `declare`: a failing
# sed on PATH and an exported function named declare both leave it on.
mkdir -p "$S/badbin"
printf '#!/bin/sh\nexit 1\n' > "$S/badbin/sed"
chmod +x "$S/badbin/sed"
assert_ok env E317_FN="$SNAPSHOT_FN" E317_BAD="$S/badbin" bash -c '
  eval "$E317_FN"; dev_trio_env_snapshot "$-"
  . "$1/dev-trio/lib/registry.sh"
  PATH="$E317_BAD:$PATH" _registry_env_snapshot_taken' _ "$ROOT"
assert_ok env E317_FN="$SNAPSHOT_FN" 'BASH_FUNC_declare%%=() {  return 1
}' bash -c '
  eval "$E317_FN"; dev_trio_env_snapshot "$-"
  . "$1/dev-trio/lib/registry.sh"
  _registry_env_snapshot_taken' _ "$ROOT"
# nocasematch changes no exact comparison: a caller's `ifs` is copied, and a
# lowercase `_registry_env_names` is an ordinary env_command.
jq -n '{version:1, models:{m317:{command:"fallback-cmd", env_command:"_registry_env_names", prompt_via:"stdin", args:[]}}, roles:{}}' \
  > "$S/models-lower.json"
assert_eq "$(env AGENT_TEAM_MODELS_CONFIG="$S/models-lower.json" E317_FN="$SNAPSHOT_FN" ifs=lower \
  _registry_env_names=lower-cmd bash -c '
  set -euo pipefail
  eval "$E317_FN"
  shopt -s nocasematch
  dev_trio_env_snapshot "$-"
  . "$1/dev-trio/lib/registry.sh"
  printf "%s %s\n" "$(registry_env_value ifs)" "$(registry_resolve_command m317)"' _ "$ROOT")" 'lower lower-cmd'

smoke_done 75-env-command
