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
  for name in LOG RESULT LATEST_TMP LATEST_TMP_TARGET LATEST_TMP_WAS_FREE \
              OWN_RESULT_TMP OWN_DENIED_TMP OWN_TRANSCRIPT_TMP OWN_FROZEN_TRANSCRIPT \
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

# A caller that takes no snapshot reads its exported environment as it is at
# resolution (#336), even with the array names planted as scalars; and a value
# of one newline is taken as set in both modes.
jq -n '{version:1, models:{m317:{command:"fallback-cmd", env_command:"CUSTOM_CLI", prompt_via:"stdin", args:[]}}, roles:{}}' \
  > "$S/models.json"
assert_eq "$(env AGENT_TEAM_MODELS_CONFIG="$S/models.json" CUSTOM_CLI=live-cmd \
  _REGISTRY_ENV_NAMES=CUSTOM_CLI _REGISTRY_ENV_VALUES=planted-cmd \
  bash -c '. "$1/dev-trio/lib/registry.sh"; registry_resolve_command m317' _ "$ROOT")" live-cmd

# --- #336: without a snapshot, the env_command value is the environment a ---
# child process would get (printenv), in every copy of registry.sh. A shell
# variable that is not exported — the caller's, or one the registry assigns on
# the way (`id`, `tmp`) — never stands in, nor does an array or a nameref's
# target. Every case unsets CUSTOM_CLI, id, tmp, target and the legacy
# REGISTRY_CMD_OVERRIDE (which would win over every model here) unless it sets
# them itself.
cat > "$S/stub336" <<'STUB'
#!/usr/bin/env bash
cat > /dev/null
printf 'stub-ran\n'
STUB
chmod +x "$S/stub336"
jq -n --arg stub "$S/stub336" '{version:1, roles:{}, models:{
    m336:    {command:"fallback-cmd", env_command:"CUSTOM_CLI", prompt_via:"stdin", args:[]},
    m336id:  {command:"fallback-cmd", env_command:"id", prompt_via:"stdin", args:[]},
    m336u:   {command:"fallback-cmd", env_command:"_", prompt_via:"stdin", args:[]},
    m336tmp: {command:$stub, env_command:"tmp", prompt_via:"stdin", args:[]},
    m336run: {command:$stub, env_command:"CUSTOM_CLI", prompt_via:"stdin", args:[]}}}' > "$S/models-336.json"
e336() { # <registry.sh> <script> [VAR=value]... — runs the script after sourcing the copy
  # A nonzero exit adds a line `rc=<status>`, so no case passes on output alone.
  local reg="$1" script="$2"
  shift 2
  env -u CUSTOM_CLI -u id -u tmp -u target -u REGISTRY_CMD_OVERRIDE AGENT_TEAM_MODELS_CONFIG="$S/models-336.json" "$@" \
    bash -c "set -euo pipefail; . \"\$1\"; $script" _ "$reg" 2>&1 || printf '\nrc=%s\n' "$?"
}
for copy in dev-trio debate-conductor ralph-trio spec-trio; do
  R="$ROOT/$copy/lib/registry.sh"
  # Exported values still win, whatever bash does around the lookup.
  assert_eq "$(e336 "$R" 'registry_resolve_command m336' CUSTOM_CLI=live-cmd)" live-cmd
  # The x is printed only when registry_env_value returned 0.
  assert_eq "$(e336 "$R" 'v="$(registry_env_value CUSTOM_CLI && printf x)"; printf "[%s]" "$v"' \
    CUSTOM_CLI=$'v\n\n')" "$(printf '[v\n\nx]')"
  assert_eq "$(e336 "$R" 'readonly CUSTOM_CLI; registry_resolve_command m336' CUSTOM_CLI=ro-cmd)" ro-cmd
  # Functions named like each command the lookup runs, defined after sourcing
  # (the type check proves they are in place); and an alias of `command` that
  # was active while the file was sourced.
  assert_eq "$(e336 "$R" 'printenv() { echo decoy; }; command() { echo decoy; }
    hash() { echo decoy; }; trap() { echo decoy; }
    printf "%s " "$(type -t printenv command hash trap)"; registry_resolve_command m336' \
    CUSTOM_CLI=live-cmd)" "$(printf 'function\nfunction\nfunction\nfunction live-cmd')"
  assert_eq "$(env -u CUSTOM_CLI -u id -u tmp -u target -u REGISTRY_CMD_OVERRIDE \
    AGENT_TEAM_MODELS_CONFIG="$S/models-336.json" CUSTOM_CLI=live-cmd \
    bash -c 'shopt -s expand_aliases; alias command="echo decoy"; set -euo pipefail; . "$1"
      registry_resolve_command m336' _ "$R" 2>&1 || printf '\nrc=%s\n' "$?")" live-cmd
  # A name that is not a variable name never reaches printenv: `printenv --`
  # would print the whole environment.
  assert_eq "$(e336 "$R" 'for n in -- -0 "" "A B" "é" "1X" "X-Y"; do
      v="$(registry_env_value "$n" && printf x)"; printf "[%s]" "$v"; done' MARKER336=leak)" \
    '[x][x][x][x][x][x][x]'
  assert_eq "$(e336 "$R" 'hash -p /bin/echo printenv; registry_resolve_command m336' CUSTOM_CLI=live-cmd)" live-cmd
  # Not exported: the model's command.
  assert_eq "$(e336 "$R" 'CUSTOM_CLI=sh-cmd; registry_resolve_command m336')" fallback-cmd
  assert_eq "$(e336 "$R" 'CUSTOM_CLI=(array-cmd); export CUSTOM_CLI; registry_resolve_command m336')" fallback-cmd
  assert_eq "$(e336 "$R" 'CUSTOM_CLI=sh-cmd; v="$(registry_env_value CUSTOM_CLI && printf x)"; printf "[%s]" "$v"')" '[x]'
  # The registry's own locals and temp file, and bash's `_` (printenv's own path).
  assert_eq "$(e336 "$R" 'registry_resolve_command m336id')" fallback-cmd
  assert_eq "$(e336 "$R" 'registry_resolve_command m336u')" fallback-cmd
  assert_eq "$(e336 "$R" 'registry_run_answer m336tmp hello')" stub-ran
  # An unset name under an inherited ERR trap: the failing lookup runs no trap.
  assert_eq "$(e336 "$R" 'set -E; trap "echo TRAPPED" ERR; registry_resolve_command m336')" fallback-cmd
  # A nameref (bash 4.3+ only, so no assertion is counted on older bash): the
  # environment holds the reference's own value.
  if [ "$(bash -c 'echo $((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1]))')" -ge 403 ]; then
    assert_eq "$(e336 "$R" 'target=hidden-cmd; declare -nx CUSTOM_CLI=target; registry_resolve_command m336')" target
  fi
  # A read that fails is not "unset" (#438): no CLI starts, neither the override
  # nor the model's command (the stub), and no partial output is used. No real
  # system makes printenv fail on demand, so the lookup is replaced after
  # sourcing.
  E438=$'registry: cannot read the environment variable CUSTOM_CLI: printenv exited %s\nregistry: cannot read the env_command value of model \'m336run\'; nothing was started\n\nrc=3'
  assert_eq "$(e336 "$R" '_registry_printenv() { return 127; }; registry_run m336run hello' CUSTOM_CLI=live-cmd)" \
    "$(printf "$E438" 127)"
  assert_eq "$(e336 "$R" '_registry_printenv() { printf partial-cmd; return 2; }; registry_run m336run hello' CUSTOM_CLI=live-cmd)" \
    "$(printf "$E438" 2)"
  assert_eq "$(e336 "$R" '_registry_printenv() { printf out; return 1; }; registry_run m336run hello' CUSTOM_CLI=live-cmd)" \
    "$(printf "$E438" 1)"
  assert_eq "$(e336 "$R" '_registry_printenv() { return 126; }; v="$(registry_env_value CUSTOM_CLI && printf x)"' CUSTOM_CLI=live-cmd)" \
    "$(printf 'registry: cannot read the environment variable CUSTOM_CLI: printenv exited 126\n\nrc=3')"
  # Known limit (README): under set -a the registry's local `id` is exported too.
  assert_eq "$(e336 "$R" 'set -a; registry_resolve_command m336id')" m336id
