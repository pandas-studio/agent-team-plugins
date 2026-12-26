#!/usr/bin/env bash
# agent-team-models — inspect and manage the shared model registry config.
#
# VENDORED COPY. Canonical source: dev-trio/bin/agent-team-models.sh, copied
# byte-for-byte into debate-conductor/bin/. Both operate on the SAME shared
# config file, so it does not matter which plugin's copy you run.
#
# Subcommands:
#   list                          show all models + role bindings
#   show <model-id>               show one model definition (+ resolved binary)
#   doctor                        validate config; report unresolved roles/binaries
#   preset add <name>             install a named preset (e.g. kimi-code)
#   add  <id> --command <cmd> [--env-command VAR] [--stdin] [--arg A ...] [--final-arg A ...]
#   edit <id> [--command ...] [--env-command ...] [--stdin|--argv] [--arg ...] [--final-arg ...]
#
# --stdin: the CLI reads its prompt on stdin, so no template holds {prompt}
# (prompt_via "stdin"; see lib/registry.sh). --argv switches back.
#   remove <id> [--force --fallback <model-id>]
#   set-role <plugin.role> <model-id>
#
# Config file: $AGENT_TEAM_MODELS_CONFIG, else
#              ${XDG_CONFIG_HOME:-$HOME/.config}/agent-team-plugins/models.json
set -euo pipefail
# Restore bash's default IFS before anything else runs (#455, #458). A fresh
# bash never imports IFS from the environment, but a BASH_ENV file runs first
# and can set it, and under an empty IFS every unquoted expansion stops
# splitting. A readonly IFS is refused: the probe runs in a subshell because the
# assignment alone does not report it reliably (measured: under set -e it kills
# the script with rc 1, without -e the script goes on with the empty IFS).
( IFS=x ) 2>/dev/null || { echo "agent-team-models: IFS is readonly; refusing to run" >&2 || :; exit 2; }
IFS=$' \t\n'
# The caller's environment as it was when this script started, read by
# registry_env_value (lib/registry.sh) for a model's env_command (#317, #331):
# by the time the CLI is resolved this script has assigned variables of its own
# and the registry functions declare locals (`id`, `cmd`, …), so a live
# `${!name}` would return those whenever the names coincide. Defined and run
# here, before any assignment but the IFS reset above (IFS itself is never
# recorded) and before anything is loaded.
#
# Two indexed arrays, _REGISTRY_ENV_NAMES and _REGISTRY_ENV_VALUES: bash never
# passes an array to a child, even under `set -a`, and never imports one, so a
# planted scalar of either name cannot pass for a snapshot. The function names
# no other variable: the names arrive as positional parameters, the flags last.
# Skipped: _, IFS, SHELLOPTS and BASHOPTS, which bash keeps itself (it never
# takes IFS from the environment, and the other two follow the flags this
# changes); and the names whose value bash sets or rewrites at startup, so the
# copy would hold bash's value and not the caller's. That list is the union
# measured on bash 3.2.57, 4.4.23, 5.2.37 and 5.3.20, running a script as a
# user and as root (PS4 is rewritten only for root, on 4.4 and later). It is
# skipped on every version, also where a name happens to survive.
# BASH_VERSINFO, PS1 and PS2 never reach the copy, and OLDPWD does not on
# bash 3.2; bash 4.4 and later keep a caller's OLDPWD that names an existing
# directory, and then the copy holds that value.
# Limit: under `bash -a` the shell's own variables are exported before this
# runs, so those not listed here (HOSTTYPE, PPID, …) are copied like the
# caller's.
# The same function is in every entry point that resolves a model's CLI;
# tests/smoke-hardening/75-env-command.sh checks that the copies are identical.
dev_trio_env_snapshot() {
  # Off for the copy, back on after it: a trace shows names, never values.
  case $1 in *x*) set +x ;; esac
  case $1 in *f*) ;; *) set -f ;; esac
  local IFS='
