# agent-team-plugins

**Have a different AI check the work your coding agent just did.**

These plugins let Claude Code or Codex lead a small team of coding CLIs. One
model writes the code, and another one reviews it, researches for it or argues
against it. They run the CLIs you have already installed and logged in to, and
each run is saved as files you can read afterwards.

## See it work

Claude Code has just added this function, and nothing is committed yet:

```python
def page_count(items, size):
    """Number of pages needed to show every item."""
    return len(items) // size
```

You type `/dev-trio:review`. Codex reads the uncommitted change and answers:

> **NEEDS-FIX** — `page_count` undercounts pages whenever the final page is partially filled.
>
> **Blocker** · `pager.py:9` — Floor division excludes the final partial page.
> `page_count([1, 2, 3], 2)` returns `1` instead of `2` →
> Use `(len(items) + size - 1) // size` for positive page sizes.

This is real output, shortened: the review also reported two Major findings. It
took 26 seconds on a one-file repository, and a larger change takes longer.
`/dev-trio:review -m claude` sends the same change to Claude instead, which
found the same bug.

## Quick start

You need macOS or Linux (on Windows, WSL), [Claude Code](https://code.claude.com/docs),
the [Codex CLI](https://developers.openai.com/codex/cli) logged in, Python 3.9+
and `jq` 1.6+.

1. Go to the root of a Git repository that has at least one commit, and start
   Claude Code:

   ```bash
   claude
   ```

2. Add the marketplace and install the first plugin:

   ```text
   /plugin marketplace add pandas-studio/agent-team-plugins
   /plugin install dev-trio@pandas-studio
   /reload-plugins
   ```

3. Change some code, leave it uncommitted, and ask for a review:

   ```text
   /dev-trio:review
   ```

The answer starts with one of three verdicts: `SHIP`, `NEEDS-FIX` or `DISCUSS`
(it needs more context or a decision). Findings are sorted into Blocker, Major and Minor.

If something fails, ask Claude to run `dev-trio-doctor.sh`. It checks the setup
without calling a model. An `unsafe log` or `unsafe team log` error
means the transcript folder failed a safety check;
[Logs](./dev-trio/README.md#logs) explains the rules.

Using another host? See [Codex](#install-the-marketplace-in-codex) or
[Antigravity](#install-plugins-in-antigravity-agy).

## Choose a plugin

Start with dev-trio. ralph-trio's reviewed loop and its audit command, spec-trio
and full eval-trio runs use it for their reviews. Live tmux views are optional.

| You want to | Plugin | Start with |
| :--- | :--- | :--- |
| Get a change reviewed, or a question researched, by another model | [dev-trio](./dev-trio) | `/dev-trio:review`, `/dev-trio:research` |
| Test a design decision by having two models argue it | [debate-conductor](./debate-conductor) | `/debate-conductor:run` |
| Work through a backlog in a loop, with each task reviewed | [ralph-trio](./ralph-trio) | `/ralph-trio:bootstrap` |
| Build a feature against a written spec, with scope checks | [spec-trio](./spec-trio) | `/spec-trio:bootstrap` |
| Judge a finished result with fixed checks and counterexamples, in a private report | [eval-trio](./eval-trio) (preview) | `/eval-trio:evaluate` |
| Run the whole cycle so it can resume, with your approval before shipping | [langgraph-conductor](./runtime) (preview) | `/langgraph-conductor:conduct` |

For complete workflows, the [practical scenarios (한국어)](./scenarios/README.md)
walk through a bug fix, a refactor that must stay compatible, and a design
decision that becomes a spec and then code.

## Is this the right tool?

**It fits when** you want to choose which model reviews which, to lead from
Codex as well as Claude Code, or to go beyond single reviews to debates, loops
and spec-checked work.

**Something smaller fits when** you only want Codex reviews inside Claude Code.
OpenAI's own [codex-plugin-cc](https://github.com/openai/codex-plugin-cc) does
that.

Before you start, know that:

- **Every review, research call and debate round is a real model call.** With a
  hosted model it uses your quota or API credit, and the code or text it reads
  goes to that provider.
- **A reviewer is told not to edit, but the plugin does not enforce it.** The
  Codex reviewer runs in the sandbox your own Codex settings give the project,
  which can allow writing ([#265](https://github.com/pandas-studio/agent-team-plugins/issues/265)).
- **The coding loops in ralph-trio and spec-trio edit and commit code.** Run
  them on a separate branch or worktree.
- **Transcripts are saved inside your project by default.** The plugins keep the
  folders they create for them out of Git. That leaves three cases: folders that
  were there before a run, such as those made before [dev-trio 0.8.107](./dev-trio/README.md#logs),
  [debate-conductor 0.5.95](./debate-conductor/README.md#logs),
  [ralph-trio 0.5.49](./ralph-trio/README.md#workspace-artifacts),
  [spec-trio 0.3.41](./spec-trio/README.md#workspace-artifacts) or
  [langgraph-conductor 0.1.21](./runtime/README.md#what-the-run-saves); context
  files in `.debate-conductor/log/`; and a write that failed with a warning. To
  cover all of them, exclude the folders in your clone:

  ```bash
  printf '\n%s' .dev-trio/ .debate-conductor/ .ralph-trio/ .spec-trio/ .agent-team/ '' >> "$(git rev-parse --git-path info/exclude)"
  ```

  `.agent-team/` belongs to langgraph-conductor. eval-trio writes to the folder
  you name; choose one outside the project.
- **A second model still misses bugs.** `SHIP` means that reviewer found nothing
  that blocks. It does not replace your tests.

## Supported hosts

The host is the tool you type in. It leads the team, and the other CLIs work for it.

| Plugin | Claude Code | Codex | Antigravity |
| :--- | :--- | :--- | :--- |
| dev-trio | Yes | Yes | Experimental |
| debate-conductor | Yes | Yes | Yes |
| ralph-trio | Yes | Yes | No |
| spec-trio | Yes | Yes | No |
| eval-trio | Yes | Yes | Yes |
| langgraph-conductor | Yes | No | Yes |

- **Yes** means that the commands below installed the plugin into an empty
  configuration and its main command then ran. This was checked on macOS on
  2026-12-23, with stand-ins for the model CLIs, so it does not show how well a
  model does the job.
- **Experimental:** in Antigravity, dev-trio runs with its Codex settings. Reviews
  work, but its PM policy goes to `AGENTS.md`, and a review by Antigravity itself
  is recorded as independent ([#502](https://github.com/pandas-studio/agent-team-plugins/issues/502)).
- **No:** in Antigravity, ralph-trio and spec-trio do not find the plugins they
  depend on ([#500](https://github.com/pandas-studio/agent-team-plugins/issues/500)).
  langgraph-conductor has no Codex version.

This table is about the host only. Codex and Antigravity can fill roles in every
plugin, whichever host leads.

## Install the marketplace in Claude Code

```text
/plugin marketplace add pandas-studio/agent-team-plugins
/plugin install dev-trio@pandas-studio
/plugin install debate-conductor@pandas-studio
/plugin install ralph-trio@pandas-studio
/plugin install spec-trio@pandas-studio
/plugin install eval-trio@pandas-studio
/plugin install langgraph-conductor@pandas-studio
```

## Install the marketplace in Codex

```bash
codex plugin marketplace add pandas-studio/agent-team-plugins --ref main
codex plugin add dev-trio@pandas-studio
codex plugin add debate-conductor@pandas-studio
codex plugin add ralph-trio@pandas-studio
codex plugin add spec-trio@pandas-studio
codex plugin add eval-trio@pandas-studio
```

Skills start with `$` in Codex, for example `$dev-trio:review`, and Claude
reviews by default. See Codex as PM in
[dev-trio](./dev-trio/README.md#codex-pm) and
[debate-conductor](./debate-conductor/README.md#codex-pm).

## Install plugins in Antigravity (`agy`)

```bash
git clone https://github.com/pandas-studio/agent-team-plugins.git
cd agent-team-plugins
for p in debate-conductor eval-trio runtime dev-trio; do
  agy plugin install "$PWD/$p" --scope user
done
```

dev-trio is experimental here, but the model reviews in eval-trio need it. For debates, see
[Antigravity as PM](./debate-conductor/README.md#antigravity-pm).

## Update and remove

### Update

If a langgraph-conductor run is waiting for your approval, approve or reject it
first. A new version may refuse to continue it.

**Claude Code** does not update these plugins by itself unless you
[turn auto-update on](https://code.claude.com/docs/en/discover-plugins#keep-plugins-updated)
for the marketplace. To update now, run both commands in a terminal, the second
one for each plugin you use. Without the first, the second can call an old
version the latest.

```bash
claude plugin marketplace update pandas-studio
claude plugin update dev-trio@pandas-studio
```

Then restart Claude Code.

**Codex** updates the installed plugins together with the marketplace:

```bash
codex plugin marketplace upgrade pandas-studio
```

**Antigravity** keeps its own copy, so pull and install again. Run this in the
folder you cloned, and keep only the plugins you use in the list (`runtime` is
langgraph-conductor):

```bash
git pull && for p in debate-conductor eval-trio runtime dev-trio; do
  agy plugin install "$PWD/$p" --scope user
done
```

Some things are copies that an update does not reach:

- **PM policies.** If you ran an `install-pm` skill in a project, run it again
  there and start a new session.
- **langgraph-conductor** needs its setup again: ask the host to run
  `langgraph-conduct-setup`.
- **A scheduled ralph-trio run** may still point at the old plugin folder. See
  [Scheduled solo runs](./ralph-trio/README.md#scheduled-solo-runs-with-launchd-or-cron).

### Remove

First undo what you set up yourself, while the plugin is still there:

- **The ralph-trio Stop hook:** delete the entry that runs `stop-hook.sh` from the
  project's `.claude/settings.local.json`.
- **A scheduled ralph-trio run:** `launchctl unload -w ~/Library/LaunchAgents/com.user.ralph.plist`,
  then delete that file. With cron, delete the line you added. Delete the wrappers
  `~/bin/ralph-solo` and `~/bin/ralph-overnight` if you made them.
- **Open debate views in tmux:** ask the host to run debate-conductor's
  `team-3pane.sh --prune`. It prints a command for each view that can
  be closed; it leaves out views that are attached or were
  used in the last hour.

Then remove the plugin from the host you no longer want it in:

| Host | Command |
| :--- | :--- |
| Claude Code | `claude plugin uninstall dev-trio@pandas-studio` |
| Codex | `codex plugin remove dev-trio@pandas-studio` |
| Antigravity | `agy plugin uninstall dev-trio` |

To remove the marketplace too, use `claude plugin marketplace remove pandas-studio`,
which also uninstalls its plugins, or `codex plugin marketplace remove pandas-studio`,
which does not: remove the plugins first.

These files stay until you delete them. The paths are the defaults:

| What | Where |
| :--- | :--- |
| PM policies | `CLAUDE.md`, `AGENTS.md` or `GEMINI.md` of each project, between the lines `<!-- BEGIN … PM policy -->` and `<!-- END … PM policy -->` |
| Logs, transcripts and state | `.dev-trio/`, `.debate-conductor/`, `.ralph-trio/`, `.spec-trio/` and `.agent-team/` in each project, and the report folders you gave eval-trio. dev-trio's review ledger is in the main worktree |
| Antigravity's logs of dev-trio calls | `~/.gemini/antigravity-cli/log/cli-dev-trio-*.log` |
| Branches and worktrees of ralph-trio and spec-trio runs | Branches named `ralph/…`, also after a merge, and worktrees that a failed run kept (`git worktree list`). Look for unmerged work first |
| Files from a `bootstrap` skill | `PROMPT.md`, `BACKLOG.md`, `fix_plan.md` and `spec.md`, which hold your own text by now |
| Model configuration, shared by all plugins | `~/.config/agent-team-plugins/models.json`, or [where you moved it](./docs/configuration.md#shared-model-configuration) |

The model CLIs may also keep their own logs and history, which these plugins do
not manage.

## Shared model configuration

No configuration is required. To give a role to another model, use the
`agent-team-models` command. dev-trio and debate-conductor both include it, and
it is on PATH inside a Claude Code session, so you can ask Claude to run it. In a
plain terminal, call it by its path in the plugin's `bin/` folder.

```bash
agent-team-models list                                # models and who does what
agent-team-models set-role dev-trio.reviewer claude   # change the reviewer
agent-team-models doctor                              # check the result
```

Built-in models cover Codex, Claude and Antigravity. You can add any CLI that
runs without interaction, takes the prompt as an argument or on stdin, and
prints its answer. The [configuration reference](./docs/configuration.md) has
the full list of roles, defaults and rules.

## Team namespaces

dev-trio, debate-conductor, ralph-trio and spec-trio keep logs and state in a
folder named after the team: the value of `AGENT_TEAM`,
or a name taken from your tmux window, tmux session or herdr tab, or `default`.
Two sessions in one project with the same name share that folder, so give parallel sessions
different `AGENT_TEAM` values. Sessions that edit code at the same time also need
separate worktrees. Details:
[team namespaces](./docs/configuration.md#team-namespaces).

## Pattern

The plugins share one directory layout, described in
[CONTRIBUTING.md](./CONTRIBUTING.md#pattern) with the local development setup.
Ideas for further plugins are in [plugin ideas (한국어)](./ideas/README.md).

The plugins accompany pandas-studio's YouTube series on agent teams: dev-trio is
episode A, debate-conductor B, ralph-trio C, spec-trio D and eval-trio E.

## License

[MIT](./LICENSE)
