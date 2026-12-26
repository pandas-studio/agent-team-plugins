#!/usr/bin/env bash
# registry.sh — model-adapter registry + runner shared by the agent-team plugins.
#
# VENDORED COPY. The canonical source lives in dev-trio/lib/registry.sh and is
# copied byte-for-byte into debate-conductor, ralph-trio, and spec-trio. The library is
# fully plugin-agnostic (it computes the shared config path itself and embeds
# the built-in model/role defaults below), so all four copies must stay
# identical — edit dev-trio's and re-copy.
#
# A "model" is a named CLI adapter: how to spawn a particular agent CLI and
# feed it a prompt. Definitions are JSON objects:
#   {
#     "command":     "agy",            # default binary on PATH
#     "env_command": "AGY_CLI",        # optional: env var whose value overrides command
#     "args":        ["-p", "{prompt}"],            # argv template (streaming form)
#     "final_args":  ["exec", "--output-last-message", "{final}", "{prompt}"]  # optional
#   }
# {prompt} expands to the full prompt string; {final} expands to a path the CLI
# should write its final/last message to. Templates are expanded into an argv
# ARRAY (no eval, no word-splitting) so a multi-line {prompt} stays one argv.
# "args" is required and may be empty (a stdin CLI that takes no arguments);
# "final_args" is optional. Every element is passed exactly as written, newlines
# included; an element holding NUL cannot be an argument and is refused. {final}
# belongs in final_args only, {cwd} and {cli_log} in the prefixes below only.
#
# How the prompt reaches the CLI — "prompt_via" (#102):
#   "argv" (default)  {prompt} is one argument. Linux refuses a single argument
#                     of 128 KiB or more (MAX_ARG_STRLEN, NUL included) before
#                     the CLI starts; macOS only caps the total. So registry_run
#                     refuses such a prompt itself, on every platform, rc 3.
#                     REGISTRY_ARGV_MAX_BYTES overrides the 131072 limit. The
#                     CLI's stdin is /dev/null, never the caller's (#548).
#   "stdin"           the templates carry no {prompt}; the prompt, followed by
#                     a newline, is the CLI's stdin through a bash here-string
#                     (bash writes it in full before the CLI starts and removes
#                     any temp file itself; no writer process outlives the
#                     start). The CLI never sees the caller's stdin. Built-in
#                     claude, codex, and agy models use it (`claude -p`,
#                     `codex exec -`, `agy --input-format text`).
# A "stdin" template that contains {prompt}, an "argv" model whose template
# has no {prompt} (the CLI would run without ever seeing the prompt, #119), or
# any other prompt_via value is a configuration error (rc 3), as
# `agent-team-models doctor` reports. For an argv model the template checked is
# the one that runs: final_args when non-empty, otherwise args. Which one runs
# is the caller's final-file argument: registry_run uses final_args only when
# it is given one (registry_run_native always does), so a caller that passes
# none, such as ralph-solo's worker, runs args even for a model that defines
# final_args.
#
# Two optional, caller-gated prefixes (built-in agy defines both):
#   "workspace_args": ["--add-dir", "{cwd}"]      # {cwd} = $REGISTRY_WORKSPACE
#   "log_args":       ["--log-file", "{cli_log}"] # {cli_log} = $REGISTRY_CLI_LOG
# registry_run puts log_args, then workspace_args, before the template — each
# only when its variable is non-empty, so a caller that sets neither gets
# exactly the argv it got before. dev-trio's wrappers pass both as prefix
# assignments on the call (empty for other models); like REGISTRY_CMD_OVERRIDE,
# a caller that exports them gets them applied, and the CLI inherits them.
#
# A caller that records a signal instead of exiting on it (ask-reviewer.sh,
# #425) stores the signal's status in _REGISTRY_ABORT_RC[1]. registry_run checks
# that slot as the last step before it starts the CLI: when it holds anything
# but empty or 0, nothing is started and the call returns that status. It is an
# array slot on purpose: an inherited environment variable of that name only
# ever fills slot 0, and bash never exports an array, so the environment cannot
# set it and no CLI inherits it. This file never assigns it. A signal whose
# trap runs after the check and before the CLI starts is still followed by the
# launch: the check narrows the window, it cannot close it.
#
# A caller's readonly variable named like a local of a function here makes that
# `local` fail, and going on would work with the caller's value: another model,
# prompt or answer path (#437). So every `local` is guarded: the call returns 3
# and starts nothing, and bash names the variable on stderr. A name the call does
# not use is no obstacle. A readonly IFS is not one either, nor an empty one, and
# template elements still arrive as written (#446).
#
# Built-in models: agy, codex, codex-plan, codex-write,
# codex-no-memories, claude, claude-write ("claude"
# is read-only in headless -p mode; "claude-write" adds --permission-mode
# acceptEdits so a coder role can actually edit files; "codex-no-memories" turns
# off Codex's memories feature so a review is not primed by earlier Codex
# sessions). User-defined models + role bindings live
# in the shared config file (see _registry_config_file). Presets (kimi-code)
# can be stamped into config via `agent-team-models preset add`.
#
# Role resolution precedence (registry_resolve_role):
#   1. CLI flag (caller-supplied)   2. role env var   3. config role binding
#   4. built-in role default
# Binary resolution precedence (registry_resolve_command):
#   1. REGISTRY_CMD_OVERRIDE (legacy per-role *_CLI env, set by the caller)
#   2. model env_command value      3. model command
# The env_command value is the caller's: every entry point that resolves a
# model's CLI takes an entry snapshot of its environment (dev_trio_env_snapshot,
# #317, #331), and the value is read from that copy, so no variable the script
# or this file assigns can stand in for it, and an env_command naming the
# snapshot's own arrays is refused (rc 3) unless REGISTRY_CMD_OVERRIDE wins
# first. Names the snapshot skips read as
# unset. Without a snapshot (a direct caller of this file) it is the value a
# child process would get, read with printenv when the CLI is resolved (#336):
# a variable that is not exported never stands in. One the caller exported
# still can be shadowed by a local of this file of the same name, which bash
# exports too, and under `set -a` every variable this file assigns is exported;
# the entry snapshot avoids both.
#
# Dependency: jq (1.6+). Sourced into scripts that run `set -euo pipefail`, so
# every helper is written to be safe under -e (guarded tests, explicit returns).

if ! command -v jq >/dev/null 2>&1; then
  echo "registry.sh: jq not found in PATH — required for the model registry" >&2
  return 1 2>/dev/null || exit 1
fi

# ---- built-in defaults (zero-config baseline) -------------------------------