'
  # One name per line, identifiers only: bash 3.2 also lists `X-Y` (and `${!1}`
  # on it would end the script under set -e) and a name holding a newline,
  # which -X drops before the split could make two names of it. builtin, so an
  # exported function of that name is not run. Characters are listed, not
  # ranged: a range follows the locale's collation.
  # shellcheck disable=SC2046  # split on newlines only, with globbing off
  set -- $(builtin compgen -e \
    -X '*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_]*') "$1"
  unset -v _REGISTRY_ENV_NAMES _REGISTRY_ENV_VALUES
  _REGISTRY_ENV_NAMES=()
  _REGISTRY_ENV_VALUES=()
  while [ "$#" -gt 1 ]; do
    # Exact comparisons, not case patterns: nocasematch would drop `ifs`.
    # `_` is bash's last argument, rewritten by every command.
    if [ -n "$1" ] && [ "$1" != _ ] && [ "$1" != IFS ] && [ "$1" != SHELLOPTS ] \
       && [ "$1" != BASHOPTS ] && [ "$1" != _REGISTRY_ENV_NAMES ] \
       && [ "$1" != _REGISTRY_ENV_VALUES ] \
       && [ "$1" != PWD ] && [ "$1" != SHLVL ] && [ "$1" != OPTIND ] && [ "$1" != OPTERR ] \
       && [ "$1" != BASH ] && [ "$1" != BASH_VERSION ] && [ "$1" != BASHPID ] \
       && [ "$1" != BASH_ARGV0 ] && [ "$1" != BASH_SUBSHELL ] && [ "$1" != BASH_COMMAND ] \
       && [ "$1" != BASH_MONOSECONDS ] && [ "$1" != EPOCHSECONDS ] \
       && [ "$1" != EPOCHREALTIME ] && [ "$1" != SRANDOM ] && [ "$1" != RANDOM ] \
       && [ "$1" != SECONDS ] && [ "$1" != LINENO ] && [ "$1" != HISTCMD ] \
       && [ "$1" != COMP_WORDBREAKS ] && [ "$1" != PS4 ]; then
      case $1 in
        [0123456789]*) ;;
        *)
          _REGISTRY_ENV_NAMES+=("$1")
          _REGISTRY_ENV_VALUES+=("${!1-}")
          ;;
      esac
    fi
    shift
  done
  case $1 in *f*) ;; *) set +f ;; esac
  case $1 in *x*) set -x ;; esac
}
dev_trio_env_snapshot "$-"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_REGISTRY_LIB="$SCRIPT_DIR/../lib/registry.sh"
[ -f "$_REGISTRY_LIB" ] || { echo "agent-team-models: registry.sh not found at $_REGISTRY_LIB" >&2; exit 1; }
# shellcheck source=../lib/registry.sh
. "$_REGISTRY_LIB" || { echo "agent-team-models: failed to load registry.sh (jq missing?)" >&2; exit 2; }
unset _REGISTRY_LIB

PROG="agent-team-models"
CONFIG="$(registry_config_file)"

die() { printf '%s: %s\n' "$PROG" "$*" >&2; exit 2; }

usage() {
  cat <<EOF
Usage: $PROG <command> [args]

  list                         show all models and role bindings
  show <model-id>              show one model definition + resolved binary
  doctor                       validate the config and report problems
  preset add <name>            install a preset ($(registry_preset_names | tr '\n' ' '))
  add <id> --command <cmd> [--env-command VAR] [--stdin] [--arg A ...] [--final-arg A ...]
  edit <id> [--command ...] [--env-command ...] [--stdin|--argv] [--arg ...] [--final-arg ...]

  --stdin  the CLI reads its prompt on stdin; templates carry no {prompt}
  remove <id> [--force --fallback <model-id>]
  set-role <plugin.role> <model-id>

Config file: $CONFIG
Roles: $(registry_known_roles | tr '\n' ' ')
EOF
}

# Write stdin (full config JSON) to the config file atomically, after validating.
_cfg_save() {
  local json dir tmp
  json="$(cat)"
  printf '%s' "$json" | jq -e . >/dev/null 2>&1 || die "refusing to write invalid JSON to $CONFIG"
  dir="$(dirname "$CONFIG")"
  mkdir -p "$dir"
  tmp="$CONFIG.tmp.$$"
  printf '%s\n' "$json" > "$tmp"
  mv "$tmp" "$CONFIG"
}