done
# Every entry point that resolves a model's CLI holds the same snapshot function,
# called once (#331); the snapshot mode below runs it. A copy that is missing
# compares as empty.
E331_ENTRY_POINTS="dev-trio/bin/ask-reviewer.sh dev-trio/bin/ask-researcher.sh
dev-trio/bin/dev-trio-doctor.sh dev-trio/bin/agent-team-models.sh
debate-conductor/bin/agent-team-models.sh debate-conductor/bin/debate.sh
debate-conductor/lib/ask-generator.sh debate-conductor/lib/ask-critic.sh
ralph-trio/bin/ralph-trio.sh ralph-trio/bin/ralph-solo.sh spec-trio/bin/spec-trio.sh"
e317_function() { sed -n '/^dev_trio_env_snapshot() {$/,/^}$/p' "$ROOT/$1"; }
SNAPSHOT_FN=$(e317_function dev-trio/bin/ask-reviewer.sh)
assert_ok test -n "$SNAPSHOT_FN"
for f in $E331_ENTRY_POINTS; do
  assert_eq "$(e317_function "$f")" "$SNAPSHOT_FN"
  assert_eq "$(grep -c '^dev_trio_env_snapshot "\$-"$' "$ROOT/$f")" 1
done
# And no other script defines it.
assert_eq "$(cd "$ROOT" && grep -rl --include='*.sh' '^dev_trio_env_snapshot() {$' \
  dev-trio debate-conductor ralph-trio spec-trio runtime | sort)" \
  "$(printf '%s\n' $E331_ENTRY_POINTS | sort)"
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

# --- #331: every entry point, not only the two wrappers ---------------------
# m331's env_command is `id`, a local of registry_resolve_command and
# _registry_run_as; the caller sets id to a stub. Without a snapshot each entry
# point resolved (or ran) the model id `m331` instead. The stub records each run.
E="$TMP/e331"
mkdir -p "$E/work"
for stub in stub stub2; do
  marker=ran
  [ "$stub" = stub ] || marker=ran2
  cat > "$E/$stub" <<STUB
#!/usr/bin/env bash
cat > /dev/null
printf '%s\n' "\$*" >> "$E/$marker"
printf '## Verdict\nSHIP — fine\n\nVerdict: RECONSIDER\n\n## Findings\n\n### Blocker\n- None.\n'
STUB
  chmod +x "$E/$stub"
done
jq -n --arg miss "$E/missing-fallback" --arg s2 "$E/stub2" '{version:1, models:{
    m331:{command:$miss, env_command:"id", prompt_via:"stdin", args:[]},
    m331b:{command:$s2, prompt_via:"stdin", args:[]}},
  roles:{"ralph-trio.worker":"m331", "ralph-trio.planner":"m331", "ralph-trio.coder":"m331",
    "spec-trio.planner":"m331", "spec-trio.coder":"m331"}}' > "$E/models.json"