_registry_builtin_models() {
  cat <<'JSON'
{
  "agy": {
    "command": "agy",
    "env_command": "AGY_CLI",
    "prompt_via": "stdin",
    "args": ["--input-format", "text", "--output-format", "text"],
    "workspace_args": ["--add-dir", "{cwd}"],
    "log_args": ["--log-file", "{cli_log}"]
  },
  "codex": {
    "command": "codex",
    "env_command": "CODEX_CLI",
    "prompt_via": "stdin",
    "args": ["exec", "--skip-git-repo-check", "-"],
    "final_args": ["exec", "--skip-git-repo-check", "--output-last-message", "{final}", "-"]
  },
  "codex-plan": {
    "command": "codex",
    "env_command": "CODEX_CLI",
    "prompt_via": "stdin",
    "args": ["exec", "--skip-git-repo-check", "--sandbox", "read-only", "-"],
    "final_args": ["exec", "--skip-git-repo-check", "--sandbox", "read-only", "--output-last-message", "{final}", "-"]
  },
  "codex-write": {
    "command": "codex",
    "env_command": "CODEX_CLI",
    "prompt_via": "stdin",
    "args": ["exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "-"],
    "final_args": ["exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "--output-last-message", "{final}", "-"]
  },
  "codex-no-memories": {
    "command": "codex",
    "env_command": "CODEX_CLI",
    "prompt_via": "stdin",
    "args": ["exec", "--skip-git-repo-check", "-c", "features.memories=false", "-"],
    "final_args": ["exec", "--skip-git-repo-check", "-c", "features.memories=false", "--output-last-message", "{final}", "-"]
  },
  "claude": {
    "command": "claude",
    "env_command": "CLAUDE_CLI",
    "prompt_via": "stdin",
    "args": ["-p"]
  },
  "claude-write": {
    "command": "claude",
    "env_command": "CLAUDE_CLI",
    "prompt_via": "stdin",
    "args": ["-p", "--permission-mode", "acceptEdits"]
  }
}
JSON
}

_registry_builtin_roles() {
  cat <<'JSON'
{
  "dev-trio.researcher": "agy",
  "dev-trio.reviewer": "codex",
  "debate-conductor.generator": "agy",
  "debate-conductor.critic": "codex",
  "langgraph-conductor.planner": "claude",
  "langgraph-conductor.coder": "claude-write",
  "langgraph-conductor.researcher": "agy",
  "langgraph-conductor.reviewer": "codex",
  "ralph-trio.worker": "claude-write",
  "ralph-trio.planner": "claude",
  "ralph-trio.coder": "claude-write",
  "spec-trio.planner": "claude",
  "spec-trio.coder": "claude-write"
}
JSON
}

# Named presets installable via `agent-team-models preset add <name>`.
# Echoes a {model-id: def} object on success; returns 1 for an unknown preset.
_registry_preset_json() {
  case "$1" in
    kimi-code)
      cat <<'JSON'
{
  "kimi-code": {
    "command": "kimi",
    "env_command": "KIMI_CLI",
    "args": ["-p", "{prompt}"]
  }
}
JSON
      ;;
    *) return 1 ;;
  esac
}

registry_preset_names() {
  printf '%s\n' kimi-code
}

# The fixed set of plugin roles the registry knows how to bind.
registry_known_roles() {
  printf '%s\n' \
    dev-trio.researcher \
    dev-trio.reviewer \
    debate-conductor.generator \
    debate-conductor.critic \
    langgraph-conductor.planner \
    langgraph-conductor.coder \
    langgraph-conductor.researcher \
    langgraph-conductor.reviewer \
    ralph-trio.worker ralph-trio.planner ralph-trio.coder \
    spec-trio.planner spec-trio.coder
}

registry_role_is_known() {
  case "$1" in
    dev-trio.researcher|dev-trio.reviewer|debate-conductor.generator|debate-conductor.critic|langgraph-conductor.planner|langgraph-conductor.coder|langgraph-conductor.researcher|langgraph-conductor.reviewer|ralph-trio.worker|ralph-trio.planner|ralph-trio.coder|spec-trio.planner|spec-trio.coder) return 0 ;;
    *) return 1 ;;
  esac
}

# role key -> documented per-role override env var name ("" if none)
_registry_role_envname() {
  case "$1" in
    dev-trio.researcher)          printf 'DEV_TRIO_RESEARCHER_MODEL' ;;
    dev-trio.reviewer)            printf 'DEV_TRIO_REVIEWER_MODEL' ;;
    debate-conductor.generator)   printf 'DEBATE_GENERATOR_MODEL' ;;
    debate-conductor.critic)      printf 'DEBATE_CRITIC_MODEL' ;;
    langgraph-conductor.planner)  printf 'LANGGRAPH_CONDUCTOR_PLANNER_MODEL' ;;
    langgraph-conductor.coder)    printf 'LANGGRAPH_CONDUCTOR_CODER_MODEL' ;;
    langgraph-conductor.researcher) printf 'LANGGRAPH_CONDUCTOR_RESEARCHER_MODEL' ;;
    langgraph-conductor.reviewer) printf 'LANGGRAPH_CONDUCTOR_REVIEWER_MODEL' ;;
    ralph-trio.worker)           printf 'RALPH_TRIO_WORKER_MODEL' ;;
    ralph-trio.planner)          printf 'RALPH_TRIO_PLANNER_MODEL' ;;
    ralph-trio.coder)            printf 'RALPH_TRIO_CODER_MODEL' ;;
    spec-trio.planner)           printf 'SPEC_TRIO_PLANNER_MODEL' ;;
    spec-trio.coder)             printf 'SPEC_TRIO_CODER_MODEL' ;;
    *)                            printf '' ;;
  esac
}

# ---- config file ------------------------------------------------------------

registry_config_file() {
  if [ -n "${AGENT_TEAM_MODELS_CONFIG:-}" ]; then
    printf '%s\n' "$AGENT_TEAM_MODELS_CONFIG"
  else
    printf '%s\n' "${XDG_CONFIG_HOME:-$HOME/.config}/agent-team-plugins/models.json"
  fi
}
# Back-compat internal alias.
_registry_config_file() { registry_config_file; }