# Refuse to mutate a config that exists but is malformed: invalid JSON, or a
# shape the registry refuses (#133). Reads refuse it too, so a write could
# only be built from nothing and would drop every custom model and binding.
_cfg_require_valid() {
  local problem
  [ -e "$CONFIG" ] || return 0
  problem="$(_registry_config_problem "$CONFIG")"
  [ -z "$problem" ] || die "config $problem; fix or move it before changing it: $CONFIG"
}

# Echo a JSON array built from the given argv (empty -> []), set -u safe.
# Built element-by-element rather than via `jq --args` because jq still parses
# a positional that looks like an option (e.g. an "--output-last-message" arg)
# as a jq flag, which both corrupts the array and is a security-relevant footgun.
_args_to_json() {
  local out='[]' a
  for a in "$@"; do
    out="$(jq -nc --argjson acc "$out" --arg x "$a" '$acc + [$x]')"
  done
  printf '%s' "$out"
}

# Refuse to save a definition the registry would refuse to run: the same
# registry_check_def that registry_run and doctor apply.
_check_def() {
  local why
  why="$(registry_check_def "$1" "$2" 2>&1)" || die "${why#registry: }"
}

_role_source() {
  # Echo a human label for where a role binding currently comes from.
  local key="$1" envname bound
  envname="$(_registry_role_envname "$key")"
  if _legacy_generator "$key"; then
    printf 'env DEBATE_PRIMARY_GEN'
  elif [ -n "$envname" ] && [ -n "${!envname:-}" ]; then
    printf 'env %s' "$envname"
  elif ! bound="$(registry_config_role "$key")"; then
    printf '?'
  elif [ -n "$bound" ]; then
    printf 'config'
  else
    printf 'built-in default'
  fi
}

# The model a role runs when no flag names one: registry_resolve_role plus the
# two rules debate-conductor adds to it (its lib/host.sh; not loaded here, since
# this CLI also ships in dev-trio): the legacy DEBATE_PRIMARY_GEN, and the two
# aliases of a model id. The host-dependent defaults are not applied: this CLI
# mostly runs in a terminal, where no host is known. _role_label names them.
_role_model() {
  local key="$1" model known=0
  if _legacy_generator "$key"; then
    model="$DEBATE_PRIMARY_GEN"
  else
    model="$(registry_resolve_role "${key%.*}" "${key#*.}" "")" || return 3
  fi
  # Keyed on the plugin first: an unknown id may itself hold a ":".
  case "$key" in
    debate-conductor.*)
      case "$model" in
        antigravity) _model_absent "$model" || known=$?; [ "$known" != 0 ] || model=agy ;;
        kimi)
          _model_absent "$model" || known=$?
          if [ "$known" = 0 ]; then
            # Without the preset the name stays, and is reported as unknown.
            _model_absent kimi-code || known=$?
            [ "$known" != 1 ] || model=kimi-code
          fi ;;
      esac
      [ "$known" != 3 ] || return 3 ;;
  esac
  printf '%s\n' "$model"
}

# rc 0 absent, 1 present, 3 when the registry cannot tell.
_model_absent() {
  registry_model_exists "$1" 2>/dev/null || case $? in 1) return 0 ;; *) return 3 ;; esac
  return 1
}

_legacy_generator() {
  [ "$1" = debate-conductor.generator ] && [ -z "${DEBATE_GENERATOR_MODEL:-}" ] &&
    [ -n "${DEBATE_PRIMARY_GEN:-}" ]
}

# _role_source, with the hosts under which a built-in default is another model
# (#493). A test compares this table with what the plugins' resolvers answer.
_role_label() {
  local src
  src="$(_role_source "$1")"
  if [ "$src" = "built-in default" ]; then
    case "$1" in
      dev-trio.reviewer) src="$src; Codex host: claude" ;;
      debate-conductor.generator) src="$src; Antigravity host: claude" ;;
      debate-conductor.critic) src="$src; varies by host and generator, see below" ;;
      ralph-trio.planner|spec-trio.planner) src="$src; Codex host: codex-plan" ;;
      ralph-trio.worker|ralph-trio.coder|spec-trio.coder) src="$src; Codex host: codex-write" ;;
    esac
  fi
  printf '%s' "$src"
}

