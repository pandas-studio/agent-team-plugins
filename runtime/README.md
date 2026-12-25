# langgraph-conductor

[한국어](./README.ko.md)

**Runs one task from plan to review, and stops for your approval.**

You give it a task, a spec and a test command. Coding CLIs then take turns: one
plans, one researches, one writes the code, and a different one reviews it. Your
tests run before the review. Every step is saved, so a run that stops can be
resumed, and nothing counts as approved until you approve that exact change. The
plugin itself never commits, pushes or merges.

This plugin is a preview: commands and saved formats can still change.

## What a run looks like

A repository holds this function, one test and a `SPEC.md` which says that a
partly filled last page counts and that a size below 1 is an error:

```python
def page_count(items, size):
    """Number of pages needed to show every item."""
    return len(items) // size
```

The task was "Make page_count follow SPEC.md and add the tests". The run stopped
here, with nothing committed (output shortened):

```json
{
  "thread_id": "demo-be81ec5be503",
  "verdict": "SHIP",
  "attempt": 1,
  "awaiting_approval": true,
  "reviewed_change_sha256": "31e936bdf7a8…"
}
```

`git status` listed `pager.py` and `test_pager.py`, and the review said that all
5 tests passed. Approving that digest ended the run with exit code 0. This was a
real run with the default models. It took 3 minutes 42 seconds, the largest
part of it planning. A larger task takes longer.

## Requirements