# _registry_config_problem FILE — echo why FILE is not a usable config, or
# nothing. The same shape the runtime's ModelRegistry._load accepts (#133). No
# local: it runs only when there is a config file, so a readonly variable of the
# caller could first get in its way in a later read, whose status is not seen
# (_registry_run_as's template loops, #437). $2 holds the document count.
_registry_config_problem() {
  # The runtime reads the path as UTF-8 text; jq would silently replace an
  # invalid byte, and would never see a directory's contents at all.
  [ -f "$1" ] || { echo "is not a regular file"; return 0; }
  iconv -f UTF-8 -t UTF-8 "$1" >/dev/null 2>&1 || { echo "is not valid UTF-8"; return 0; }
  # Exactly one document: jq reads a stream, so an empty file or two
  # documents would otherwise pass (json.loads refuses both).
  set -- "$1" "$(jq -n '[inputs] | length' "$1" 2>/dev/null || printf invalid)"
  case "$2" in
    1) ;;
    *invalid) echo "is not valid JSON"; return 0 ;;
    0) echo "is empty"; return 0 ;;
    *) echo "holds $2 JSON documents, not one"; return 0 ;;
  esac
  jq -r '
    if type != "object" then "root is not a JSON object"
    elif has("models") and (.models | type) != "object" then "models is not a JSON object"
    elif has("roles") and (.roles | type) != "object" then "roles is not a JSON object"
    elif any((.roles // {})[]; type != "string") then "has a role binding that is not a model-id string"
    elif any(((.models // {}) | keys[]), ((.roles // {}) | keys[]), (.roles // {})[];
             any(explode[]; . < 32 or . == 127)) then
      "has a model id or role binding with a control character, which the shell cannot carry"
    elif any((.models // {})[]; type != "object") then "has a model definition that is not a JSON object"
    else "" end' "$1" 2>/dev/null || echo "is not valid JSON"
}

# Echo the config as normalized JSON ({version,models,roles}). A missing file
# yields the empty config. A malformed one is refused, rc 3 with the reason
# and the file on stderr: falling back to the built-ins would run a model
# other than the one the user bound (#133). Every query that reads the config
# fails with it; callers see that error first.
_registry_config_json() {
  local f problem || return 3
  f="$(registry_config_file)"
  # Only a path that does not exist is "no config"; a directory there is an error.
  if [ ! -e "$f" ]; then
    printf '%s\n' '{"version":1,"models":{},"roles":{}}'
    return 0
  fi
  problem="$(_registry_config_problem "$f")"
  if [ -n "$problem" ]; then
    echo "registry: config $problem: $f" >&2
    return 3
  fi
  jq '{ version: (.version // 1), models: (.models // {}), roles: (.roles // {}) }' "$f"
}

# Merge built-in models with config models (config wins per model-id). Each
# step is captured before use: a caller without pipefail would otherwise lose
# a config failure.
_registry_models_merged() {
  local cfg || return 3
  cfg="$(_registry_config_json)" || return 3
  jq -n \
    --argjson builtin "$(_registry_builtin_models)" \
    --argjson cfg "$cfg" \
    '$builtin + ($cfg.models // {})'
}

# Echo one model's definition as compact JSON, or the literal "null" if absent.
_registry_model_def() {
  local merged || return 3
  merged="$(_registry_models_merged)" || return 3
  printf '%s' "$merged" | jq -c --arg id "$1" '.[$id] // null'
}

# Echo each element of a model's array field (args|final_args|workspace_args|
# log_args), each followed by a NUL, for `while read -r -d ''` and $REPLY (see
# _registry_run_as). An element may hold newlines (#130); registry_check_def
# refuses a template holding NUL.
_registry_model_array() {
  local id="$1" field="$2" def || return 3
  def="$(_registry_model_def "$id")" || return 3
  printf '%s' "$def" | jq -j --arg f "$field" '(.[$f] // [])[] | (., "\u0000")'
}

# ---- queries ----------------------------------------------------------------

registry_model_exists() {
  local def || return 3
  def="$(_registry_model_def "$1")" || return 3
  [ -n "$def" ] && [ "$def" != "null" ]
}

# registry_has_workspace / registry_has_final <model-id>: rc 0 if the model
# defines a non-empty workspace_args / final_args template, 1 if it does not
# (or the model is unknown), 3 if that cannot be read, with the reason on
# stderr. Callers key workspace-aware behaviour and the capture mode on these
# rather than on the binary's name. `if` sees 1 and 3 alike, so a caller tells
# them apart with `case $? in` as the first statement of its else branch (#296).
_registry_has_template() {
  local id="$1" field="$2" def has || return 3
  def="$(_registry_model_def "$id")" || return 3
  if [ -z "$def" ] || [ "$def" = "null" ]; then return 1; fi
  has="$(printf '%s' "$def" | jq -r --arg f "$field" '((.[$f] // []) | length) > 0' 2>/dev/null)" || {
    printf "registry: cannot read the %s of model '%s'\n" "$field" "$id" >&2
    return 3
  }
  [ "$has" = "true" ]
}

registry_has_workspace() { _registry_has_template "$1" workspace_args; }

registry_has_final() { _registry_has_template "$1" final_args; }

# registry_prompt_via <model-id> — echo "argv" or "stdin" (#102). rc 3, with the
# reason on stderr, for an unknown model or any other prompt_via value.
registry_prompt_via() {
  local def via || return 3
  def="$(_registry_model_def "$1")" || return 3
  if [ -z "$def" ] || [ "$def" = "null" ]; then
    printf "registry: unknown model '%s'\n" "$1" >&2
    return 3
  fi
  via="$(printf '%s' "$def" | jq -r '.prompt_via // "argv"' 2>/dev/null)" || {
    printf "registry: cannot read prompt_via of model '%s'\n" "$1" >&2
    return 3
  }
  case "$via" in
    argv|stdin) printf '%s\n' "$via" ;;
    *)
      printf "registry: model '%s' has prompt_via '%s'; use \"argv\" or \"stdin\"\n" "$1" "$via" >&2
      return 3
      ;;
  esac
}

# _registry_def_problem <definition-json> — the model-definition rule, shared
# with the runtime's definition_problem (registry.py) and held to it by
# runtime/tests/test_registry_differential.py (#130). Prints one compact JSON
# line: null when the definition is valid, otherwise {"field", "reason"} for the
# first rule it breaks, in this order:
#   1. definition   it is not an object.
#   1b. command     present, and not a non-empty string without control
#                   characters (#133; $(...) would strip a trailing newline).
#   1c. env_command present, and not "" or an environment variable name.
#   2. prompt_via   present, and not "argv" or "stdin" (absent means argv).
#   3. args         missing, or not an array of strings; an element holds NUL,
#                   or is {final} (args runs exactly when nothing captures a
#                   final answer), {cwd} or {cli_log} (prefix placeholders).
#   4. final_args   present, and not an array of strings; an element holds NUL,
#                   or is {cwd} or {cli_log}; or it is non-empty and no element
#                   is {final}, so a native capture could not say where the
#                   answer goes (#330).
#   4b. workspace_args, then log_args: present, and not an array of strings, an
#                   element holds NUL (registry_run reads them NUL-delimited),
#                   or is {prompt} or {final} (a prefix takes only {cwd} and
#                   {cli_log}; the runtime never applies prefixes, #133).
#   5. args, then final_args: a stdin model has {prompt} there, so the prompt
#      would go in argv too.
#   6. the running template — final_args when non-empty, otherwise args — of an
#      argv model has no {prompt}, so the CLI never sees the prompt (#119). An
#      unused args beside a non-empty final_args is not checked here;
#      registry_run refuses it if a caller selects it without a final file.
# Returns nonzero, printing nothing, when the text is not JSON, which is how a
# lone surrogate escape (\ud800) ends up here: jq refuses it, and the runtime
# rejects it by name (#133).
_registry_def_problem() {
  printf '%s' "$1" | jq -c '
    def shown: if type == "string" and all(explode[]; . >= 32) then "\u0027\(.)\u0027" else tojson end;
    def refused($f): if $f == "args" then ["{final}", "{cwd}", "{cli_log}"]
      elif $f == "final_args" then ["{cwd}", "{cli_log}"] else ["{prompt}", "{final}"] end;
    def template_problem($f):
      .[$f] as $t
      | if ($t | type) != "array" or any($t[]; type != "string") then
          "has \(if $f == "args" then "an" else "a" end) \($f) template that is not an array of strings"
        elif any($t[]; any(explode[]; . == 0)) then
          "has a NUL byte in its \($f) template, which no argument can carry"
        else
          ([$t[] | select(. as $e | any(refused($f)[]; . == $e))] | .[0]) as $p
          | if $p == null then null
            elif $f == "workspace_args" or $f == "log_args" then
              "has \($p) in its \($f) template; a prefix takes only {cwd} and {cli_log}"
            else "has \($p) in its \($f) template; {final} belongs in final_args, {cwd} and {cli_log} in workspace_args and log_args"
            end
          | if . == null and $f == "final_args" and ($t | length) > 0 and (any($t[]; . == "{final}") | not) then
              "has a final_args template with no {final}, so the CLI is never told where to write its final answer; add {final} where that path belongs, or remove final_args"
            else . end
        end;
    def template($f): .[$f] // [];
    def has_prompt: any(.[]; . == "{prompt}");
    def problem($f; $why): {field: $f, reason: $why};
    if type != "object" then problem("definition"; "is not a JSON object")
    elif has("command") and ((.command | type) != "string" or .command == "" or any(.command | explode[]; . < 32 or . == 127)) then
      problem("command"; "has a command that is not a non-empty string without control characters")
    elif has("env_command") and ((.env_command | type) != "string"
        or (.env_command != "" and (.env_command | test("^[A-Za-z_][A-Za-z0-9_]*$") | not))) then
      problem("env_command"; "has an env_command that is not an environment variable name")
    elif has("prompt_via") and .prompt_via != "argv" and .prompt_via != "stdin" then
      problem("prompt_via"; "has prompt_via \(.prompt_via | shown); use \"argv\" or \"stdin\"")
    elif has("args") | not then
      problem("args"; "has no args template; give one, [] for a stdin CLI that takes no arguments")
    elif template_problem("args") != null then problem("args"; template_problem("args"))
    elif has("final_args") and template_problem("final_args") != null then
      problem("final_args"; template_problem("final_args"))
    elif has("workspace_args") and template_problem("workspace_args") != null then
      problem("workspace_args"; template_problem("workspace_args"))
    elif has("log_args") and template_problem("log_args") != null then
      problem("log_args"; template_problem("log_args"))
    elif .prompt_via == "stdin" then
      ([("args", "final_args") as $f | select(template($f) | has_prompt) | $f] | .[0]) as $f
      | if $f == null then null
        else problem($f; "takes its prompt on stdin (prompt_via \"stdin\") but its \($f) template contains {prompt}; remove it")
        end
    else
      (if (template("final_args") | length) > 0 then "final_args" else "args" end) as $f
      | if template($f) | has_prompt then null
        else problem($f; "takes its prompt as an argument (prompt_via \"argv\") but its \($f) template has no {prompt}, so the CLI would never see the prompt; add {prompt} where the prompt belongs, or use prompt_via \"stdin\"")
        end
    end' 2>/dev/null
}

# registry_check_def <model-id> <definition-json> — rc 0 when the definition
# keeps the rule above; otherwise rc 3 with the reason on stderr. The one bash
# copy of the rule: registry_check_model applies it to a configured model,
# agent-team-models to a definition before saving it.
registry_check_def() {
  local id="$1" problem reason || return 3
  if ! problem="$(_registry_def_problem "$2")" || [ -z "$problem" ]; then
    printf "registry: model '%s' has a definition that is not valid JSON\n" "$id" >&2
    return 3
  fi
  if [ "$problem" != null ]; then
    reason="$(printf '%s' "$problem" | jq -r .reason 2>/dev/null)" && [ -n "$reason" ] ||
      reason="breaks the definition rule (its reason could not be read)"
    printf "registry: model '%s' %s\n" "$id" "$reason" >&2
    return 3
  fi
}

# registry_check_model <model-id> — registry_check_def for a configured model;
# rc 3 for an unknown one.
registry_check_model() {
  local id="$1" def || return 3
  def="$(_registry_model_def "$id")" || return 3
  if [ -z "$def" ] || [ "$def" = "null" ]; then
    printf "registry: unknown model '%s'\n" "$id" >&2
    return 3
  fi
  registry_check_def "$id" "$def"
}

# _registry_prompt_bytes <string> — its length in bytes, not characters.
_registry_prompt_bytes() {
  local LC_ALL=C || return 3
  printf '%s\n' "${#1}"
}

registry_list_model_ids() {
  local merged || return 3
  merged="$(_registry_models_merged)" || return 3
  printf '%s' "$merged" | jq -r 'keys[]'
}

# rc 0 when the model is one of the built-ins (not removable via the CLI), 1
# when it is not, 3 with the reason on stderr when that cannot be checked — a
# caller that reads 3 as "not built-in" would let `add` redefine a built-in.
registry_model_is_builtin() {
  local builtin || return 3
  builtin="$(_registry_builtin_models | jq -r --arg id "$1" 'has($id)' 2>/dev/null)" || {
    printf "registry: cannot check whether model '%s' is built-in\n" "$1" >&2
    return 3
  }
  [ "$builtin" = "true" ]
}

# ---- resolution -------------------------------------------------------------

# rc 0 when a wrapper took an entry snapshot: _REGISTRY_ENV_NAMES is an array,
# which no environment can supply (the _REGISTRY_ prefix is this file's own, so
# a caller's array of that name is not expected). Builtins only, so no missing
# tool or exported function can turn a snapshot off; the declaration is matched
# in a subshell with xtrace off, so a planted scalar's value never reaches a
# trace.
_registry_env_snapshot_taken() {
  # The pattern's opening parenthesis is needed: bash 3.2 cannot parse a case
  # inside $(...) without it.
  [ "$(set +x
       case "$(builtin declare -p _REGISTRY_ENV_NAMES 2>/dev/null)" in
         ('declare -a'*) printf y ;;
       esac)" = y ]
}

# registry_env_value <name> — print the caller's value of an environment
# variable: the entry snapshot's when there is one (see the precedence notes at
# the top), otherwise what a child process started now would get (#336). Unset
# prints nothing, rc 0. rc 3, with nothing printed, when the value cannot be
# read (#438): the caller must not fall back as if the name were unset, or an
# override the user exported would be lost without a word. Capture it with a
# sentinel (`v="$(registry_env_value N && printf x)" || …; v="${v%x}"`) to
# keep trailing newlines and the status.
#
# Without a snapshot the value comes from printenv (_registry_printenv), not
# ${!name}: indirect expansion also sees a variable that is not exported (the
# caller's, or a local of this file such as `id`), an array, and a nameref's
# target, none of which a child receives. printenv exits 0 with the value, 1
# for an unset name; any other status (126/127: it could not run), or output
# with status 1, is a failed read, and no partial output is used. The subshell
# drops an inherited ERR trap, because bash 3.2 runs it for a failing
# `command -p printenv` even on the left of `||` (measured 3.2.57; 4.4, 5.2 and
# 5.3 do not); `trap` is called through `builtin` so a function of that name
# cannot answer instead. `_` is skipped, as the snapshot skips it: in the child
# it holds printenv's own path. A name that is not a variable name reads as
# unset and never reaches printenv: `printenv --` prints the whole environment.
# The characters are listed, not given as ranges, because a range such as [A-Z]
# also takes letters like `é` in a UTF-8 locale. printenv ends the value with
# one newline, which is removed. No local: the positional parameters hold the
# name and the result.
registry_env_value() {
  if _registry_env_snapshot_taken; then
    local i=0 || return 3
    while [ "$i" -lt "${#_REGISTRY_ENV_NAMES[@]}" ]; do
      if [ "${_REGISTRY_ENV_NAMES[i]}" = "$1" ]; then
        printf '%s' "${_REGISTRY_ENV_VALUES[i]}"
        return 0
      fi
      i=$((i + 1))
    done
    return 0
  fi
  case "$1" in
    _|''|[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_]*) return 0 ;;
    *[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_]*) return 0 ;;
  esac
  # The substitution ends in x after a value, or in u and printenv's status:
  # `u1` alone is unset, anything else a failed read.
  set -- "$1" "$(builtin trap - ERR
    if _registry_printenv "$1"; then printf x; else printf 'u%s' "$?"; fi)"
  case "$2" in
    *x) set -- "${2%x}"; printf '%s' "${1%$'\n'}" ;;
    u1) ;;
    *)
      printf "registry: cannot read the environment variable %s: printenv exited %s\n" "$1" "${2##*u}" >&2
      return 3
      ;;
  esac
}