_critic_defaults() {
  echo
  echo "  debate-conductor.critic, built-in default by host:"
  echo "    Claude host: codex, or agy when the generator is codex"
  echo "    Codex host: claude, or agy when the generator is claude or claude-write"
  echo "    Antigravity host: codex, or claude when the generator is codex"
}

cmd_list() {
  if [ -e "$CONFIG" ]; then
    echo "Config: $CONFIG (present)"
  else
    echo "Config: $CONFIG (not created yet — built-in defaults in effect)"
  fi
  echo
  echo "Models:"
  local id origin cmd ids
  # Captured first: a failed enumeration (a malformed config) must stop here,
  # not print an empty list (#133).
  ids="$(registry_list_model_ids)" || exit 3
  for id in $ids; do
    # registry_resolve_command below reads the env_command value from the entry
    # snapshot taken at the top, so no variable of this script stands in for it.
    if registry_model_is_builtin "$id"; then
      origin="built-in"
    else
      case "$?" in 1) origin="user" ;; *) origin="?" ;; esac
    fi
    cmd="$(registry_resolve_command "$id" 2>/dev/null || echo '?')"
    if registry_has_final "$id"; then
      printf '  %-16s %-9s binary=%-10s (native final-capture)\n' "$id" "[$origin]" "$cmd"
    else
      case "$?" in
        1) printf '  %-16s %-9s binary=%s\n' "$id" "[$origin]" "$cmd" ;;
        *) printf '  %-16s %-9s binary=%-10s (final-capture=?)\n' "$id" "[$origin]" "$cmd" ;;
      esac
    fi
  done
  echo
  echo "Roles:"
  local key resolved src critic_default=0
  while IFS= read -r key; do
    resolved="$(_role_model "$key" 2>/dev/null || echo '?')"
    src="$(_role_label "$key")"
    case "$key:$src" in debate-conductor.critic:built-in*) critic_default=1 ;; esac
    printf '  %-30s -> %-12s (%s)\n' "$key" "$resolved" "$src"
  done < <(registry_known_roles)
  [ "$critic_default" = 0 ] || _critic_defaults
}

cmd_show() {
  local id="${1:-}"
  [ -n "$id" ] || die "usage: $PROG show <model-id>"
  local rc=0
  registry_model_exists "$id" || rc=$?
  # rc 3: the registry already said why (a malformed config).
  [ "$rc" != 3 ] || exit 3
  [ "$rc" = 0 ] || die "unknown model '$id' (run: $PROG list)"
  _registry_model_def "$id" | jq .
  printf 'resolved binary: %s\n' "$(registry_resolve_command "$id" 2>/dev/null || echo '?')"
}

