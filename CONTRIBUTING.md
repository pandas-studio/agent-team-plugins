# Contributing

Bug reports, ideas and pull requests are welcome. Report a security problem
[privately](./SECURITY.md), not in an issue. The
[code of conduct](./CODE_OF_CONDUCT.md) applies everywhere in this project.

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

## Checks

From the repository root, with Python 3.11 or newer as `python3` (CI uses 3.12):

```bash
bash scripts/check.sh          # the suite CI runs on Ubuntu and macOS
```

A change to a plugin outside its `tests/` needs a higher version in every file
that carries that plugin's version, because the marketplace cache refreshes only
when the version changes. That is each host's `plugin.json`, and for `runtime`
also `pyproject.toml`, `uv.lock` and `src/agent_team_graph/__init__.py`.
`scripts/check-version-bump.py` enforces it.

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

The four legacy plugins remain Bash-first. `langgraph-conductor` adds an optional Python 3.12 runtime pinned with `uv`; it orchestrates the same CLI adapters and does not call model-provider APIs directly. `jq` is required for the Bash [shared model registry](docs/configuration.md#shared-model-configuration).