# _registry_printenv <name> — the environment's value of <name>, as printenv
# prints it, and printenv's status. The printenv of the default PATH
# (`command -p`), so neither a shell function of that name nor the caller's
# PATH can answer; the hash table is cleared first, so a cached path
# (`hash -p`) cannot either. `hash` and `command` are called through `builtin`,
# so functions of those names cannot answer instead (a function named
# `command` printed its own text). A function of its own so that a test can
# make the read fail, which no real system reproduces on demand.
_registry_printenv() {
  { builtin hash -r 2>/dev/null || :; }
  builtin command -p printenv "$1"
}

# registry_command_path <command>
#   Print the executable file a command value names, and return 0; return 1
#   with no output when there is none. PATH only: a shell function or builtin
#   of that name does not count, as `command -v` would let it (#370). The hash
#   table is cleared in the subshell first, so a path cached earlier and gone
#   since does not answer for a later one on PATH. A regular file with execute
#   permission only; the runtime's shutil.which accepts any executable path for
#   a bare name (a FIFO, say). A check, never what starts the command. No
#   local: the positional parameter holds the result (see _registry_run_as on
#   locals). `hash -r` fails when hashing is off (set +h); then there is no
#   table to clear. A miss is handled inside the substitution: a failing
#   command there would run an inherited ERR trap (set -E), whose output would
#   read as the result.
registry_command_path() {
  set -- "$({ hash -r 2>/dev/null || :; }; type -P -- "$1" || :)"
  [ -n "$1" ] && [ -f "$1" ] && [ -x "$1" ] || return 1
  printf '%s\n' "$1"
}