G="$E/repo"
git init -q "$G"
git -C "$G" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
printf 'prompt\n' > "$G/PROMPT.md"
printf '# spec\n' > "$G/spec.md"
# e331_run <dir> <script> [args...]: run in a clean environment with id set;
# prints the first recorded stub run, or `none`, then rc.
e331_run() {
  local dir="$1" rc=0
  shift
  rm -f "$E/ran" "$E/ran2"
  printf -- '- [ ] task\n' > "$G/BACKLOG.md"
  (cd "$dir" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" TMUX= AGENT_TEAM=e331 \
    AGENT_TEAM_MODELS_CONFIG="$E/models.json" DEV_TRIO_LOG_DIR="$E/log" DEBATE_LOG_DIR="$E/dlog" \
    RALPH_TRIO_WORKSPACE="$E/rws" SPEC_TRIO_WORKSPACE="$E/sws" DEV_TRIO_AGY_HOME="$DEV_TRIO_AGY_HOME" \
    GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 DEV_TRIO_PM_HOST=codex \
    DEBATE_CONDUCTOR_PM_HOST=codex RALPH_TRIO_PM_HOST=codex SPEC_TRIO_PM_HOST=codex \
    DEV_TRIO_RESEARCHER_MODEL=m331 id="$E/stub" "$@" < /dev/null > "$E/out" 2>&1) || rc=$?
  if [ -s "$E/ran" ]; then printf 'stub'; else printf 'none'; fi
  # m331b's stub (the debate's critic) has its own marker; no case runs it.
  [ ! -s "$E/ran2" ] || printf ' stub2'
  printf ' rc=%s\n' "$rc"
}
CASES=()
GOT=()
WANT=()
e331_case() { # <want> <label> <e331_run args...>
  local want="$1" label="$2" got
  shift 2
  got=$(e331_run "$@")
  printf '%-64s %s\n' "$label" "$got"
  CASES+=("$label"); GOT+=("$got"); WANT+=("$want")
}
for plugin in dev-trio debate-conductor; do
  e331_case 'none rc=0' "$plugin agent-team-models show" "$E/work" \
    "$ROOT/$plugin/bin/agent-team-models.sh" show m331
  GOT[${#GOT[@]}-1]="${GOT[${#GOT[@]}-1]} $(sed -n 's/^resolved binary: //p' "$E/out")"
  WANT[${#WANT[@]}-1]="none rc=0 $E/stub"
done
e331_case 'none rc=0' 'dev-trio-doctor --research' "$E/work" "$ROOT/dev-trio/bin/dev-trio-doctor.sh" --research
GOT[${#GOT[@]}-1]="${GOT[${#GOT[@]}-1]} $(sed -n 's/^\[ok\] Researcher executable: //p' "$E/out")"
WANT[${#WANT[@]}-1]="none rc=0 $E/stub"
e331_case 'stub rc=0' 'ask-generator' "$E/work" "$ROOT/debate-conductor/lib/ask-generator.sh" --model m331 q
e331_case 'stub rc=0' 'ask-critic' "$E/work" "$ROOT/debate-conductor/lib/ask-critic.sh" --model m331 q
e331_case 'stub rc=0' 'debate.sh -n 1 (preflight and generator)' "$E/work" \
  "$ROOT/debate-conductor/bin/debate.sh" -n 1 --primary-gen=m331 --primary-crit=m331b topic
# A real stage, not --dry-run (which resolves nothing); what happens after the
# stub's answer is these drivers' business, so only that the stub ran is compared.
# --autoship and --no-research: without them the drivers look for dev-trio's
# wrappers before the first stage, which a clean runner does not have.
e331_case 'stub rc=*' 'ralph-solo.sh, one iteration' "$G" \
  "$ROOT/ralph-trio/bin/ralph-solo.sh" --prompt PROMPT.md --max-iter 1
e331_case 'stub rc=*' 'ralph-trio.sh, one iteration' "$G" \
  "$ROOT/ralph-trio/bin/ralph-trio.sh" --backlog BACKLOG.md --max-iter 1 --no-research --autoship
e331_case 'stub rc=*' 'spec-trio.sh, one iteration' "$G" \
  "$ROOT/spec-trio/bin/spec-trio.sh" --spec spec.md --backlog BACKLOG.md --max-iter 1 \
  --test-cmd true --no-research --autoship

# Names bash sets or rewrites at startup are not copied, so an env_command naming
# one falls back to the model's command; so do names that never reach the copy.
# Checked through a real entry point, run as a script (a `bash -c` string would
# also set BASH_EXECUTION_STRING). The control name is copied.
jq -n --arg cmd "$E/stub2" '{version:1, models:{}, roles:{}} | .models = ([
    "IFS","PWD","SHLVL","OPTIND","OPTERR","BASH","BASH_VERSION","BASHPID","BASH_ARGV0",
    "BASH_SUBSHELL","BASH_COMMAND","BASH_MONOSECONDS","EPOCHSECONDS","EPOCHREALTIME",
    "SRANDOM","RANDOM","SECONDS","LINENO","HISTCMD","COMP_WORDBREAKS","PS4",
    "OLDPWD","PPID","BASH_VERSINFO","PS1","PS2","E331_KEEP"]
  | map({key: ("m-" + .), value: {command:$cmd, env_command:., prompt_via:"stdin", args:[]}})
  | from_entries)' > "$E/startup.json"
for name in $(jq -r '.models | keys[] | sub("^m-"; "")' "$E/startup.json"); do
  want="$E/stub2"
  [ "$name" != E331_KEEP ] || want=/caller
  got=$(cd "$E/work" && env -i PATH="$PATH" HOME="$HOME" AGENT_TEAM_MODELS_CONFIG="$E/startup.json" \
    "$name=/caller" /bin/bash "$ROOT/dev-trio/bin/agent-team-models.sh" show "m-$name" 2>&1 \
    | sed -n 's/^resolved binary: //p') || :
  printf '%-64s %s\n' "startup name $name" "$got"
  CASES+=("startup name $name"); GOT+=("$got"); WANT+=("$want")
done
# An OLDPWD naming an existing directory: bash 3.2 drops it (the command runs);
# 4.4 and later keep it, and the copy then holds the caller's value, never bash's.
want="$E/work"
[ "$(/bin/bash -c 'echo "${BASH_VERSINFO[0]}"')" != 3 ] || want="$E/stub2"
got=$(cd "$E/work" && env -i PATH="$PATH" HOME="$HOME" AGENT_TEAM_MODELS_CONFIG="$E/startup.json" \
  OLDPWD="$E/work" /bin/bash "$ROOT/dev-trio/bin/agent-team-models.sh" show m-OLDPWD 2>&1 \
  | sed -n 's/^resolved binary: //p') || :
printf '%-64s %s\n' 'startup name OLDPWD, an existing directory' "$got"
CASES+=('startup name OLDPWD, an existing directory'); GOT+=("$got"); WANT+=("$want")

# The researcher's setup check names only the override that took effect, and
# replaying it checks the executable the failed run ran. The stubs fail (E317_FAIL).
# e331_hint <label> <want: override|fallback> <env_command> [VAR=value]...
e331_hint() {
  local label="$1" want="$2" name="$3" got cmd doctor
  shift 3
  got=$(e317_run researcher claude "$name" stub E317_FAIL=1 "$@")
  cmd=$(sed -n 's/^  \(DEV_TRIO_PM_HOST=.*--research\)$/\1/p' "$S/err")
  cp "$S/err" "$E/hint-err"
  doctor=$(cd "$S/work" && eval "env -i PATH=\"\$PATH\" HOME=\"\$HOME\" $cmd" 2>&1 \
    | sed -n 's/^\[ok\] Researcher executable: //p') || :
  got="$got doctor=${doctor##*/}"
  printf '%-64s %s\n' "hint: $label" "$got"
  CASES+=("hint: $label"); GOT+=("$got"); WANT+=("$want rc=* doctor=$want")
}
e331_hint 'env_command set' override CUSTOM_CLI "CUSTOM_CLI=$S/override"
e331_hint 'nothing set' fallback CUSTOM_CLI
e331_hint 'RESEARCHER_CLI over a private QUERY' override QUERY \
  "RESEARCHER_CLI=$S/override" QUERY=zz331private
assert_ok grep -Fq " RESEARCHER_CLI=$(printf '%q' "$S/override") " "$E/hint-err"
assert_ok absent -F zz331private "$E/hint-err"
assert_ok absent -F ' QUERY=' "$E/hint-err"
e331_hint 'env_command PWD, a skipped name' fallback PWD PWD=/caller
assert_ok absent -F ' PWD=' "$E/hint-err"
# A model the registry's rule refuses (no args) selected no executable, so no
# override is printed, though its env_command names a variable the caller set.
jq -n --arg cmd "$S/fallback" '{version:1, models:{m331q:{command:$cmd, env_command:"QUERY", prompt_via:"stdin"}}, roles:{}}' \
  > "$E/refused.json"
# Both hosts refuse it before the run log exists, so the diagnostic is on
# stderr: the codex host in its CLI preflight, the claude host when the wrapper
# decides the capture mode (#334).
for host in claude codex; do
  rm -rf "$E/refused-log"
  rc=0
  (cd "$S/work" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" AGENT_TEAM=e331 TMUX= \
    DEV_TRIO_LOG_DIR="$E/refused-log" DEV_TRIO_AGY_HOME="$DEV_TRIO_AGY_HOME" \
    AGENT_TEAM_MODELS_CONFIG="$E/refused.json" DEV_TRIO_PM_HOST="$host" DEV_TRIO_RESEARCHER_MODEL=m331q \
    QUERY=zz331private /bin/bash "$ROOT/dev-trio/bin/ask-researcher.sh" 'the question' \
    < /dev/null > "$E/out" 2> "$E/refused-err") || rc=$?
  assert_eq "$rc" 3
  assert_eq "$(grep -cF "registry: model 'm331q' has no args template" "$E/refused-err")" 1
  assert_ok grep -Fq 'no run log created' "$E/refused-err"
  assert_eq "$(ls -A "$E/refused-log" 2>/dev/null | wc -l | tr -d ' ')" 0
  assert_ok grep -Fq 'read-only setup check' "$E/refused-err"
  assert_ok absent -F zz331private "$E/refused-err"
done

# The doctor probes a built-in agy's version and settings only when no override
# was given; an explicit AGY_CLI=agy is custom though it resolves to the same file.
mkdir -p "$E/agybin"
printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> %q\necho "agy 9.9.9"\n' "$E/agy-ran" > "$E/agybin/agy"
chmod +x "$E/agybin/agy"
# A BASH_ENV file runs before the snapshot and may set AGY_CLI without exporting
# it: not the caller's override, so the doctor checks the built-in as the
# resolution does (the live read called it custom).
printf 'AGY_CLI=agy\n' > "$E/bash-env"
for agy_cli in unset agy bash-env; do
  rm -f "$E/agy-ran"
  set -- env -i PATH="$E/agybin:$PATH" HOME="$HOME" DEV_TRIO_PM_HOST=codex \
    AGENT_TEAM_MODELS_CONFIG="$E/no-models.json" DEV_TRIO_RESEARCHER_MODEL=agy \
    DEV_TRIO_AGY_HOME="$DEV_TRIO_AGY_HOME"
  case $agy_cli in
    agy) set -- "$@" AGY_CLI=agy ;;
    bash-env) set -- "$@" BASH_ENV="$E/bash-env" ;;
  esac
  (cd "$E/work" && "$@" "$ROOT/dev-trio/bin/dev-trio-doctor.sh" --research > "$E/out" 2>&1) || :
  got="exe=$(sed -n 's/^\[ok\] Researcher executable: //p' "$E/out")"
  touch "$E/agy-ran"
  got="$got probed=$(grep -c -- '--version' "$E/agy-ran" || :)"
  got="$got settings=$(grep -c '^agy settings: ' "$E/out" || :)"
  got="$got custom=$(grep -c 'Custom adapter/CLI override' "$E/out" || :)"
  if [ "$agy_cli" = agy ]; then want="exe=$E/agybin/agy probed=0 settings=0 custom=1"
  else want="exe=$E/agybin/agy probed=1 settings=1 custom=0"; fi
  printf '%-64s %s\n' "doctor built-in agy, AGY_CLI $agy_cli" "$got"
  CASES+=("doctor built-in agy, AGY_CLI $agy_cli"); GOT+=("$got"); WANT+=("$want")
done

# --- #353: a debate role runs the command value debate.sh's preflight checked --
# Each stub is a Claude-shaped executable (named `claude`) in its own directory;
# under a codex PM every one is login-probed, by the preflight and again by the
# role child. All stubs append to one log, in order: `<stub> probe`, or
# `<stub> run` with what the CLI's environment holds for REGISTRY_CMD_OVERRIDE,
# GENERATOR_CLI and CRITIC_CLI. Each value a case expects is reachable only
# through a name debate.sh assigns or exports itself (CONVERGED, TOPIC,
# DEBATE_ROLE_LOG_DIR), so a role child that looked the command up again would
# land on another stub or on nothing.
H="$TMP/h353"
mkdir -p "$H/work"
for stub in a b c d e f g h; do
  dir="$H/$stub"
  [ "$stub" != a ] || dir="$H/a dir"
  mkdir -p "$dir"
  cat > "$dir/claude" <<STUB
#!/usr/bin/env bash
if [ "\${1-}" = auth ]; then
  printf '%s probe\n' $stub >> "$H/calls"
  # B2: the first probe of stub a points the model at stub b, template unchanged.
  if [ -n "\${H353_REWRITE-}" ]; then
    jq --arg b "$H/b/claude" '.models.m353m.command = \$b' "\$AGENT_TEAM_MODELS_CONFIG" > "$H/rewrite.tmp"
    mv "$H/rewrite.tmp" "\$AGENT_TEAM_MODELS_CONFIG"
  fi
  printf '{"loggedIn":true}\n'
  exit 0
fi
# The prompt (every model here takes it on stdin) is kept for #391's cases.
cat > "$H/stdin-$stub"
printf '%s run R=%s G=%s C=%s%s\n' $stub "\${REGISTRY_CMD_OVERRIDE-unset}" \
  "\${GENERATOR_CLI-unset}" "\${CRITIC_CLI-unset}" "\${*:+ args=\$*}" >> "$H/calls"
printf '## Verdict\nVerdict: RECONSIDER\n'
STUB
  chmod +x "$dir/claude"
done
A="$H/a dir/claude"
jq -n --arg b "$H/b/claude" --arg c "$H/c/claude" --arg d "$H/d/claude" --arg a "$A" '{version:1, models:{
    m353:{command:$b, env_command:"CONVERGED", prompt_via:"stdin", args:[]},
    m353c:{command:$c, prompt_via:"stdin", args:[]},
    m353k:{command:$c, env_command:"TOPIC", prompt_via:"stdin", args:[]},
    m353r:{command:$b, env_command:"DEBATE_ROLE_LOG_DIR", prompt_via:"stdin", args:[]},
    m353m:{command:$a, prompt_via:"stdin", args:[]},
    "m353 sp":{command:$a, prompt_via:"stdin", args:["--m353-sp"]},
    m353n:{command:$a, prompt_via:"stdin", args:[]},
    M353N:{command:$d, prompt_via:"stdin", args:[]},
    "-n":{command:$a, prompt_via:"stdin", args:["--m371-n"]},
    "-e":{command:$b, prompt_via:"stdin", args:["--m371-e"]},
    "m371\\c":{command:$a, prompt_via:"stdin", args:["--m371-c"]}},
  roles:{}}' > "$H/models.json"
printf 'round-one context\n' > "$H/context.md"
# h353_run [VAR=value]... -- <command> [args...]: run in a clean environment with
# a fresh copy of the config (B2 rewrites it); prints rc.
h353_run() {
  local vars=() rc=0
  while [ "$1" != -- ]; do vars+=("$1"); shift; done
  shift
  cp "$H/models.json" "$H/run-models.json"
  (cd "$H/work" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" TMUX= AGENT_TEAM=h353 \
    AGENT_TEAM_MODELS_CONFIG="$H/run-models.json" DEBATE_LOG_DIR="$H/dlog" \
    DEBATE_CONDUCTOR_PM_HOST=codex ${vars[@]+"${vars[@]}"} "$@" < /dev/null > "$H/out" 2>&1) || rc=$?
  printf '%s\n' "$rc"
}
h353_case() { # <label> <want calls> [h353_run args...]: exit 0 and exactly these calls
  local label="$1" want="$2" rc
  shift 2
  : > "$H/calls"
  rc=$(h353_run "$@")
  [ "$rc" = 0 ] || { printf '%s: rc=%s\n' "$label" "$rc" >&2; sed 's/^/  /' "$H/out" >&2; }
  assert_eq "$rc" 0
  assert_eq "$(cat "$H/calls")" "$want"
}
DEBATE="$ROOT/debate-conductor/bin/debate.sh"
R0='R=unset G=unset C=unset'
# A: a caller's CONVERGED, which debate.sh empties at startup (generator, no context).
h353_case 'A: CONVERGED' "a probe
c probe
a probe
a run $R0
c probe
c run $R0" CONVERGED="$A" -- "$DEBATE" -n 2 --primary-gen=m353 --primary-crit=m353c topic
# B: DEBATE_ROLE_LOG_DIR, which debate.sh exports itself (generator with context).
h353_case 'B: DEBATE_ROLE_LOG_DIR, with context' "a probe
a probe
a run $R0" DEBATE_ROLE_LOG_DIR="$A" -- \
  "$DEBATE" -n 1 --context="$H/context.md" --primary-gen=m353r --primary-crit=m353c topic
# B2: the config changes after the preflight's probe; the role keeps what was checked.
h353_case 'B2: config changed after the preflight' "a probe
a probe
a run $R0" H353_REWRITE=1 -- "$DEBATE" -n 1 --primary-gen=m353m --primary-crit=m353c topic
assert_eq "$(jq -r '.models.m353m.command' "$H/run-models.json")" "$H/b/claude"
# H: a model id with a space reaches the role as one argument; split, the role
# would take model `m353` (stub b, and no arguments) instead. The argument shows
# the template is the full id's even if the checked command were passed.
h353_case 'H: model id with a space' "a probe
a probe
a run $R0 args=--m353-sp" -- "$DEBATE" -n 1 "--primary-gen=m353 sp" --primary-crit=m353c topic
# --- #371: a model id that echo would read as an option (-n, -e) or, under
# xpg_echo, as an escape (\c) is dispatched as written. Each case is run and
# recorded first, then all are compared, so code without the fix shows every
# case that fails. Model -n is stub a and -e stub b, so each probe names which
# model was checked; the run's arguments name which model's template ran.
M371_LABEL=()
M371_GOT=()
M371_WANT=()
m371_case() { # <label> <want calls> [h353_run args...]: record exit status and calls
  local label="$1" want="$2" rc
  shift 2
  : > "$H/calls"
  rc=$(h353_run "$@")
  M371_LABEL+=("$label")
  M371_GOT+=("rc=$rc
$(cat "$H/calls")")
  M371_WANT+=("rc=0
$want")
}
# J: not rotated, both arms of the non-rotated branch.
m371_case 'J: models -n and -e' "a probe
b probe
a probe
a run $R0 args=--m371-n
b probe
b run $R0 args=--m371-e" -- "$DEBATE" -n 2 --primary-gen=-n --primary-crit=-e topic
# K: rotated, all four arms. Preflight order: gen×gen, crit×crit, gen×crit, crit×gen.
m371_case 'K: models -n and -e, rotation' "a probe
b probe
b probe
a probe
a probe
a run $R0 args=--m371-n
b probe
b run $R0 args=--m371-e
b probe
b run $R0 args=--m371-e
a probe
a run $R0 args=--m371-n" -- "$DEBATE" -n 4 --rotate --primary-gen=-n --primary-crit=-e topic
# L: xpg_echo, which a caller's exported BASHOPTS turns on in bash 4.1 and later
# (3.2 has no BASHOPTS, so there this case passes without the fix too). The
# rotated transcript keeps the full id in its name and holds round 1's answer:
# debate.sh creates every round file empty before dispatch, so existing is not
# enough.
m371_case 'L: model m371\c, xpg_echo' "a probe
c probe
a probe
a run $R0 args=--m371-c
c probe
c run $R0" BASHOPTS=xpg_echo -- \
  "$DEBATE" -n 2 --rotate '--primary-gen=m371\c' --primary-crit=m353c topic
M371_LABEL+=('L: round 1 transcript')
# `|| :`: a missing transcript is recorded as sed's message, not an errexit
# before the comparison below reports J, K and L.
M371_GOT+=("$(sed -n 1p "$H/dlog/h353/latest-debate/round-1-gen-m371\\c.md" 2>&1 || :)")
M371_WANT+=('<!-- debate-round: 1 gen m371\c -->')
# --- #392: the rotation banner, the role wrappers' progress lines, the role-log
# header and the unknown-model diagnostics print a model id whole under xpg_echo
# (bash 4.1 and later; 3.2 has no BASHOPTS, so there these rows pass without the
# fix too). h353_run starts from env -i, so every run sets BASHOPTS itself. A
# captured value ends in `x`, so a line that lost its newline shows. Each capture
# that can find nothing is guarded with `|| :`: it is recorded, not an errexit.
D392="$H/dlog392/h353"
# M: rotated over four rounds, so the generator (round 1) and the critic (round 4)
# both run model m371\c, each in a role log of its own under a fresh log dir.
m371_case 'M: model m371\c, xpg_echo, rotation, 4 rounds' "a probe
c probe
c probe
a probe
a probe
a run $R0 args=--m371-c
c probe
c run $R0
c probe
c run $R0
a probe
a run $R0 args=--m371-c" BASHOPTS=xpg_echo DEBATE_LOG_DIR="$H/dlog392" -- \
  "$DEBATE" -n 4 --rotate '--primary-gen=m371\c' --primary-crit=m353c topic
M371_LABEL+=('M: rotation banner')
M371_GOT+=("$(grep '^Rotation:' "$H/out" || :; printf x)")
M371_WANT+=('Rotation: ON  ·  primary-gen=m371\c  primary-crit=m353c
x')
M371_LABEL+=('M: role wrappers running lines')
M371_GOT+=("$({ grep -E '^\[ask-(generator|critic)\] running \(' "$H/out" || :; } | LC_ALL=C sort; printf x)")
M371_WANT+=("$(printf '%s\n' \
  "[ask-critic] running (m353c) — monitor: tail -F $D392/latest-crit.log" \
  "[ask-critic] running (m371\\c) — monitor: tail -F $D392/latest-crit.log" \
  "[ask-generator] running (m353c) — monitor: tail -F $D392/latest-gen.log" \
  "[ask-generator] running (m371\\c) — monitor: tail -F $D392/latest-gen.log"; printf x)")
# The closing line names the role log it wrote: that path must be one of this
# run's role logs before the rest of the line is compared. Known limit: what
# debate.sh prints next starts with a newline, so a closing line that lost its
# own would still read as a line of its own here. The line after it is not
# checked: it reaches the file through the stdout pipeline, which can deliver
# the answer's tail after the wrapper's stderr line.
m392_closing_lines() {
  local line path kind
  { grep '^(log: ' "$H/out" || :; } | while IFS= read -r line; do
    path="${line#(log: }"
    path="${path%, rc=*}"
    case "$path" in
      "$D392"/gen-*.log) kind=gen ;;
      "$D392"/crit-*.log) kind=crit ;;
      *) kind="" ;;
    esac
    if [ -n "$kind" ] && [ -f "$path" ]; then
      printf '%s %s\n' "$kind" "${line##*, rc=}"
    else
      printf 'not a role log of this run: %s\n' "$line"
    fi
  done | LC_ALL=C sort
}
M371_LABEL+=('M: role wrappers closing lines')
M371_GOT+=("$(m392_closing_lines; printf x)")
M371_WANT+=("$(printf '%s\n' 'crit 0, model=m353c)' 'crit 0, model=m371\c)' \
  'gen 0, model=m353c)' 'gen 0, model=m371\c)'; printf x)")
for kind in gen crit; do
  M371_LABEL+=("M: $kind role-log headers")
  M371_GOT+=("$({ grep -h '^=== MODEL: ' "$D392"/"$kind"-*.log || :; } | LC_ALL=C sort; printf x)")
  M371_WANT+=("$(printf '%s\n' '=== MODEL: m353c ===' '=== MODEL: m371\c ==='; printf x)")
done
# N: not rotated, the other banner.
m371_case 'N: model m371\c, xpg_echo, no rotation' "a probe
a probe
a run $R0 args=--m371-c" BASHOPTS=xpg_echo -- \
  "$DEBATE" -n 1 '--primary-gen=m371\c' --primary-crit=m353c topic
M371_LABEL+=('N: rotation banner')
M371_GOT+=("$(grep '^Rotation:' "$H/out" || :; printf x)")
M371_WANT+=('Rotation: OFF (gen=m371\c, crit=m353c)
x')
# E1-E5: refused before anything starts; the whole output is the one diagnostic.
m392_refused() { # <label> <want line> [h353_run args...]
  local label="$1" want="$2" rc
  shift 2
  : > "$H/calls"
  rc=$(h353_run "$@")
  M371_LABEL+=("$label")
  M371_GOT+=("rc=$rc
$({ cat "$H/calls" "$H/out" 2>&1 || :; }; printf x)")
  M371_WANT+=("rc=2
$want
x")
}
m392_refused 'E1: unknown generator x392\c' \
  "primary-gen: unknown model 'x392\\c' (run: agent-team-models list)" \
  BASHOPTS=xpg_echo -- "$DEBATE" -n 1 '--primary-gen=x392\c' --primary-crit=m353c topic
m392_refused 'E2: unknown critic x392\c' \
  "primary-crit: unknown model 'x392\\c' (run: agent-team-models list)" \
  BASHOPTS=xpg_echo -- "$DEBATE" -n 1 --primary-gen=m353c '--primary-crit=x392\c' topic
m392_refused 'E3: one model m371\c for both roles' \
  'primary-gen and primary-crit must differ (both = m371\c)' \
  BASHOPTS=xpg_echo -- "$DEBATE" -n 1 '--primary-gen=m371\c' '--primary-crit=m371\c' topic
m392_refused 'E4: ask-generator.sh, unknown model x392\c' \
  "ask-generator: unknown model 'x392\\c' (run: agent-team-models list)" \
  BASHOPTS=xpg_echo -- "$ROOT/debate-conductor/lib/ask-generator.sh" --model 'x392\c' question
m392_refused 'E5: ask-critic.sh, unknown model x392\c' \
  "ask-critic: unknown model 'x392\\c' (run: agent-team-models list)" \
  BASHOPTS=xpg_echo -- "$ROOT/debate-conductor/lib/ask-critic.sh" --model 'x392\c' focus
# --- #416: the debate diagnostics that still printed a model id, or a path that
# holds one, with echo print it whole under xpg_echo (bash 4.1 and later; 3.2 has
# no BASHOPTS, so there these rows pass without the fix too). Recorded into the
# #371 arrays, compared below.
# Stub f answers the login probe and fails a run.
mkdir -p "$H/f416"
cat > "$H/f416/claude" <<STUB
#!/usr/bin/env bash
if [ "\${1-}" = auth ]; then printf 'f probe\n' >> "$H/calls"; printf '{"loggedIn":true}\n'; exit 0; fi
cat > /dev/null
printf 'f run\n' >> "$H/calls"
exit 1
STUB
chmod +x "$H/f416/claude"
jq --arg a "$A" --arg f "$H/f416/claude" --arg miss "$H/missing416\\c/claude" '.models += {
    "x416\\c":{command:$miss, prompt_via:"stdin", args:[]},
    "f416\\c":{command:$f, prompt_via:"stdin", args:[]},
    "n416\\c":{command:$a, prompt_via:"stdin", args:[], final_args:["--final416", "{final}"]}}' \
  "$H/models.json" > "$H/models.tmp" && mv "$H/models.tmp" "$H/models.json"
# P1: host.sh's preflight names a command it cannot find, and the model.
# grep ends every line it prints with a newline, so whether $H/out itself ends
# in one (a cut last line would not) is recorded as its own line.
m416_lines() { # <label> <pattern> <want lines>: whole lines of $H/out matching pattern
  M371_LABEL+=("$1")
  M371_GOT+=("$({ grep -E "$2" "$H/out" || :; }
printf 'last byte %s\n' "$(tail -c 1 "$H/out" | od -An -tx1 | tr -d ' ')"; printf x)")
  M371_WANT+=("$3
last byte 0a
x")
}
: > "$H/calls"
rc=$(h353_run BASHOPTS=xpg_echo -- "$DEBATE" -n 1 '--primary-gen=x416\c' --primary-crit=m353c topic)
M371_LABEL+=('P1: preflight, command not found: status')
M371_GOT+=("rc=$rc")
M371_WANT+=('rc=2')
m416_lines 'P1: preflight, command not found' '^debate-conductor: CLI not found' \
  "debate-conductor: CLI not found: $H/missing416\\c/claude (model=x416\\c)"
# P2: ask-critic.sh names a research file it cannot find.
: > "$H/calls"
rc=$(h353_run BASHOPTS=xpg_echo -- "$ROOT/debate-conductor/lib/ask-critic.sh" --model m353c \
  --with-research "$H/none416\\c.md" focus)
M371_LABEL+=('P2: ask-critic.sh, research file not found: status')
M371_GOT+=("rc=$rc")
M371_WANT+=('rc=2')
m416_lines 'P2: ask-critic.sh, research file not found' '^error: research file' \
  "error: research file not found: $H/none416\\c.md"
# P3: row M's critic in round 2 reviewed round 1's rotated transcript, whose name
# holds the generator's id m371\c; the role log's header names it whole, and the
# next line is the response marker. Both paths are in row M's debate directory.
P3_DIR="$(readlink "$D392/latest-debate" || :)"
P3_DIR="$D392/${P3_DIR##*/}"
M371_LABEL+=('P3: critic role-log research header')
M371_GOT+=("$(for f in "$D392"/crit-*.log; do
  awk '/^=== RESEARCH FILE: / { h = $0; getline; print h; print $0 }' "$f"
done | LC_ALL=C sort; printf x)")
M371_WANT+=("$(printf '%s\n' "=== RESEARCH FILE: $P3_DIR/round-1-gen-m371\\c.md ===" \
  "=== RESEARCH FILE: $P3_DIR/round-3-gen-m353c.md ===" '=== RESPONSE ===' '=== RESPONSE ===' | LC_ALL=C sort; printf x)")
# P4: a continue that finds the generator's id only in a round marker says so.
: > "$H/calls"
rc=$(h353_run BASHOPTS=xpg_echo DEBATE_LOG_DIR="$H/dlog416" -- \
  "$DEBATE" -n 1 '--primary-gen=m371\c' --primary-crit=m353c topic)
P4_DIR="$H/dlog416/h353/latest-debate"
rm -f "$P4_DIR/models.json"
: > "$H/calls"
rc="$rc $(h353_run BASHOPTS=xpg_echo DEBATE_LOG_DIR="$H/dlog416" CLAUDE_CLI="$H/c/claude" -- \
  "$DEBATE" --continue-from "$P4_DIR" -n 1 topic)"
M371_LABEL+=('P4: partial continue: status and calls')
M371_GOT+=("rc=$rc
$(cat "$H/calls")")
# The defaulted critic is the built-in claude, through CLAUDE_CLI (stub c).
M371_WANT+=("rc=0 0
c probe
c probe
c run $R0 args=-p")
m416_lines 'P4: partial continue models' '^debate: no complete models.json' \
  'debate: no complete models.json; partial continue models available (generator=m371\c, critic=default); unresolved roles use current model defaults'
# P5: answer.sh names a model that failed.
: > "$H/calls"
rc=$(h353_run BASHOPTS=xpg_echo -- "$DEBATE" -n 1 '--primary-gen=f416\c' --primary-crit=m353c topic)
M371_LABEL+=('P5: failed model: status')
M371_GOT+=("rc=$rc")
M371_WANT+=('rc=1')
m416_lines 'P5: failed model' '^debate-answer: model ' \
  "debate-answer: model 'f416\\c' failed (rc=1; 3=not started: unknown model, bad or unreadable template, or a prompt too large for one argument; 5=no answer; 6=capture failure)"
# P6: answer.sh names a native-capture model that left no final file.
: > "$H/calls"
rc=$(h353_run BASHOPTS=xpg_echo -- "$DEBATE" -n 1 '--primary-gen=n416\c' --primary-crit=m353c topic)
M371_LABEL+=('P6: no final file: status')
M371_GOT+=("rc=$rc")
M371_WANT+=('rc=5')
m416_lines 'P6: no final file' "^debate-answer: model 'n416" \
  "debate-answer: model 'n416\\c' exited 0 but wrote no final-answer file; check CLI native-capture support and ensure *_CLI wrappers forward all arguments
debate-answer: model 'n416\\c' failed (rc=5; 3=not started: unknown model, bad or unreadable template, or a prompt too large for one argument; 5=no answer; 6=capture failure)"
i=0
FAILED=0
while [ "$i" -lt "${#M371_LABEL[@]}" ]; do
  if [ "${M371_GOT[i]}" = "${M371_WANT[i]}" ]; then
    PASS=$((PASS + 1))
  else
    printf 'FAIL: %s:\n--- expected\n%s\n--- got\n%s\n' "${M371_LABEL[i]}" "${M371_WANT[i]}" "${M371_GOT[i]}" >&2
    FAILED=$((FAILED + 1))
  fi
  i=$((i + 1))
done
assert_eq "$FAILED" 0
# --- #391: the round-1 context reaches the generator, and the role logs record
# the query, context and focus, as written, not as echo prints them. Recorded
# first, compared after, as for #371. Generator m353m is stub a, critic m353c
# stub c; each stub keeps the prompt it read on stdin.
M391_LABEL=()
M391_GOT=()
M391_WANT=()
m391_record() { # <label> <want> <got>
  M391_LABEL+=("$1")
  M391_WANT+=("$2")
  M391_GOT+=("$3")
}
# m391_between <first line> <end> <file>: the lines after the first line equal to
# <first line>, up to the next line that is <end> (or, for an <end> ending in a
# space, starts with it), then `<end>` — only when that line was found, so a
# block cut short does not compare equal, and blank lines before it count. A
# missing file is recorded as awk's message (`|| :`, as for #371's transcript).
M391_END='
<end>'
m391_between() {
  awk -v a="$1" -v b="$2" '
    on && ($0 == b || (b ~ / $/ && index($0, b) == 1)) { print "<end>"; exit }
    on { print }
    $0 == a { on = 1 }' "$3" 2>&1 || :
}
# M: xpg_echo, which a caller's exported BASHOPTS turns on in bash 4.1 and later
# (3.2 has no BASHOPTS, so there this case passes without the fix too). Under it
# echo rewrites \n and \t and stops at \c.
M391_CTX='see C:\new\c and more
next\tline'
M391_TOPIC='t391 \c tail'
printf '%s\n' "$M391_CTX" > "$H/context-391m.md"
: > "$H/stdin-a"
rc=$(h353_run BASHOPTS=xpg_echo -- "$DEBATE" -n 2 --context="$H/context-391m.md" \
  --primary-gen=m353m --primary-crit=m353c "$M391_TOPIC")
m391_record 'M: rc' 'rc=0' "rc=$rc"
m391_record 'M: generator prompt context' "$M391_CTX$M391_END" \
  "$(m391_between '<user_context>' '</user_context>' "$H/stdin-a")"
m391_record 'M: generator log query' "Topic: $M391_TOPIC. Produce an initial substantive draft.$M391_END" \
  "$(m391_between '=== QUERY ===' '=== STDIN CONTEXT ===' "$H/dlog/h353/latest-gen.log")"
m391_record 'M: generator log context' "$M391_CTX$M391_END" \
  "$(m391_between '=== STDIN CONTEXT ===' '=== RESPONSE ===' "$H/dlog/h353/latest-gen.log")"
m391_record 'M: critic log focus' \
  "Topic: $M391_TOPIC. Critique the latest Generator draft adversarially. Focus on weaknesses, missed cases, and better alternatives.$M391_END" \
  "$(m391_between '=== FOCUS ===' '=== RESEARCH FILE: ' "$H/dlog/h353/latest-crit.log")"
# N: a context that is only option letters, which echo reads as options and
# prints nothing for, in every bash — so on bash 3.2 too this case sees both the
# context debate.sh hands over and the copy the generator's role log keeps.
printf '%s\n' -n > "$H/context-391n.md"
: > "$H/stdin-a"
rc=$(h353_run -- "$DEBATE" -n 1 --context="$H/context-391n.md" \
  --primary-gen=m353m --primary-crit=m353c t391n)
m391_record 'N: rc' 'rc=0' "rc=$rc"
m391_record 'N: generator prompt context' "-n$M391_END" \
  "$(m391_between '<user_context>' '</user_context>' "$H/stdin-a")"
m391_record 'N: generator log context' "-n$M391_END" \
  "$(m391_between '=== STDIN CONTEXT ===' '=== RESPONSE ===' "$H/dlog/h353/latest-gen.log")"
i=0
FAILED=0
while [ "$i" -lt "${#M391_LABEL[@]}" ]; do
  if [ "${M391_GOT[i]}" = "${M391_WANT[i]}" ]; then
    PASS=$((PASS + 1))
  else
    printf 'FAIL: %s:\n--- expected\n%s\n--- got\n%s\n' "${M391_LABEL[i]}" "${M391_WANT[i]}" "${M391_GOT[i]}" >&2
    FAILED=$((FAILED + 1))
  fi
  i=$((i + 1))
done
assert_eq "$FAILED" 0
# I: ids that differ only in case stay two models under nocasematch, which a
# caller's exported BASHOPTS turns on in bash 4.1 and later (3.2 has no BASHOPTS).
h353_case 'I: case-only pair, nocasematch' "a probe
d probe
d probe
a probe
a probe
a run $R0
d probe
d run $R0
d probe
d run $R0
a probe
a run $R0" BASHOPTS=nocasematch -- \
  "$DEBATE" -n 4 --rotate --primary-gen=m353n --primary-crit=M353N topic
# C: rotation, gen m353 (CONVERGED) and crit m353k (TOPIC, which debate.sh sets
# to the topic). Preflight order: gen×gen, crit×crit, gen×crit, crit×gen.
h353_case 'C: rotation' "a probe
f probe
f probe
a probe
a probe
a run $R0
f probe
f run $R0
f probe
f run $R0
a probe
a run $R0" CONVERGED="$A" TOPIC="$H/f/claude" -- \
  "$DEBATE" -n 4 --rotate --primary-gen=m353 --primary-crit=m353k topic
# C2: CRITIC_CLI wins for both models in the critic role only.
D="$H/d/claude"
R1="R=unset G=unset C=$D"
h353_case 'C2: rotation, CRITIC_CLI' "a probe
d probe
f probe
d probe
a probe
a run $R1
d probe
d run $R1
f probe
f run $R1
d probe
d run $R1" CONVERGED="$A" TOPIC="$H/f/claude" CRITIC_CLI="$D" -- \
  "$DEBATE" -n 4 --rotate --primary-gen=m353 --primary-crit=m353k topic
# D: a rotated debate continued with other values: rounds 3 and 4 run what the
# continuation's own preflight checked.
h353_case 'D: rotation, first two rounds' "a probe
f probe
a probe
a run $R0
f probe
f run $R0" CONVERGED="$A" TOPIC="$H/f/claude" -- \
  "$DEBATE" -n 2 --rotate --primary-gen=m353 --primary-crit=m353k topic
DDIR=$(cd "$H/dlog/h353/latest-debate" && pwd -P)
h353_case 'D: continued' "h probe
g probe
h probe
h run $R0
g probe
g run $R0" CONVERGED="$H/g/claude" TOPIC="$H/h/claude" -- "$DEBATE" -n 2 --continue-from="$DDIR" topic
# G: the role wrappers themselves. The checked value wins over the model's
# command, and the CLI does not inherit REGISTRY_CMD_OVERRIDE, whether the caller
# exported one or the wrapper runs with allexport.
for wrapper in ask-generator ask-critic; do
  for flags in '' -a; do
    h353_case "G: $wrapper ${flags:-plain}" "a probe
a run $R0" REGISTRY_CMD_OVERRIDE="$H/e/claude" -- \
      /bin/bash $flags "$ROOT/debate-conductor/lib/$wrapper.sh" --checked-cli "$A" --model m353c q
  done
  # F: the option needs a non-empty value, once; nothing is started otherwise.
  for form in omitted empty twice; do
    : > "$H/calls"
    case $form in
      omitted) rc=$(h353_run -- "$ROOT/debate-conductor/lib/$wrapper.sh" --model m353c --checked-cli) ;;
      empty) rc=$(h353_run -- "$ROOT/debate-conductor/lib/$wrapper.sh" --model m353c --checked-cli '' q) ;;
      twice) rc=$(h353_run -- "$ROOT/debate-conductor/lib/$wrapper.sh" --model m353c \
               --checked-cli "$A" --checked-cli "$A" q) ;;
    esac
    assert_eq "$rc" 2
    if [ "$form" = twice ]; then
      assert_eq "$(cat "$H/out")" "$wrapper: --checked-cli given twice"
    else
      assert_eq "$(cat "$H/out")" "$wrapper: --checked-cli requires a command"
    fi
    assert_eq "$(cat "$H/calls")" ''
  done
done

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

smoke_done 75-env-command