- macOS or Linux (on Windows, WSL), Git, and [uv](https://docs.astral.sh/uv/),
  which installs Python 3.12 for the plugin if you do not have it.
- The CLIs that fill the four roles, installed and logged in. By default these
  are Claude Code (`claude`) for planning and coding, Antigravity (`agy`) for
  research and Codex (`codex`) for review. To use other models, see
  [Choose the models](#choose-the-models).

A run that succeeds at the first attempt starts four CLIs, one per role. They
use your own quota or API credit, and the code they read goes to those providers.

## Install

Claude Code 2.1.275 or later:

```text
/plugin install langgraph-conductor --marketplace pandas-studio/agent-team-plugins
/reload-plugins
```

Antigravity:

```bash
git clone https://github.com/pandas-studio/agent-team-plugins.git
agy plugin install "$PWD/agent-team-plugins/runtime" --scope user
```

There is no Codex version of this plugin. Codex can still fill any of the roles.

## First run

1. Start in a Git repository with at least one commit and **no uncommitted
   changes**. Use a branch or a worktree: the coder edits your files.
2. Make sure `.gitignore` covers what your tests create, such as `__pycache__/`.
   Any other new file outside the paths you allow fails the scope check.
3. Write the spec, for example `SPEC.md`, and commit it.
4. Start your host there and describe the run:

   ```text
   /langgraph-conductor:conduct Follow SPEC.md. Only change src and tests. Test with pytest -q.
   ```

   In Antigravity the skill is `/conduct`. The first time, it also sets up the
   plugin's Python environment.
5. When the run waits for approval, read the review and the diff, then tell your
   host to approve or reject it.

The test command must work in your repository without the plugin, so install
`pytest`, or whatever it needs, yourself.

### From a terminal

`RUNTIME` is the plugin's folder: `runtime/` in a clone of this repository.

```bash
RUNTIME=/path/to/agent-team-plugins/runtime
"$RUNTIME/bin/langgraph-conduct-setup"      # once, and again after each update
"$RUNTIME/bin/langgraph-conduct" run \
  --project-id='demo' --workspace='.' --spec='SPEC.md' \
  --task='implement the first vertical slice' \
  --test-command='pytest -q' \
  --allow-path='src' --allow-path='tests' \
  --thread-id='demo-1'
```

The output is JSON, printed when the run stops. The other commands need the
thread id. Choose your own, as here, because a run that is killed cannot print
the one it made up:

```bash
"$RUNTIME/bin/langgraph-conduct" status  --thread-id='<id>'
"$RUNTIME/bin/langgraph-conduct" resume  --thread-id='<id>'   # after a crash
"$RUNTIME/bin/langgraph-conduct" approve --thread-id='<id>' --decision=approve \
  --reviewed-digest='<reviewed_change_sha256 from status>'
"$RUNTIME/bin/langgraph-conduct" approve --thread-id='<id>' --decision=reject
```

Run them all from the same directory. Join each value to its option with `=`:
after a space, a value that starts with `-` can be read as another option.

## Options for `run`

| Option | Meaning |
| --- | --- |
| `--project-id` | Required. 1 to 48 ASCII letters, digits, `.`, `_` or `-`, starting with a letter or digit |
| `--spec` | Required. Committed, or outside the repository. Relative to the current directory |
| `--task` | Required. What to do |
| `--test-command` | Required. One command, without shell operators such as `&&`; put those in a script |
| `--allow-path` | Required, repeatable. A file or folder the coder may change, from the repository root |
| `--exclude-path` | Repeatable. A path left out of the scope check **and** of what you approve. Only for scratch files of tools you trust |
| `--workspace` | Default: the current directory |
| `--max-attempts` | Default 2, at most 5. A failed role call or gate uses one |
| `--role-timeout`, `--gate-timeout` | Seconds per role call and per test run. Default 900, at most 86400 |
| `--strict-ignored` | Also check files that Git ignores. Slow with a large `.venv` or `node_modules` |
| `--thread-id` | Use a finished thread again. By default each run gets a new one |
| `--state-dir` | Default `.agent-team`. Use a folder for nothing else: all of it is left out of the scope check and of what you approve. Pass the same one to every later command |

## Choose the models

Roles use the model registry shared by all plugins here. To change one, set its
variable before you start:

| Role | Default | Variable |
| --- | --- | --- |
| Planner | `claude` | `LANGGRAPH_CONDUCTOR_PLANNER_MODEL` |
| Researcher | `agy` | `LANGGRAPH_CONDUCTOR_RESEARCHER_MODEL` |
| Coder | `claude-write` | `LANGGRAPH_CONDUCTOR_CODER_MODEL` |
| Reviewer | `codex` | `LANGGRAPH_CONDUCTOR_REVIEWER_MODEL` |

The coder needs a model that may edit files. Plain `claude` cannot when it runs
without a terminal, which is why the default is `claude-write`. The
[configuration reference](../README.md#shared-model-configuration) explains how
to add models and save your choices.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Approved, and the approval receipt is written |
| 2 | Wrong input or model configuration, a command that does not fit the thread's state, or a busy thread. No model was called |
| 3 | Waiting for your approval |
| 4 | Stopped: rejected, `needs-human`, or interrupted. `errors` and `next` say where |
| 5 | Unknown `--thread-id` |

Ctrl-C, TERM and HUP stop the child processes and return 130, 143 and 129. A
signal that was already ignored at the start, as HUP is under `nohup`, stays
ignored.

## When a run stops

- **`needs-human` right away, "pre-existing changes":** commit or remove the
  files it names. No model was called.
- **`OUT-OF-SCOPE`:** usually something changed outside `--allow-path`. The
  review says why, and `40-gate-attempt-<n>.json` in the run's folder,
  `.agent-team/artifacts/<run_id>/`, lists the paths. Often it is a file your
  tests created.
- **It crashed or was killed:** `resume` continues it and reuses finished calls.
  If a call may have run without its result being saved, it stops instead of
  calling the model twice. Check your files, then start a new run.
- **Files changed while it waited for approval:** approval of the changed
  content is refused. Start a new run.
- **You want to update the plugin:** approve or reject waiting runs first. A run
  started with 0.1.6 or earlier can no longer be continued or approved.

`status` and rejecting work even when the model configuration is broken.

## What the run saves

`.agent-team/` in your project holds the checkpoints and, for each run, the
plan, the answers of every role, the test output, the review and the approval
receipt. A state folder created by 0.1.21 or later contains a `.gitignore` that
keeps all of it out of Git. A folder that was already there is left as it is,
because the rule would hide your own files in it. To exclude one made by an
older version:

```bash
printf '\n%s\n' '.agent-team/' >> "$(git rev-parse --git-path info/exclude)"
```

This only prevents accidental commits. It does not undo files Git already
tracks, and `git clean -fdx` deletes the records.

## What approval covers

You approve one digest: the mode and content of every file that changed since
the run started, new files included. The runtime computes it from the files
themselves, and again just before it writes the receipt. The receipt is a local
file. It is not permission to push.

Not covered:

- files Git ignores, unless you use `--strict-ignored`. The gate lists them as
  `ignored_paths`. This includes new files that a `.gitignore` hides since the run
  started, and that can be a new `.gitignore` itself. Files Git already tracked
  stay covered
- the state folder and paths given with `--exclude-path`. `status` lists them as
  `excluded_paths_not_attested`; check that list before you approve
- the contents of submodules and nested repositories
- which commit is checked out: committing the same content keeps the digest

A run stops rather than approve what it cannot check: a changed file whose name
is not UTF-8, a Git filter such as git-lfs on a tracked file, a new nested
repository outside ignored folders, or Git and the files disagreeing about what changed. Line-ending
rewrites and case-only renames can cause the last one.

## Security

**The plugin does not sandbox the models or your tests.** They run as you, with
your permissions. Two places need protection that only you can give:

- **The state folder.** Whoever can write there can forge a run's records. If
  you do not trust the coder, keep `--state-dir` outside its workspace and deny
  it write access with a sandbox. Moving the folder is not enough.
- **`.git`.** The approved digest does not depend on Git's index or settings,
  but the reviewer reads the diff that Git prints. The known ways to distort it
  are refused, such as hidden index entries and replacement refs. A coder that
  can write to `.git` might find another.

The reviewer is told not to edit. If a completed review changed the content you would
approve, the run stops.

## Use it from Python

`from agent_team_graph.graph import build_graph, resume_graph` gives you the
graph itself. Then these are yours to do:

- pass a `checkpointer`, and an `artifact_root` without links (on macOS `/tmp` is
  one)
- make sure only one process works on a thread. The CLI's lock is not in the graph
- do not ignore `SIGCHLD` in the process, and do not change it during a run. A failed
  command could then look as if it had passed. The graph checks this when a step starts
  and raises an error. Set the default again and continue with `resume_graph`; an
  approval you already gave still counts
- continue a stopped thread with `resume_graph(graph, config)`. A plain
  `graph.invoke` does not reuse finished calls
- compare the digest before you approve. The graph does not ask for it