# registry_resolve_command <model-id>
#   Echo the binary to exec. Honors REGISTRY_CMD_OVERRIDE (caller's legacy
#   per-role *_CLI override), then the model's env_command, then command.
registry_resolve_command() {
  local id="$1" def envvar val cmd || return 3
  # The model and its definition first, as the runtime's resolve_adapter does:
  # an override replaces the binary, not the checks (#133).
  def="$(_registry_model_def "$id")" || return 3
  if [ -z "$def" ] || [ "$def" = "null" ]; then
    printf "registry: unknown model '%s'\n" "$id" >&2
    return 3
  fi
  # Before the environment lookup: a malformed env_command is the rule's to
  # report (#133).
  registry_check_def "$id" "$def" || return 3
  if [ -n "${REGISTRY_CMD_OVERRIDE:-}" ]; then
    printf '%s\n' "$REGISTRY_CMD_OVERRIDE"
    return 0
  fi
  # A failed read is not "no env_command": the override it names would be lost.
  envvar="$(printf '%s' "$def" | jq -r '.env_command // ""' 2>/dev/null)" || {
    printf "registry: cannot read the env_command of model '%s'\n" "$id" >&2
    return 3
  }
  if [ -n "$envvar" ]; then
    # The entry snapshot's value, or without one the environment a child would
    # get (registry_env_value, #317, #336).
    if _registry_env_snapshot_taken; then
      # Exact comparisons: nocasematch must not reserve `_registry_env_names`.
      if [ "$envvar" = _REGISTRY_ENV_NAMES ] || [ "$envvar" = _REGISTRY_ENV_VALUES ]; then
        printf "registry: model '%s' has env_command %s, a name the wrapper's entry snapshot of the environment reserves; name another variable\n" "$id" "$envvar" >&2
        return 3
      fi
    fi
    # A failed read is not "unset": the override it names would be lost, and
    # the model's command would run in its place (#438).
    val="$(registry_env_value "$envvar" && printf x)" || {
      printf "registry: cannot read the env_command value of model '%s'; nothing was started\n" "$id" >&2
      return 3
    }
    val="${val%x}"
    if [ -n "$val" ]; then
      printf '%s\n' "$val"
      return 0
    fi
  fi
  cmd="$(printf '%s' "$def" | jq -r '.command // ""' 2>/dev/null)" || {
    printf "registry: cannot read the command of model '%s'\n" "$id" >&2
    return 3
  }
  if [ -z "$cmd" ]; then
    printf "registry: model '%s' has no command\n" "$id" >&2
    return 3
  fi
  printf '%s\n' "$cmd"
}