cmd_doctor() {
  local failed=0
  echo "$PROG doctor"
  echo

  echo "1. Config file"
  local problem
  if [ -e "$CONFIG" ]; then
    problem="$(_registry_config_problem "$CONFIG")"
    if [ -z "$problem" ]; then
      echo "  [ok]   $CONFIG (valid JSON)"
    else
      echo "  [FAIL] $CONFIG: config $problem"
      failed=1
    fi
  else
    echo "  [ok]   $CONFIG not present — built-in defaults in effect"
  fi

  echo
  echo "2. Models"
  local id cmd path why ids=""
  if ! ids="$(registry_list_model_ids 2>/dev/null)"; then
    echo "  [FAIL] models cannot be listed while the config is malformed"; failed=1
  fi
  for id in $ids; do
    # The definition first: resolving the command checks it too, and would
    # hide the reason behind "no resolvable command".
    if ! why="$(registry_check_model "$id" 2>&1)"; then
      printf '  [FAIL] %s: %s\n' "$id" "${why#registry: }"; failed=1; continue
    fi
    cmd="$(registry_resolve_command "$id" 2>/dev/null || echo '')"
    if [ -z "$cmd" ]; then
      printf '  [FAIL] %s has no resolvable command\n' "$id"; failed=1; continue
    fi
    # An executable file on PATH, not a shell function of that name (#370).
    if path="$(registry_command_path "$cmd")"; then
      printf '  [ok]   %s -> %s (%s)\n' "$id" "$cmd" "$path"
    else
      printf '  [warn] %s -> %s (not on PATH; set its env override or install it)\n' "$id" "$cmd"
    fi
  done

  echo
  echo "3. Roles"
  local key resolved src critic_default=0
  while IFS= read -r key; do
    resolved="$(_role_model "$key" 2>/dev/null || echo '')"
    src="$(_role_label "$key")"
    case "$key:$src" in debate-conductor.critic:built-in*) critic_default=1 ;; esac
    if [ -z "$resolved" ]; then
      echo "  [FAIL] $key does not resolve to any model"; failed=1; continue
    fi
    if registry_model_exists "$resolved"; then
      printf '  [ok]   %s -> %s (%s)\n' "$key" "$resolved" "$src"
    else
      printf '  [FAIL] %s -> %s (%s) — no such model\n' "$key" "$resolved" "$src"; failed=1
    fi
  done < <(registry_known_roles)
  [ "$critic_default" = 0 ] || _critic_defaults

  echo
  if [ "$failed" = "1" ]; then
    echo "$PROG doctor: FAILED"
    return 1
  fi
  echo "$PROG doctor: OK"
}

cmd_preset() {
  local sub="${1:-}"; shift || true
  case "$sub" in
    add)
      local name="${1:-}"
      [ -n "$name" ] || die "usage: $PROG preset add <name>  (available: $(registry_preset_names | tr '\n' ' '))"
      local preset
      preset="$(_registry_preset_json "$name")" || die "unknown preset '$name' (available: $(registry_preset_names | tr '\n' ' '))"
      # Each read is captured and checked: a failed one would otherwise skip the
      # validation below and save the preset unchecked.
      local pid ids def
      ids="$(printf '%s' "$preset" | jq -r 'keys[]' 2>/dev/null)" || die "cannot read the models of preset '$name'"
      if [ -n "$ids" ]; then
        while IFS= read -r pid; do
          def="$(printf '%s' "$preset" | jq -c --arg id "$pid" '.[$id]' 2>/dev/null)" ||
            die "cannot read model '$pid' of preset '$name'"
          _check_def "$pid" "$def"
        done <<< "$ids"
      fi
      _registry_config_json | jq --argjson p "$preset" '.models = (.models + $p)' | _cfg_save
      echo "preset '$name' added -> models: $(printf '%s' "$preset" | jq -r 'keys | join(", ")')"
      echo "config: $CONFIG"
      ;;
    *) die "usage: $PROG preset add <name>" ;;
  esac
}

cmd_add() {
  local id="${1:-}"; shift || true
  [ -n "$id" ] || die "usage: $PROG add <id> --command <cmd> [--env-command VAR] [--stdin] [--arg A ...] [--final-arg A ...]"
  local builtin_rc=0
  registry_model_is_builtin "$id" || builtin_rc=$?
  case "$builtin_rc" in
    0) die "'$id' is a built-in model; pick a different id (built-ins cannot be redefined via add)" ;;
    1) ;;
    *) exit 2 ;;  # the registry already said why
  esac
  local command="" envcmd="" via="" args=() finals=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --stdin)        via=stdin; shift ;;
      --command)      command="${2?--command requires a value}"; shift 2 ;;
      --command=*)    command="${1#--command=}"; shift ;;
      --env-command)  envcmd="${2?--env-command requires a value}"; shift 2 ;;
      --env-command=*) envcmd="${1#--env-command=}"; shift ;;
      --arg)          args+=("${2?--arg requires a value}"); shift 2 ;;
      --final-arg)    finals+=("${2?--final-arg requires a value}"); shift 2 ;;
      *) die "add: unexpected argument: $1" ;;
    esac
  done
  [ -n "$command" ] || die "add: --command is required"
  if [ "${#args[@]}" -eq 0 ]; then
    if [ "$via" = stdin ]; then
      args=(-p)
      echo "$PROG: note: no --arg given; defaulting args to: -p (prompt on stdin)" >&2
    else
      args=(-p "{prompt}")
      echo "$PROG: note: no --arg given; defaulting args to: -p {prompt}" >&2
    fi
  fi
  local args_json finals_json def
  args_json="$(_args_to_json "${args[@]}")"
  if [ "${#finals[@]}" -gt 0 ]; then finals_json="$(_args_to_json "${finals[@]}")"; else finals_json='[]'; fi
  def="$(jq -n \
    --arg cmd "$command" \
    --arg env "$envcmd" \
    --arg via "$via" \
    --argjson args "$args_json" \
    --argjson finals "$finals_json" \
    '{ command: $cmd }
     + ( if $env != "" then { env_command: $env } else {} end )
     + ( if $via != "" then { prompt_via: $via } else {} end )
     + { args: $args }
     + ( if ($finals | length) > 0 then { final_args: $finals } else {} end )')"
  _check_def "$id" "$def"
  _registry_config_json | jq --arg id "$id" --argjson def "$def" '.models[$id] = $def' | _cfg_save
  printf "model '%s' added\n" "$id"
  echo "config: $CONFIG"
}

