# pandas-studio agent-team-plugins

Claude Code and Codex plugin marketplace from pandas-studio's YouTube series on multi-CLI agent teams. Plugins coordinate companion CLIs (Antigravity, Codex, Claude) for development, debate, iteration, specification, and evaluation. Live tmux views are optional; Eval Trio produces a private report.

`dev-trio`, `debate-conductor`, `ralph-trio`, and `spec-trio` support **Codex as PM**. The CLI engine
is shared; each host loads its own skills and PM policy. See
[dev-trio Codex usage](./dev-trio/README.md#codex-pm) and
[debate-conductor Codex usage](./debate-conductor/README.md#codex-pm).
Debate Conductor also supports [Antigravity as PM](./debate-conductor/README.md#antigravity-pm).

## Install the marketplace in Claude Code

```bash
# Inside any Claude Code session
/plugin marketplace add pandas-studio/agent-team-plugins
```

Then install the plugins you want:

```bash
/plugin install dev-trio@pandas-studio
/plugin install debate-conductor@pandas-studio
/plugin install ralph-trio@pandas-studio
/plugin install spec-trio@pandas-studio
/plugin install eval-trio@pandas-studio
/plugin install langgraph-conductor@pandas-studio
```

## Install the marketplace in Codex

```bash
codex plugin marketplace add /absolute/path/to/agent-team-plugins
codex plugin add dev-trio@pandas-studio
codex plugin add debate-conductor@pandas-studio
codex plugin add ralph-trio@pandas-studio
codex plugin add spec-trio@pandas-studio
codex plugin add eval-trio@pandas-studio
```

## Install plugins in Antigravity (`agy`)

```bash
for p in dev-trio debate-conductor ralph-trio spec-trio eval-trio runtime; do
  agy plugin install "/absolute/path/to/agent-team-plugins/$p" --scope user
done
```

## Plugins

| Name | Roles | Episode | Status |
| :--- | :--- | :--- | :--- |
| [dev-trio](./dev-trio) | Claude or Codex=PM/Coder · configurable research/review CLIs | EP A | shipped |
| [debate-conductor](./debate-conductor) | Claude, Codex or Antigravity=PM · configurable generator/critic CLIs | EP B | shipped |
| [ralph-trio](./ralph-trio) | Claude or Codex=Planner/Coder · configurable research/review CLIs | EP C | shipped |
| [spec-trio](./spec-trio) | Claude or Codex=Planner/Coder · spec-gated review loop | EP D | shipped |
| [eval-trio](./eval-trio) | Fixed checks · Challenger · Judge | EP E | preview |
| [langgraph-conductor](./runtime) | Durable planner/researcher/coder/reviewer graph | Guide v1 | preview |

## Practical scenarios

Looking for an end-to-end workflow? The [practical scenarios (한국어)](./scenarios/README.md)
combine these plugins for a reproducible bug fix, a compatibility-preserving
refactor, and a design decision followed by spec-driven implementation. Each
guide includes editable inputs and explains how to check the resulting evidence.

Candidate plugins that would close the manual hand-offs between these stages are
collected in [plugin ideas (한국어)](./ideas/README.md).

## Shared model configuration

The role-based plugins resolve their companion CLIs through a **shared model registry**. A *model* is a named CLI adapter (how to spawn a CLI and feed it a prompt); a *role* (e.g. `dev-trio.researcher`) is bound to a model. Seven models ship built-in — `agy`, `codex`, `codex-plan`, `codex-write`, `codex-no-memories`, `claude`, `claude-write` — and the default bindings match the role tables, so **zero configuration is required**. `claude-write` is `claude` plus `--permission-mode acceptEdits`: headless `claude -p` cannot edit files without it, so only roles meant to write are bound to it. `codex-plan` uses a read-only sandbox and `codex-write` uses workspace-write. `codex-no-memories` is `codex` plus `-c features.memories=false`, for reviews that should not receive the memory summary from earlier Codex sessions.

To customise, use the `agent-team-models` CLI. It is on PATH whenever either plugin is active; both plugins ship an identical copy and operate on the **same** config file:

```bash
agent-team-models list                                # models + current role bindings
agent-team-models doctor                              # validate config, check binaries on PATH
agent-team-models preset add kimi-code                # install the Kimi Code preset
agent-team-models set-role dev-trio.reviewer kimi-code
agent-team-models add my-llm --command my-cli --arg -p --arg '{prompt}'
agent-team-models remove kimi-code --force --fallback codex
```

Config lives at `$AGENT_TEAM_MODELS_CONFIG`, else `${XDG_CONFIG_HOME:-~/.config}/agent-team-plugins/models.json`. A malformed config is refused, never replaced by the built-in defaults: a path that exists but is not a regular file, a file that is not UTF-8, is empty or holds more than one JSON document, a root that is not an object, `models` or `roles` that are not objects, a role binding that is not a string, a model id or role binding holding a control character (the shell would drop a trailing newline), or a model definition that is not an object. Every query that reads it then fails with rc 3 and `registry: config <reason>: <path>` on stderr, so a research, review, debate or Ralph call stops before starting a model; `agent-team-models list` and `show` exit 3, `doctor` reports it as `[FAIL]`, and every command that would change the file (`preset add`, `add`, `edit`, `remove`, `set-role`) exits 2 without writing. Fix or move the file; the Python runtime refuses the same files (`RegistryError`). **Upgrading:** a malformed config used to be ignored with a warning, so calls ran on the built-in models; they now stop instead.

**Roles and their defaults:**

| Role | Default model | Per-role model env override |
| :--- | :--- | :--- |
| `dev-trio.researcher` | `agy` | `DEV_TRIO_RESEARCHER_MODEL` |
| `dev-trio.reviewer` | `codex`; under a Codex PM `ask-reviewer.sh` defaults to `claude` | `DEV_TRIO_REVIEWER_MODEL` |
| `debate-conductor.generator` | `agy` from Claude/Codex, `claude` from agy | `DEBATE_GENERATOR_MODEL` |
| `debate-conductor.critic` | `codex` from Claude/agy, `claude` from Codex | `DEBATE_CRITIC_MODEL` |
| `langgraph-conductor.planner` | `claude` | `LANGGRAPH_CONDUCTOR_PLANNER_MODEL` |
| `langgraph-conductor.coder` | `claude-write` | `LANGGRAPH_CONDUCTOR_CODER_MODEL` |
| `langgraph-conductor.researcher` | `agy` | `LANGGRAPH_CONDUCTOR_RESEARCHER_MODEL` |
| `langgraph-conductor.reviewer` | `codex` | `LANGGRAPH_CONDUCTOR_REVIEWER_MODEL` |
| `ralph-trio.worker` | `claude-write` from Claude, `codex-write` from Codex | `RALPH_TRIO_WORKER_MODEL` |
| `ralph-trio.planner` | `claude` from Claude, `codex-plan` from Codex | `RALPH_TRIO_PLANNER_MODEL` |
| `ralph-trio.coder` | `claude-write` from Claude, `codex-write` from Codex | `RALPH_TRIO_CODER_MODEL` |
| `spec-trio.planner` | `claude` from Claude, `codex-plan` from Codex | `SPEC_TRIO_PLANNER_MODEL` |
| `spec-trio.coder` | `claude-write` from Claude, `codex-write` from Codex | `SPEC_TRIO_CODER_MODEL` |

## Team namespaces

Every plugin scopes its logs and state under a **team name** so parallel tmux
windows and herdr tabs don't collide. `$AGENT_TEAM` decides when it is set.
Otherwise, inside tmux: the `@team-name` window option → the tmux session name →
`default`; outside tmux, in herdr: the herdr tab → `default`; anywhere else:
`default`. The name must match `[A-Za-z0-9][A-Za-z0-9._-]*` (max 48 chars)
because it becomes a path component.

The sources are treated differently on purpose:

- **`$AGENT_TEAM`** is an identifier you chose deliberately. An unusable value is
  a hard error (exit 2) rather than something silently rewritten under you.
  The alphabet is ASCII in every locale. Under some Linux locales (GNU grep
  with `en_US.UTF-8`) a name with a non-ASCII letter such as `é` used to pass
  this check and is now refused; its logs and state are still on disk under
  the old name, so pick an ASCII name and rename that directory to keep them.
- **tmux window / session names** are *derived* — you never picked them as a path
  component, and names like `my project` or `feat/x` are ordinary. These are
  sanitized to the allowed character set with a warning on stderr.
- **A herdr tab** (outside tmux, `HERDR_ENV=1`) is named from `HERDR_TAB_ID`,
  which herdr sets in every pane it creates in the tab: `w6:t2` becomes the
  team `herdr-w6-t2`. Only the environment is read, so a wrapper, the wrappers
  it starts and a dashboard in a pane created in the same tab agree as long as
  they share `AGENT_TEAM` and the log-root overrides, and renaming the tab
  changes nothing. An empty `HERDR_TAB_ID` means `default`, quietly. `:` becomes
  `-`, so an id that already holds `-` or has an empty field could share a
  name with another tab; that id, and one whose name fails the rule above
  (characters or the 48-character limit), is not repaired: the team is
  `default`, with one warning on stderr. Inside tmux herdr is never consulted, even when tmux names
  nothing. A pane keeps the id it was created with: after it is moved to
  another tab it still writes to its first tab's team. Create a new pane in
  the new tab, or set `AGENT_TEAM`.

**Upgrading inside herdr.** These runs used to share the team `default`, so
their logs and state now go to a new directory per tab, and nothing written
under `default/` is moved. Restart dashboards and viewers that were started
before the upgrade. To carry on work that was started under `default`, pin the
old name with `AGENT_TEAM=default`:

- A Ralph loop in progress keeps its iteration counter and prompt hash under
  `state/<team>/`, and the Stop hook inherits its environment from the Claude
  process. Export the pin in the shell first and start (or resume) Claude from
  that shell; exporting it after Claude is running does not reach the hook,
  which then starts from zero.
- `ralph-meta.sh --since-latest-run` needs the pin to find a link written
  under `default/`.

`debate.sh --continue-from` needs no pin: the role logs of the new rounds and
their `latest-gen.log` / `latest-crit.log` links go to the directory that
holds the debate, as its `latest-debate` link always has, whatever team the
caller is in.

Tab ids belong to one herdr server, so two servers working in one checkout can
share a name; set `AGENT_TEAM` to keep them apart.

**Resolution precedence.** Which *model* runs a role: CLI flag (`--model`, `--primary-gen`/`--primary-crit`) → per-role env var → continued debate metadata where applicable → config binding → built-in default. Which *binary* runs a model: legacy per-role `*_CLI` (`RESEARCHER_CLI`, `REVIEWER_CLI`, `GENERATOR_CLI`, `CRITIC_CLI`) → the model's own env override (`AGY_CLI`, `CODEX_CLI`, `CLAUDE_CLI`, `KIMI_CLI`) → its built-in command. Existing env overrides retain this precedence. Debate wrappers for models with `final_args` must forward all arguments, including native final-capture options; see the [debate wrapper contract](debate-conductor/README.md#model-configuration).

A model definition is a CLI adapter: a `command`, an optional `env_command` (env var that overrides the binary), an `args` argv template in which `{prompt}` marks the argument that carries the prompt (a stdin model leaves it out, see below; for any other model the template that runs must have it, or the CLI would run without the prompt, so the registry refuses it, rc 3. The wrappers pass a final file, so a non-empty `final_args` is the template that runs; a direct `registry_run` without a final file runs `args` and is refused there if `args` lacks `{prompt}`), and an optional `final_args` template (with `{final}`, and `{prompt}` on the same terms) for CLIs that can write their last message to a file. A non-empty `final_args` must hold `{final}` as one whole element, since that is how the CLI learns where to write; `[]` means the model has no native capture. Models without `final_args` still produce a compatible `*.final.md` — it is synthesised from the streamed transcript.

**Whose `env_command` value.** Every script that resolves a model's CLI — `ask-reviewer.sh`, `ask-researcher.sh`, `dev-trio-doctor.sh`, both copies of `agent-team-models`, `debate.sh` and its generator and critic wrappers, `ralph-trio.sh`, `ralph-solo.sh` and `spec-trio.sh` — reads the `env_command` variable from a copy of the environment it started with, so a variable the script or the registry sets for itself (`LOG`, `PROMPT`, `id`, …) never stands in for yours (#317, #331). A script of your own that sources `lib/registry.sh` without taking that copy gets the value a child process would get, read with `printenv` when the CLI is resolved (#336): a shell variable you did not export, an array, or a nameref's target never stands in. Two cases still can, both because a variable the registry assigns can itself be exported: a name you exported that a registry function also declares as a local (`id`, …) reads the local's value, because a bash local inherits the export attribute (measured on bash 3.2, 4.4, 5.2 and 5.3); and under `set -a` every variable the registry assigns is exported. `_` reads as unset there. When `printenv` cannot be run from the default PATH, or exits with anything but 0 or 1, the resolution fails with rc 3 and starts nothing, rather than running the model's `command` in place of your override (#438). That copy lives in two arrays, so `_REGISTRY_ENV_NAMES` and `_REGISTRY_ENV_VALUES` are refused as an `env_command` (rc 3) whenever the resolution reaches the `env_command`, that is unless a legacy `*_CLI` override is set. The copy is taken when bash has finished starting, so it holds the exported values bash left, which are not always what you passed: bash sets or rewrites some names at startup. Those are not copied, and neither are `_`, `IFS`, `SHELLOPTS` and `BASHOPTS`, which bash keeps itself: `PWD`, `SHLVL`, `OPTIND`, `OPTERR`, `BASH`, `BASH_VERSION`, `BASHPID`, `BASH_ARGV0`, `BASH_SUBSHELL`, `BASH_COMMAND`, `BASH_MONOSECONDS`, `EPOCHSECONDS`, `EPOCHREALTIME`, `SRANDOM`, `RANDOM`, `SECONDS`, `LINENO`, `HISTCMD`, `COMP_WORDBREAKS` and `PS4` (the union measured on bash 3.2, 4.4, 5.2 and 5.3, skipped on every version, also where a name happens to keep your value); `PPID`, `BASH_VERSINFO`, `PS1` and `PS2` do not reach the copy either, nor does `OLDPWD` on bash 3.2; bash 4.4 and later keep an `OLDPWD` that names an existing directory, and then the copy holds your value. An `env_command` naming any of these reads as unset (except `PPID` under `bash -a`, below, and such an `OLDPWD`, which hold the value bash kept): a legacy `*_CLI` override wins if one is set, otherwise the model's `command` runs, or the call fails with rc 3 when the model has no `command`. Under `bash -a` the shell's own variables that are not skipped (`HOSTTYPE`, `UID`, `PPID`, …) are in the copy too. The debate's generator and critic do not resolve the CLI themselves: `debate.sh`'s preflight resolves and checks the command value once per role and model, and hands that value to the role (#353), so a variable `debate.sh` exports itself (`DEBATE_ROLE_LOG_DIR`) or empties at startup (`CONVERGED`), or a models config edited after the preflight, does not change which command the role runs (its arguments are still read from the config when the role starts). A bare command name (`claude`) is still looked up in `PATH` when the role starts. **Known limits.** A script started by another wrapper takes its copy from that wrapper's environment: `ask-reviewer.sh` and `ask-researcher.sh` started by `ralph-trio.sh` or `spec-trio.sh`, and `ask-reviewer.sh` started by `ralph-meta.sh`; and `debate.sh` started by `ralph-debate.sh` or `run-debate.sh`. An `env_command` naming a variable the starting wrapper exports itself, or one it assigns that you had exported, can therefore resolve to a different value from the one you set. And the setup check that `ask-researcher.sh` prints after a failed run sets `DEV_TRIO_PM_HOST`, `DEV_TRIO_RESEARCHER_MODEL` and `AGENT_TEAM_MODELS_CONFIG` itself; with an `env_command` naming one of them, that check can look at a different executable or model than the run did, or refuse the model as unregistered. The hint also resolves the model again after the failure, from the models config as it is then and from the copy (where a `RESEARCHER_CLI` that a `BASH_ENV` file set without exporting it is missing), so if either differs from what the run used, the hint can name an override the run did not use.

**Readonly variables of a direct caller.** If a script of your own that sources `lib/registry.sh` has a `readonly` variable named like a local of a registry function the call uses (`id`, `prompt`, …), the call fails with rc 3 and starts nothing; bash names the variable on stderr (#437). Before, it could run with your variable's value in place of the argument. A readonly `IFS` is fine, and so is an empty one, readonly or not: template elements still reach the CLI as written. Before #446, bash 3.2 joined them into one argument under an empty `IFS` and started the CLI with it.

`args` is required; it may be `[]` for a stdin CLI that takes no arguments. Each template element reaches the CLI exactly as written, newlines included, so an element holding a NUL byte is refused; `workspace_args` and `log_args`, when present, are checked the same way. `args` may not hold `{final}`, and neither `args` nor `final_args` may hold `{cwd}` / `{cli_log}` (those belong in `workspace_args` / `log_args`), because the bash library and the Python runtime would expand them differently anywhere else; for the same reason `workspace_args` and `log_args` may hold only `{cwd}` / `{cli_log}`, not `{prompt}` or `{final}` (the runtime never applies these prefixes). `command`, when present, must be a non-empty string without control characters (a trailing newline would be stripped by the shell), and `env_command` an environment variable name (or empty). The bash library (`lib/registry.sh`) and the runtime (`registry.py`) apply one rule, and `runtime/tests/test_registry_differential.py` checks that they agree. **Upgrading:** a custom model that has no `args`, has one of those placeholders in the wrong template (including `{prompt}` or `{final}` in a prefix), or has a `command` / `env_command` of the wrong type now fails with rc 3 instead of running; `agent-team-models doctor` names it. **Upgrading (#330):** a custom model whose non-empty `final_args` has no `{final}` was accepted when saved, yet no native capture of it could work; it is now refused like the cases above. `add` and `edit` refuse to save it (rc 2, config unchanged) — including an `edit` of such a stored model that changes only `command`, `args`, or delivery together with its args (`--stdin`/`--argv` with `--arg`) and leaves `final_args` as it is, because `edit` checks the definition it would save. `doctor` marks it `[FAIL]` (rc 1). Every attempt to run it through the bash library returns rc 3 and starts nothing, a direct `registry_run` without a final file (which runs `args`) included, and the runtime raises `RegistryError`. To repair it, give the whole corrected template with `edit <id> --final-arg …`, `{final}` included; no flag removes `final_args`, so a model that should have none is fixed in the config file, or with `remove` and `add`.

**Where the prompt goes.** By default `{prompt}` is one argument. Linux refuses a single argument of 128 KiB or more before the CLI even starts (macOS only caps the total), so the registry refuses such a prompt itself, on every platform, with rc 3 and the byte count; `REGISTRY_ARGV_MAX_BYTES` moves the 131072-byte limit. A model with `"prompt_via": "stdin"` takes the prompt on stdin instead, and its templates hold no `{prompt}`; the built-in `agy`, `claude`, `claude-write`, `codex` and `codex-no-memories` models work this way (`agy --input-format text --output-format text`, `claude -p`, `codex exec … -`). Add one with `agent-team-models add my-llm --command my-cli --stdin` (args default to `-p`), or switch an existing one with `edit my-llm --stdin --arg …`. `agent-team-models doctor` flags a stdin model that still has `{prompt}` in a template, and an argv model whose running template — `final_args` when non-empty, otherwise `args` — has none; `add` and `edit` refuse to save either. **Upgrading:** a custom argv model without `{prompt}` used to run without its prompt and report success; it now fails with rc 3 (`RegistryError` in the runtime). Run `agent-team-models doctor` after upgrading, and fix a `[FAIL]` model by adding `{prompt}` to its template (`edit <id> --arg …`) or by moving it to stdin (`edit <id> --stdin --arg …`).

### Example: route reviews through Kimi Code

```bash
agent-team-models preset add kimi-code         # model kimi-code: command=kimi, env_command=KIMI_CLI
export KIMI_CLI=/path/to/kimi                   # only if kimi isn't already on PATH as `kimi`
agent-team-models set-role dev-trio.reviewer kimi-code
agent-team-models doctor                        # confirm: reviewer -> kimi-code, binary resolves
```

`jq` (1.6+) is required for the registry.

## Pattern

Every plugin in this marketplace follows broadly the same layout. Skill set varies per pattern (`dev-trio` ships `bootstrap`/`research`/`review`/`install-pm`; `debate-conductor` ships `bootstrap`/`run`/`continue`), but the directory shape is stable:

```
<plugin>/
├── .claude-plugin/plugin.json
├── skills/
│   ├── bootstrap/SKILL.md   # one-time tmux layout setup
│   └── <verb>/SKILL.md      # the orchestration entry points
├── bin/                     # on PATH while plugin is active
│   └── *.sh                 # tmux/bootstrap helpers + user-facing wrappers
├── lib/                     # internal — invoked by the bin/ scripts
│   ├── *.sh                 # engine (or shared helpers like manifest.sh)
│   └── roles/*.md           # role prompts for companion CLIs
└── <topics/|tmux/|...>      # plugin-specific assets (canned topics, keybindings)
```

`dev-trio`, `debate-conductor`, `ralph-trio`, and `spec-trio` use separate
`claude-skills/` and `codex-skills/` selected by each host manifest. Their Codex
PM policies install into a workspace's `AGENTS.md` only when requested.

The four legacy plugins remain Bash-first. `langgraph-conductor` adds an optional Python 3.12 runtime pinned with `uv`; it orchestrates the same CLI adapters and does not call model-provider APIs directly. `jq` is required for the Bash [shared model registry](#shared-model-configuration).

## Develop locally

```bash
git clone git@github.com:pandas-studio/agent-team-plugins.git
cd agent-team-plugins
claude --plugin-dir ./dev-trio           # load one plugin
claude --plugin-dir ./debate-conductor
claude --plugin-dir ./ralph-trio
claude --plugin-dir ./spec-trio
claude --plugin-dir ./eval-trio

codex plugin marketplace add "$(pwd)"
codex plugin add debate-conductor@pandas-studio

cd runtime
uv sync --frozen --python 3.12 --extra dev
uv run pytest
```

`/reload-plugins` picks up edits without restarting Claude Code.

## License

[MIT](./LICENSE).