# registry_resolve_role <plugin> <role> [cli-flag-value]
#   Echo the resolved model-id for a role using the documented precedence.
registry_resolve_role() {
  local plugin="$1" role="$2" cli="${3:-}" || return 3
  local key="$plugin.$role" || return 3
  if [ -n "$cli" ]; then printf '%s\n' "$cli"; return 0; fi
  local envname val cfg def || return 3
  envname="$(_registry_role_envname "$key")"
  if [ -n "$envname" ]; then
    val="${!envname:-}"
    if [ -n "$val" ]; then printf '%s\n' "$val"; return 0; fi
  fi
  cfg="$(_registry_config_json)" || return 3
  # A failed read is not "unbound": the built-in default would then run in
  # place of the model the user bound (#133, #294).
  cfg="$(printf '%s' "$cfg" | jq -r --arg k "$key" '.roles[$k] // ""' 2>/dev/null)" || {
    echo "registry: cannot read the role binding for '$key' from the config" >&2
    return 3
  }
  if [ -n "$cfg" ]; then printf '%s\n' "$cfg"; return 0; fi
  def="$(_registry_builtin_roles | jq -r --arg k "$key" '.[$k] // ""' 2>/dev/null)" || {
    echo "registry: cannot read the built-in role binding for '$key'" >&2
    return 3
  }
  if [ -n "$def" ]; then printf '%s\n' "$def"; return 0; fi
  echo "registry: no model resolvable for role '$key'" >&2
  return 3
}

# Echo the config-bound model-id for a role key (empty if none) — lets callers
# distinguish an explicit user binding from a built-in default.
registry_config_role() {
  local cfg || return 3
  cfg="$(_registry_config_json)" || return 3
  printf '%s' "$cfg" | jq -r --arg k "$1" '.roles[$k] // ""'
}

# ---- run --------------------------------------------------------------------

# _registry_pick_stdbuf — sets _REGISTRY_STDBUF to the command that line-buffers
# a CLI's stdout, or to "" for none. uutils coreutils' stdbuf (the default
# stdbuf on Ubuntu 26.04, 0.10.0) leaves an empty .tmpXXXXXX directory in
# $TMPDIR on every call (measured 2026-11-15: two calls, two directories),
# so every model call would litter /tmp. GNU's stdbuf is gnustdbuf there and
# leaves nothing. Any other stdbuf (GNU, BSD) is used as before; with only
# uutils' the CLI runs unbuffered-by-us, as it does where stdbuf is missing.
# Chosen once per PATH. No local: the positional parameter holds the probe's
# output, so a caller's readonly variable cannot make this fail (#437).
_registry_pick_stdbuf() {
  if [ "${_REGISTRY_STDBUF_PATH-}" = "$PATH" ] && [ -n "${_REGISTRY_STDBUF+x}" ]; then
    return 0
  fi
  _REGISTRY_STDBUF=""
  _REGISTRY_STDBUF_PATH="$PATH"
  if command -v gnustdbuf >/dev/null 2>&1; then
    _REGISTRY_STDBUF=gnustdbuf
  elif command -v stdbuf >/dev/null 2>&1; then
    # stdin from /dev/null: registry_run's stdin is its caller's, and a probe
    # must not consume it. No deadline: real stdbufs answer at once, and the
    # CLI call that follows has none either.
    set -- "$(stdbuf --version </dev/null 2>/dev/null || :)"
    case "$1" in
      *uutils*) ;;
      *) _REGISTRY_STDBUF=stdbuf ;;
    esac
  fi
  return 0
}

# _registry_launch_gate <model-id> — status 0 when the CLI may start; otherwise
# the status the caller recorded in _REGISTRY_ABORT_RC[1] (see the header), 1
# when that is not a number from 1 to 255, after saying on stderr that nothing
# was started. The status is held in $2, not a local: a local would inherit a
# caller's readonly variable of that name and keep its value.
_registry_launch_gate() {
  set -- "$1" "${_REGISTRY_ABORT_RC[1]-}"
  case "$2" in
    ''|0) return 0 ;;
  esac
  printf "registry: a signal arrived before model '%s' started; nothing was started (rc %s)\n" "$1" "$2" >&2
  case "$2" in
    *[!0-9]*|0*) return 1 ;;
  esac
  [ "${#2}" -le 3 ] && [ "$2" -le 255 ] || return 1
  return "$2"
}

# registry_run <model-id> <prompt> [final-file]
#   Expand the model's argv template and exec the CLI, streaming stdout/stderr
#   to the caller (who is expected to wrap the call in `2>&1 | tee`). When a
#   final-file is given AND the model defines final_args, the final-capture
#   template is used (the CLI writes its last message to that path); otherwise
#   the plain args template runs and the caller may synthesize the final file
#   from the streamed log (see registry_extract_response).
#
#   Returns the CLI's own status, or 3 for a configuration error, an argv
#   prompt that one Linux argument cannot hold, or a readonly variable of the
#   caller that is in the way (see the header; nothing was started), or the
#   caller's recorded status (_REGISTRY_ABORT_RC[1], see the header) when one is
#   set at launch (nothing was started).
#
# registry_run_native <model-id> <prompt> <final-file>
#   registry_run for a caller that has already decided on native capture: the
#   final_args template runs, and the CLI writes its last message to
#   final-file. The models config is read on every query, so it may have
#   changed since that decision (#299). When the template loaded here is not a
#   native one — empty, because final_args went away; a non-empty one without
#   {final} breaks the definition rule (#330) — the call returns 3 and starts
#   nothing, instead of running a CLI that leaves no answer where the caller
#   will look for one.
registry_run() { _registry_run_as auto "$@"; }
registry_run_native() { _registry_run_as native "$@"; }