cmd_edit() {
  local id="${1:-}"; shift || true
  [ -n "$id" ] || die "usage: $PROG edit <id> [--command ...] [--env-command ...] [--stdin|--argv] [--arg ...] [--final-arg ...]"
  local existing
  existing="$(_registry_config_json | jq -c --arg id "$id" '.models[$id] // null')"
  [ "$existing" != "null" ] || die "'$id' is not a user-defined model (use '$PROG add' to create it; built-ins cannot be edited)"
  local set_command=0 set_env=0 command="" envcmd="" via="" args=() finals=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --stdin)         via=stdin; shift ;;
      --argv)          via=argv; shift ;;
      --command)       command="${2?--command requires a value}"; set_command=1; shift 2 ;;
      --command=*)     command="${1#--command=}"; set_command=1; shift ;;
      --env-command)   envcmd="${2?--env-command requires a value}"; set_env=1; shift 2 ;;
      --env-command=*) envcmd="${1#--env-command=}"; set_env=1; shift ;;
      --arg)           args+=("${2?--arg requires a value}"); shift 2 ;;
      --final-arg)     finals+=("${2?--final-arg requires a value}"); shift 2 ;;
      *) die "edit: unexpected argument: $1" ;;
    esac
  done
  # Switching delivery changes what the templates must hold, so the new args
  # come with it; keeping the old ones would leave {prompt} in a stdin model
  # or drop it from an argv one.
  if [ -n "$via" ] && [ "${#args[@]}" -eq 0 ]; then
    die "edit: --$via changes where the prompt goes; give the new template with --arg in the same call"
  fi
  local def="$existing"
  if [ "$via" = stdin ]; then
    def="$(printf '%s' "$def" | jq '.prompt_via = "stdin"')"
  elif [ "$via" = argv ]; then
    def="$(printf '%s' "$def" | jq 'del(.prompt_via)')"
  fi
  if [ "$set_command" = "1" ]; then
    def="$(printf '%s' "$def" | jq --arg c "$command" '.command = $c')"
  fi
  if [ "$set_env" = "1" ]; then
    if [ -n "$envcmd" ]; then
      def="$(printf '%s' "$def" | jq --arg e "$envcmd" '.env_command = $e')"
    else
      def="$(printf '%s' "$def" | jq 'del(.env_command)')"
    fi
  fi
  if [ "${#args[@]}" -gt 0 ]; then
    def="$(printf '%s' "$def" | jq --argjson a "$(_args_to_json "${args[@]}")" '.args = $a')"
  fi
  if [ "${#finals[@]}" -gt 0 ]; then
    def="$(printf '%s' "$def" | jq --argjson f "$(_args_to_json "${finals[@]}")" '.final_args = $f')"
  fi
  _check_def "$id" "$def"
  _registry_config_json | jq --arg id "$id" --argjson def "$def" '.models[$id] = $def' | _cfg_save
  printf "model '%s' updated\n" "$id"
  echo "config: $CONFIG"
}

