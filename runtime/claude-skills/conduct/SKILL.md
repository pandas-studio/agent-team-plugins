---
name: conduct
description: Drive the langgraph-conductor durable runtime — start a bounded planner/researcher/coder/reviewer run against a spec, check its status, and approve or reject the ship interrupt. Use when the user asks to run, resume, inspect, or approve an agent-team graph run.
disable-model-invocation: true
allowed-tools: Bash('${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct':*) Bash('${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct-setup') Read
---

# Drive a langgraph-conductor run

The runtime is this plugin's own `uv` project. Two commands in this plugin's
`bin/` find it from their own location: `langgraph-conduct` runs
`uv run --project <plugin root> agent-team-graph` with your arguments, and
`langgraph-conduct-setup` creates its environment. Call them by this plugin's
absolute path, `${CLAUDE_PLUGIN_ROOT}/bin/…`, exactly as the commands below write
it — inside single quotes, so this plugin's copy runs even when another install
of it is on PATH. Claude Code replaced that token with the install path when it
loaded this skill. If the path shown here contains a `'`, stop and tell the user:
such install paths are not supported. Do not build a `uv` command with the path
yourself. The runtime never calls a
provider API directly — every role goes through the shared `models.json`
registry, same as the bash plugins.

Run every command below **from the user's project directory**, not from the
plugin root: `--workspace .` and the default `--state-dir .agent-team` are
resolved against the current directory, so `status`/`resume`/`approve` must
run from the same directory as `run`. The wrappers keep the current directory.

## One-time setup

Requires `uv`. The environment lives in the plugin install directory, so re-run
this after a plugin update. Finish (approve or reject) any run parked at
approval before updating: a newer version may compute the change digest
differently, and the parked run then stops as `needs-human` — start a new run.

```bash
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct-setup'
```

## Start a run

Required: `--project-id`, `--spec`, `--task`, `--test-command` and at least one
`--allow-path`. `--allow-path` is **repository-root-relative** and repeatable;
anything the coder changes outside it fails the gate.

```bash
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' run \
  --project-id='demo' --workspace='.' --spec='SPEC.md' \
  --task='implement the first vertical slice' \
  --test-command='pytest -q' \
  --allow-path='src' --allow-path='tests' \
  --exclude-path='.reviewer-cache'
```

Start with a clean worktree. Commit SPEC.md first or keep it outside the repository.
Tracked/untracked pre-existing changes are reported before any model call; strict ignored
mode also checks ignored files. Do not automatically exempt existing user files.
Files the test command creates outside `--allow-path`, such as `__pycache__/`, fail the scope
gate unless Git ignores them (with `--strict-ignored`, even then): check that before the run, and ask before you change `.gitignore`.
The default is **2 total attempts (1 retry)**, with at most **5 total attempts**.
Role timeouts, nonzero exits and empty answers consume an attempt. Successful plan/research
outputs are reused. This does not bound retries or billing inside a model CLI.
`--role-timeout` (per role call) and `--gate-timeout` (per test run) take seconds, default
900, range 1–86400. They are stored with the run, so `resume` keeps them.

Each value you substitute (task text, paths, `<id>`, the digest) is one
single-quoted word, and a `'` inside it is written `'\''`; never double quotes.
Join it to its option with `=`, as above: after a space, a value that starts
with `-` can be read as another option, and the command stops.

The command prints a JSON view containing the `thread_id`. Keep it — every
other subcommand takes it. If you pass `--state-dir`, pass the same one to every
later command.

A new state directory gets a `.gitignore` that keeps the whole folder out of Git.
One that was there before, including a `.agent-team` made before 0.1.21, is left
as it is: if `git status` lists it, tell the user before anything runs `git add -A`.

## Inspect, resume, approve

```bash
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' status  --thread-id='<id>'
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' resume  --thread-id='<id>'   # continue after a crash
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' approve --thread-id='<id>' --decision=approve \
  --reviewed-digest='<reviewed_change_sha256 from status>'
'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' approve --thread-id='<id>' --decision=reject
```

**Stop before `approve` and ask the user.** Show them the review, the changed files,
`reviewed_change_sha256` and `excluded_paths_not_attested` from `status`, then run the
one command they choose. A request to start or resume a run is not an approval.

Approving requires the `reviewed_change_sha256` you showed the user. A
missing or different digest returns code 2 and leaves the checkpoint unchanged; re-read
`status` and ask again. The receipt records it as `approved_change_sha256`. Rejecting
needs no digest.

## Exit codes

Branch on these rather than parsing the JSON:

| code | meaning |
| ---- | ------- |
| 0 | approved — the run reached `publish` and wrote an approval receipt |
| 2 | invalid input, invalid transition, or a busy thread |
| 3 | an actual ship-approval interrupt exists, needs `approve` |
| 4 | neither approved nor awaiting approval, including crashed `running` checkpoints |
| 5 | unknown `--thread-id` |

The JSON `awaiting_approval` reflects the saved interrupt, not just `status=running`.
Inspect `next` and `errors` for a stopped execution. SIGINT/SIGTERM/SIGHUP return 130/143/129 after cleanup; a signal
already ignored when the CLI starts (for example SIGHUP under `nohup`) stays ignored.