# _registry_run_as <auto|native> <model-id> <prompt> [final-file]. The mode
# stays in $1 rather than a local: for a caller without an entry snapshot
# (#317), registry_resolve_command reads an env_command override from the
# environment a child would get (#336), and a local here named like a variable
# the caller exported, or any local under `set -a`, is exported too, so its
# value is one a model's env_command could resolve to.
_registry_run_as() {
  local id="$2" prompt="$3" final_file="${4:-}" || return 3
  local workspace="${REGISTRY_WORKSPACE:-}" cli_log="${REGISTRY_CLI_LOG:-}" || return 3
  local bin field a via || return 3
  bin="$(registry_resolve_command "$id")" || return "$?"
  via="$(registry_prompt_via "$id")" || return 3
  registry_check_model "$id" || return 3
  field="args"
  case "$1" in
    auto)
      if [ -n "$final_file" ]; then
        if registry_has_final "$id"; then
          field="final_args"
        else
          case $? in 1) ;; *) return 3 ;; esac
        fi
      fi
      ;;
    native)
      if [ -z "$final_file" ]; then
        printf "registry: a native-capture run of model '%s' needs a final file; nothing was started\n" "$id" >&2
        return 3
      fi
      field="final_args"
      ;;
    *)
      echo "registry: unknown capture mode '$1'; nothing was started" >&2
      return 3
      ;;
  esac
  # Elements arrive NUL-delimited, so one holding a newline stays one (#130).
  # A template may be empty (a stdin CLI with no arguments), and bash 3.2 under
  # set -u calls an empty "${a[@]}" unbound. So every "${tmpl[@]}" below sits
  # behind a length check, and argv starts with the command, so it is never
  # empty. Not ${a[@]+"${a[@]}"}: under a caller's empty IFS, bash 3.2 expands
  # that to one word, all elements joined (#446).
  # An array local is declared and emptied in two steps: `local x=()` crashes
  # bash 3.2 and 4.4 when the caller has a readonly x, before any `||` (#437).
  # `read` without a name keeps an element's leading and trailing whitespace
  # whatever IFS is; `IFS= read` would lose it under a caller's readonly IFS.
  # REPLY is declared only here, after the command is resolved, so an
  # env_command that names REPLY still reads the caller's. The status of
  # _registry_model_array is not seen in these loops; every local name it uses is
  # also declared, on every path, by this function or by
  # registry_resolve_command above, so a caller's readonly one has already
  # stopped the call.
  local tmpl REPLY || return 3
  tmpl=()
  while read -r -d ''; do
    tmpl+=("$REPLY")
  done < <(_registry_model_array "$id" "$field")
  # The template that runs is the one just loaded, so it decides: a native run
  # whose template has no {final} would leave its answer nowhere the caller
  # looks (#299). The scan reuses `a`: a new local would inherit the export
  # (or readonly) attribute of a caller's variable of that name. It is
  # cleared first, so an empty template cannot leave a caller's value there.
  if [ "$1" = native ]; then
    a=""
    if [ "${#tmpl[@]}" -gt 0 ]; then
      for a in "${tmpl[@]}"; do
        [ "$a" != "{final}" ] || break
      done
    fi
    if [ "${a-}" != "{final}" ]; then
      printf "registry: model '%s' has no final_args template with {final}, so it cannot capture its final natively (its definition has none, or the models config changed after this run chose native capture); nothing was started\n" "$id" >&2
      return 3
    fi
  fi
  # registry_check_model checked the template that normally runs. A caller that
  # gives no final file to a model with final_args selects args instead, and an
  # argv model must carry the prompt there too (#119). Checked before the
  # prefixes are added: {prompt} in workspace_args or log_args is not delivery.
  if [ "$via" = argv ]; then
    local has_prompt=0 || return 3
    if [ "${#tmpl[@]}" -gt 0 ]; then
      for a in "${tmpl[@]}"; do
        [ "$a" != "{prompt}" ] || has_prompt=1
      done
    fi
    if [ "$has_prompt" = 0 ]; then
      printf "registry: model '%s' takes its prompt as an argument (prompt_via \"argv\") but its %s template has no {prompt}, so the CLI would never see the prompt; nothing was started\n" "$id" "$field" >&2
      return 3
    fi
  fi
  # Caller-gated prefixes: log_args, then workspace_args, then the template.
  if [ -n "$workspace" ]; then
    local ws || return 3
    ws=()
    while read -r -d ''; do
      ws+=("$REPLY")
    done < <(_registry_model_array "$id" workspace_args)
    if [ "${#ws[@]}" -gt 0 ]; then
      if [ "${#tmpl[@]}" -gt 0 ]; then tmpl=("${ws[@]}" "${tmpl[@]}"); else tmpl=("${ws[@]}"); fi
    fi
  fi
  if [ -n "$cli_log" ]; then
    local lg || return 3
    lg=()
    while read -r -d ''; do
      lg+=("$REPLY")
    done < <(_registry_model_array "$id" log_args)
    if [ "${#lg[@]}" -gt 0 ]; then
      if [ "${#tmpl[@]}" -gt 0 ]; then tmpl=("${lg[@]}" "${tmpl[@]}"); else tmpl=("${lg[@]}"); fi
    fi
  fi
  local argv || return 3
  argv=("$bin")
  if [ "${#tmpl[@]}" -gt 0 ]; then
    for a in "${tmpl[@]}"; do
      case "$a" in
        "{prompt}")  argv+=("$prompt") ;;
        "{final}")   argv+=("$final_file") ;;
        "{cwd}")     argv+=("$workspace") ;;
        "{cli_log}") argv+=("$cli_log") ;;
        *)           argv+=("$a") ;;
      esac
    done
  fi
  if [ "$via" = stdin ]; then
    # A here-string, not `printf | cli`: a pipeline writer would wait on a
    # child the CLI leaves holding stdin, and its SIGPIPE would need handling.
    # Without stdbuf the shell starts the CLI itself, through `command --`: a
    # bare command named like a function of this shell (a registry_* one, say)
    # would otherwise run that function (#370). stdbuf's execvp never sees a
    # function. A builtin of that name still wins over the executable here.
    _registry_pick_stdbuf
    _registry_launch_gate "$id" || return "$?"
    if [ -n "$_REGISTRY_STDBUF" ]; then
      "$_REGISTRY_STDBUF" -oL "${argv[@]}" <<< "$prompt"
    else
      command -- "${argv[@]}" <<< "$prompt"
    fi
    return
  fi
  local limit bytes || return 3
  limit="${REGISTRY_ARGV_MAX_BYTES:-131072}"
  case "$limit" in ''|*[!0-9]*) limit=131072 ;; esac
  # An argv template that runs always carries {prompt} (checked above).
  bytes="$(_registry_prompt_bytes "$prompt")" || return 3
  if [ "$bytes" -ge "$limit" ]; then
    printf "registry: model '%s' takes its prompt as one argument, and this prompt is %s bytes; Linux refuses a single argument of %s bytes or more. Bind the role to a model with \"prompt_via\": \"stdin\", or pass less context.\n" "$id" "$bytes" "$limit" >&2
    return 3
  fi
  # stdin from /dev/null: the prompt is already an argument, and a CLI that also
  # reads stdin would wait on a terminal or on a pipe nobody closes (#548).
  _registry_pick_stdbuf
  _registry_launch_gate "$id" || return "$?"
  if [ -n "$_REGISTRY_STDBUF" ]; then
    "$_REGISTRY_STDBUF" -oL "${argv[@]}" </dev/null
  else
    command -- "${argv[@]}" </dev/null
  fi
}