cmd_remove() {
  local id="${1:-}"; shift || true
  [ -n "$id" ] || die "usage: $PROG remove <id> [--force --fallback <model-id>]"
  local force=0 fallback=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --force)       force=1; shift ;;
      --fallback)    fallback="${2?--fallback requires a model-id}"; shift 2 ;;
      --fallback=*)  fallback="${1#--fallback=}"; shift ;;
      *) die "remove: unexpected argument: $1" ;;
    esac
  done
  local existing
  existing="$(_registry_config_json | jq -c --arg id "$id" '.models[$id] // null')"
  [ "$existing" != "null" ] || die "'$id' is not a user-defined model (built-ins cannot be removed; nothing to do)"
  # Roles in config that currently point at this model.
  # Capture first so a jq failure still stops the script (errexit), then keep
  # one array element per role key so a key is never word-split or globbed.
  local refs_raw ref
  local refs=()
  refs_raw="$(_registry_config_json | jq -r --arg id "$id" '.roles | to_entries[] | select(.value == $id) | .key')"
  if [ -n "$refs_raw" ]; then
    while IFS= read -r ref; do
      refs+=("$ref")
    done <<< "$refs_raw"
  fi
  if [ "${#refs[@]}" -gt 0 ]; then
    if [ "$force" != "1" ]; then
      printf "%s: '%s' is in use by role(s):\n" "$PROG" "$id" >&2
      printf '  %s\n' "${refs[@]}" >&2
      die "refusing to remove a model in use — re-run with: $PROG remove $id --force --fallback <model-id>"
    fi
    [ -n "$fallback" ] || die "remove --force requires --fallback <model-id> to reassign role(s): $(printf '%s ' "${refs[@]}")"
    registry_model_exists "$fallback" || die "fallback model '$fallback' does not exist"
    [ "$fallback" != "$id" ] || die "fallback cannot be the model being removed"
    # Reassign each referencing role to the fallback, then drop the model.
    _registry_config_json \
      | jq --arg id "$id" --arg fb "$fallback" \
          '.roles |= with_entries(if .value == $id then .value = $fb else . end)
           | del(.models[$id])' \
      | _cfg_save
    printf "model '%s' removed; reassigned role(s) to '%s':\n" "$id" "$fallback"
    printf '  %s\n' "${refs[@]}"
  else
    _registry_config_json | jq --arg id "$id" 'del(.models[$id])' | _cfg_save
    printf "model '%s' removed\n" "$id"
  fi
  echo "config: $CONFIG"
}

cmd_set_role() {
  local key="${1:-}" model="${2:-}"
  [ -n "$key" ] && [ -n "$model" ] || die "usage: $PROG set-role <plugin.role> <model-id>  (roles: $(registry_known_roles | tr '\n' ' '))"
  registry_role_is_known "$key" || die "unknown role '$key' (known: $(registry_known_roles | tr '\n' ' '))"
  registry_model_exists "$model" || die "unknown model '$model' (run: $PROG list)"
  _registry_config_json | jq --arg k "$key" --arg m "$model" '.roles[$k] = $m' | _cfg_save
  printf "role '%s' -> '%s'\n" "$key" "$model"
  echo "config: $CONFIG"
}

main() {
  local cmd="${1:-}"; shift || true
  case "$cmd" in
    list)      cmd_list "$@" ;;
    show)      cmd_show "$@" ;;
    doctor)    cmd_doctor "$@" ;;
    preset)    _cfg_require_valid; cmd_preset "$@" ;;
    add)       _cfg_require_valid; cmd_add "$@" ;;
    edit)      _cfg_require_valid; cmd_edit "$@" ;;
    remove)    _cfg_require_valid; cmd_remove "$@" ;;
    set-role)  _cfg_require_valid; cmd_set_role "$@" ;;
    ""|-h|--help|help) usage ;;
    *) echo "$PROG: unknown command '$cmd'" >&2; echo >&2; usage >&2; exit 2 ;;
  esac
}

main "$@"