## Reuse and recovery

Only terminal threads can start another run. A new run resets intermediate fields and
artifact/usage/error lists while retaining old checkpoints and files. Pending approval
requires `approve`; `resume` returns code 3 without discarding that interrupt.
Mutating commands lock one thread at a time; `status` and rejecting an approval work even
with a broken model registry.
Pre-existing workspace changes take precedence over model-configuration errors and return 4.
On a clean workspace, model-configuration errors return 2 before checkpoint updates.

The runtime reserves each attempt before its external calls. Call start/completion records
prevent silent repetition after a crash. Explicit resume grants replay only to the run, attempt
and role pending in its starting checkpoint, with matching output hashes and workspace digest.
Existing receipts for a fresh run or any later call are rejected. An incomplete call or changed workspace stops for human
recovery; inspect the files and any surviving processes, then start a new run. SIGKILL and
processes escaping into a separate session cannot be cleaned up reliably.
On non-strict gate replay, a previously published gate artifact keeps its original informational
ignored-path listing while all attested fields are revalidated. Strict mode rejects ignored-file drift.
Terminal checkpoints from any version remain readable. A run started before filesystem
attestation has no filesystem baseline and cannot be continued: resuming, approving, rejecting,
or publishing one records `needs-human` without calling a role, even if it already recorded a
decision or wrote a receipt before crashing (that receipt is not valid). Start a new run. A
legacy checkpoint interrupted in an external-call node has no receipt: resume returns 4 with
recovery guidance and preserves it. Never infer that adding a new graph node will run it before
an already saved pending node.

## Boundaries to preserve

- The approval receipt is **local only**: it records what was approved and
  never pushes, merges, or force-updates anything. Do not treat exit 0 as
  permission to push.
- The approval payload includes `reviewed_change_sha256`. On resume the runtime
  recomputes the current change identity and blocks approval if any attested
  tracked or untracked content changed while the graph was interrupted.
- `--allow-path` / `--exclude-path` spellings are canonicalized (`./src`,
  `src//x` → `src`, `src/x`). Absolute paths, `..`, and anything that resolves to
  the repository root are refused, and so is a `--state-dir` at the repository
  root. A changed file whose name is not valid UTF-8 fails the gate (it cannot
  be attested).
- A git clean/process filter (for example git-lfs) on any tracked path fails
  every gate and blocks approval: filters run before git compares files, so an
  edit could be invisible to the scope check and the digest. Use a workspace
  without such filters.
- **What `.git` can and cannot change.** The scope gate and the approval digest
  are computed from the filesystem against a base manifest recorded when the run
  starts (every tracked file's mode and content digest, plus the ignore rules
  that live outside the tree: `core.excludesFile` and `.git/info/exclude`,
  frozen). Editing the index, config, refs or those two rules mid-run cannot change
  what is attested. A `.gitignore` inside the tree is not frozen: an edit to a tracked
  one is attested, but new files it hides, which can include a new `.gitignore`, are
  only listed in `ignored_paths`, unless `--strict-ignored` is on. Git is still asked which paths changed and must agree with
  the filesystem; any disagreement fails closed. That covers a file hidden by
  `info/exclude`, index surgery and a `core.fileMode=false` chmod, and it
  surfaces a CRLF rewrite or a case-only rename, so treat those as unsupported
  during a run.
- **Remaining `.git` trust:**
  - The base manifest trusts the repository as it stands at run start, so start
    each run from a `.git` you vouch for.
  - The reviewer reads git's rendered diff, which `.git` can still distort. The
    runtime refuses the known ways (clean/process filters,
    assume-unchanged/skip-worktree entries, replacement refs, a moved
    `core.worktree`), but a role with write access to `.git` can make the
    reviewer see something other than the attested bytes. Keep the coder
    sandboxed without write access to `.git`.
- Submodule and nested-repository content is never attested. Their set is frozen
  at run start, and a new nested repository (including a `git init` by a tool; one
  inside ignored content counts only with `--strict-ignored`),
  a moved submodule or a removed gitlink fails closed. Files named `.git` are
  never listed and never attested.
- **Trust boundary: the coder must not be able to write the state-dir either.** Checkpoints
  and call receipts control recovery and approval and are excluded from scope checks/digests.
  Put state outside the coder's writable workspace and deny sandbox write access to it.
  Moving the path alone does not restrict an unsandboxed CLI running as the same user.
  The default `.agent-team` also requires protection; the runtime does not create a sandbox.
- `--exclude-path` is a trusted, repeatable repository-root-relative exemption
  for tool scratch. Excluded content (tracked or untracked) is neither
  scope-checked nor attested; use
  the narrowest path and verify `excluded_paths_not_attested` before approval.
- `--strict-ignored` reads ignored files during preflight, call completion and gate/review/approval
  snapshots, including recovery validation. Exclude only trusted scratch paths; do not exempt coder output.
- `--test-command` is split as argv. Shell operators (`&&`, `|`, `>`) are not
  interpreted — wrap them in a script if you need them.
- Artifacts under `.agent-team/artifacts/<run_id>/` are immutable. If a write
  conflicts, start a new run instead of deleting them.