# registry_run_answer ID PROMPT [ANSWER_PATH [MODE]] — registry_run for a role whose
# output is an answer, streamed unchanged as it arrives (stderr stays on stderr).
#
# With ANSWER_PATH, this function also *captures* the answer there, and judges
# the run by that artifact rather than by stdout:
#
#   native capture   the model defines final_args, so the CLI writes its own
#                    last message to ANSWER_PATH. Its streamed stdout is a
#                    transcript, not the answer, and is not inspected.
#   stdout capture   the model has no final_args, so the copy of stdout this
#                    function already keeps is written to ANSWER_PATH. It is
#                    stdout alone — a caller's `2>&1` merge never reaches it.
#
# Capture belongs here because only here is the CLI's own exit status still in
# hand. A caller sees one number and cannot tell a CLI that chose to exit 5
# from this function judging stdout empty; a caller that tried to settle the
# question from a file on disk would either hide a real failure or, as measured,
# report a CLI that exited 0 and wrote a valid answer without printing anything
# as a failed run and drop its answer.
#
# With ANSWER_PATH, which of the two applies is read once, before the model is
# started, and that decision holds for the whole call (#299). A caller that has
# already decided it, and records that decision elsewhere (ask-researcher.sh's
# run metadata), passes it as MODE, `native` or `stdout`, and then this function
# reads no capture mode of its own (#334): a second read could disagree with the
# one the caller recorded. registry_run_native still refuses a template that is
# no longer a native one, and both runs still check the model's definition. MODE
# is only ever the fourth argument: a third is always the answer path.
#
# Returns, in priority order:
#   2 for a usage error — fewer than two or more than four arguments, or a MODE
#     that is not `native` or `stdout` or comes without an ANSWER_PATH — and
#     the model was not started;
#   3 when, with ANSWER_PATH, the model's definition or its capture mode cannot
#     be read, or a native run's final_args has no {final} (registry_run_native),
#     and, with or without it, when registry_run refuses or a readonly variable
#     of the caller is in the way (see the header) — the model was not started;
#   the model's exit code, when it is nonzero — an artifact never promotes it;
#   6 when the model exited 0 but the answer could not be inspected or captured
#     (the temp file could not be created or written, grep failed, or
#     ANSWER_PATH could not be written);
#   5 when the model exited 0 and produced no answer — with ANSWER_PATH, the
#     artifact is missing or holds nothing but whitespace; without it, stdout
#     was empty. agy's print mode soft-denies a tool it cannot prompt for,
#     prints guidance on stderr only and still exits 0, and that must not pass
#     for an answer;
#   0 otherwise.
#
# Without ANSWER_PATH the behaviour is unchanged: stdout is the answer and is
# inspected as before.
#
# registry_run must report the CLI's status itself, not rely on errexit.
#
# A copy of stdout goes to a private temp file that the subshell removes on
# exit. INT/TERM/HUP exit 130/143/129 (codes, not re-raised signals); bash runs
# those traps only once the pipeline ends, so prompt cancellation is up to
# whoever signals the process group. SIGKILL can leave the file behind.
registry_run_answer() {
  if [ "$#" -lt 2 ] || [ "$#" -gt 4 ] ||
     { [ "$#" -eq 4 ] && { [ -z "$3" ] || { [ "$4" != native ] && [ "$4" != stdout ]; }; }; }; then
    echo "registry_run_answer: usage: registry_run_answer ID PROMPT [ANSWER_PATH [native|stdout]]" >&2
    return 2
  fi
  # The subshell below assigns these four without `local`, which would hide an
  # exported variable of that name from an env_command (#336). Try them first, so
  # a caller's readonly one stops the call here and not after the model has run
  # (#437). A probe ended by a signal keeps that status.
  ( tmp="" answer_path="" statuses="" inspect="" ) || return "$(($? > 128 ? $? : 3))"
  (
    tmp=""
    trap '[ -z "$tmp" ] || rm -f "$tmp"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    set +e
    answer_path="${3:-}"
    tmp="$(umask 077 && mktemp "${TMPDIR:-/tmp}/registry-answer.XXXXXX")" || {
      echo "registry_run_answer: cannot create a temp file to inspect the answer" >&2
      exit 6
    }
    # Where the answer will be is decided once, before the run, and never read
    # again (#299): the models config may change while the CLI runs. The
    # decision is kept in the positional parameters, not a variable that a
    # model's env_command could resolve to. A native run that can no longer be
    # one starts nothing (registry_run_native, rc 3). A MODE the caller passed
    # is that decision, already taken.
    if [ "$#" -eq 4 ]; then
      :
    elif [ -n "$answer_path" ]; then
      registry_check_model "$1" || exit 3
      if registry_has_final "$1"; then
        set -- "$1" "$2" "$answer_path" native
      else
        case $? in 1) ;; *)
          printf "registry_run_answer: cannot tell where model '%s' would leave its answer; nothing was started\n" "$1" >&2
          exit 3
          ;;
        esac
        set -- "$1" "$2" "$answer_path" stdout
      fi
    else
      set -- "$1" "$2" "" stdout
    fi
    if [ "$4" = native ]; then
      registry_run_native "$1" "$2" "$3" | tee "$tmp"
    else
      registry_run "$1" "$2" | tee "$tmp"
    fi
    statuses=("${PIPESTATUS[@]}")
    if [ "${statuses[0]}" -ne 0 ]; then
      [ "${statuses[1]}" -eq 0 ] || echo "registry_run_answer: tee also failed (rc=${statuses[1]})" >&2
      exit "${statuses[0]}"
    fi
    if [ "${statuses[1]}" -ne 0 ]; then
      echo "registry_run_answer: tee failed (rc=${statuses[1]}); the answer could not be inspected" >&2
      exit 6
    fi
    # What the answer is, and where to look for it.
    inspect="$tmp"
    if [ "$4" = native ]; then
      inspect="$answer_path"
    elif [ -n "$answer_path" ]; then
      if ! cat "$tmp" > "$answer_path"; then
        echo "registry_run_answer: could not capture the answer to $answer_path" >&2
        exit 6
      fi
      inspect="$answer_path"
    fi
    if [ -n "$answer_path" ] && { [ ! -f "$inspect" ] || [ ! -r "$inspect" ]; }; then
      printf "registry: model '%s' exited 0 without leaving an answer at %s — treating as failure (rc=5)\n" "$1" "$inspect" >&2
      exit 5
    fi
    # LC_ALL=C: bytes that are not UTF-8 are an answer too (#480). Only ASCII
    # whitespace is whitespace.
    LC_ALL=C grep -q '[^[:space:]]' "$inspect"
    case "$?" in
      0) exit 0 ;;
      1)
        printf "registry: model '%s' exited 0 with no answer — treating as failure (rc=5)\n" "$1" >&2
        exit 5
        ;;
      *)
        echo "registry_run_answer: could not inspect the answer (grep failed)" >&2
        exit 6
        ;;
    esac
  )
}

# registry_extract_response <log-file>
#   Echo the model output a wrapper logs between its '=== RESPONSE ===' header
#   and trailing '=== END (rc=...) ===' marker. Used to synthesize a *.final.md
#   for models lacking native final-message capture. LC_ALL=C: the log is read as
#   bytes, so a byte that is not UTF-8 cannot fail awk (#480).
registry_extract_response() {
  local log="$1" || return 3
  [ -f "$log" ] || return 1
  LC_ALL=C awk '
    /^=== RESPONSE ===$/   { inblk=1; buf=""; next }
    /^=== END \(rc=/       { if (inblk) { printf "%s", buf }; inblk=0; buf=""; next }
    inblk                  { buf = buf $0 "\n" }
    END                    { if (inblk) printf "%s", buf }
  ' "$log"
}
