# ralph-trio

Iterative LLM-driven coder loops, in four variants. The "Ralph Wiggum" pattern: re-feed the same prompt every iteration, let the agent re-read `PROMPT.md` + `fix_plan.md` + the repo, do one coherent unit of work, and stop only when the agent itself writes `<promise>COMPLETE</promise>` into `fix_plan.md` (or when `--max-iter` / `--max-runtime` is hit).

| Variant | Driver | When to use | Plugin deps |
| :--- | :--- | :--- | :--- |
| **solo** | `ralph-solo.sh` (bash) **or** in-session Stop hook | Single-agent loop. Smallest moving parts. | none |
| **trio** | `ralph-trio.sh` (bash) | 3-stage planner→coder→reviewer per backlog task, with optional NEED RESEARCH branch. | [`dev-trio`](../dev-trio) |
| **debate** | `ralph-debate.sh` (bash) | Outer loop wrapping the debate-conductor over per-topic backlog. Produces text artifacts, not code diffs. | [`debate-conductor`](../debate-conductor) |
| **meta** | `ralph-meta.sh` (bash) | One-shot post-run audit; categorises ralph commits into shipped / revert / retry-with-context. | [`dev-trio`](../dev-trio) |

## Prerequisites

- `bash` (≥ 4 recommended; the scripts work with bash 3.2 on macOS too)
- `git`
- `jq` 1.6+ — required for RFC 0004 run manifests
- `python3` — used by the Stop-hook JSON emitter
- `claude` or `codex` for the selected planner and coder models; other CLIs require a registry adapter
- `dev-trio` plugin for `ralph-trio.sh` / `ralph-meta.sh`, `debate-conductor` plugin for `ralph-debate.sh` (see [Sibling plugins outside a Claude Code session](#sibling-plugins-outside-a-claude-code-session))
- Optional: `tmux` (only for `dashboard.sh`)

Override the model CLI per stage:

```bash
CLAUDE_CLI=/path/to/claude      # used by every stage by default
PLANNER_CLI=...                 # overrides CLAUDE_CLI for the planner stage
CODER_CLI=...                   # overrides for the coder stage
WORKER_CLI=...                  # overrides for solo's single stage
```

When `PLANNER_CLI`, `CODER_CLI` or `WORKER_CLI` is set (non-empty), bash resolves its value when the stage starts: a builtin of that name (`true`, `:`) runs as the builtin, a shell function of that name is skipped (#396), and otherwise the executable it names runs (a path as given, a bare name from `PATH`). Nothing checks the value before then; a command that cannot be found fails its stage with rc 127.

The trio reviewer and re-reviewer require dev-trio 0.4.3 or newer. Each dispatch returns a fresh receipt identifying its exact `.review.json` and `.final.md`. The parent manifest links the JSON and uses its verdict; `latest` artifacts and legacy `Verdict:` prose are not parsed. Malformed reviews (including blank lines before the token, bold tokens, or hyphen separators) deliberately become UNKNOWN. A colon separator (`TOKEN: reason`) parses with dev-trio 0.8.31 or newer and is UNKNOWN before that. Update both plugins together.

### Sibling plugins outside a Claude Code session

A plugin's `bin/` is on PATH only inside a Claude Code session with that plugin enabled. Started from a plain terminal, launchd or cron, the drivers find `ask-reviewer.sh` / `ask-researcher.sh` (dev-trio) and `debate.sh` (debate-conductor) in this order:

1. `DEV_TRIO_BIN` / `DEBATE_CONDUCTOR_BIN` — the plugin's `bin/` directory. When it is set (non-empty) but lacks the script, the driver stops; it never falls back to another copy.
2. `PATH`, as inside a session.
3. The active host's plugin list: `claude plugin list --json` or `codex plugin list --json`. Claude project or local installs count only in the matching project; Codex uses the enabled installed cache version.

Under cron or launchd, either set `DEV_TRIO_BIN` / `DEBATE_CONDUCTOR_BIN` to the installed plugin's real `bin/` (not a directory of symlinks; the scripts find their `lib/` next to it), or put the directory holding `claude` on PATH (e.g. `PATH=/Users/you/.local/bin:/usr/bin:/bin`). Step 3 always runs the `claude` it finds on PATH, never `CLAUDE_CLI`: that is the planner/coder model override, and a wrapper there could take `plugin list --json` as a prompt. Write absolute paths: launchd plist values and crontab environment assignments do not expand `~` or `$HOME`. The model CLIs those scripts start (`codex`, `agy`, `claude`) still come from PATH or their own `*_CLI` variables. The doctor shows which step found each script.

### Scheduled solo runs with launchd or cron

The bundled macOS LaunchAgent template uses separate `ProgramArguments` entries;
it never sends repository or executable paths through `bash -c`. Generate a
plist with the bundled renderer so XML characters and shell metacharacters in
those paths remain literal:

```bash
REPO="$(pwd -P)"
RALPH_SOLO_BIN="$(command -v ralph-solo.sh)"
RENDERER="$(command -v render-launchd-plist.py)"
PLIST="$HOME/Library/LaunchAgents/com.user.ralph.plist"
TEST_CMD='false # replace-with-your-fast-unit-test-command'

LOGS="$REPO/.ralph-trio/log/overnight"

mkdir -p "$HOME/Library/LaunchAgents"
[ -d "$LOGS" ] || (umask 077; mkdir -p "${LOGS%/*}" && mkdir "$LOGS" && echo '*' > "$LOGS/.gitignore")
python3 -I "$RENDERER" \
  --repo "$REPO" \
  --ralph-solo-bin "$RALPH_SOLO_BIN" \
  --test-cmd "$TEST_CMD" \
  --output "$PLIST"
plutil -lint "$PLIST"
```

launchd needs the log folder before the first run, so the block makes it, with a
`.gitignore` that keeps it out of Git.

The renderer requires absolute paths and replaces an existing output file
atomically while preserving its file mode. It rejects an output path that is a
directory or symbolic link, and it does not expand `~` or `$HOME`. Replace the
deliberately failing `TEST_CMD` before loading the job; worktree mode discards
an iteration whenever that command fails. Regenerate the plist to change the
test command instead of hand-editing XML. Adjust the generated plist's calendar
and iteration/runtime budgets as needed, then lint it again. Regeneration
replaces the whole plist, so reapply any manual schedule or budget changes.
Make sure `PROMPT.md` exists first; `/ralph-trio:bootstrap` creates a starter.
Load, trigger, and inspect the job with:

```bash
plutil -lint "$PLIST"
launchctl load -w "$PLIST"
launchctl start com.user.ralph
tail -F "$REPO/.ralph-trio/log/overnight/launchd.stdout.log"
tail -F "$REPO/.ralph-trio/log/overnight/launchd.stderr.log"
# Later: launchctl unload -w "$PLIST"
```

Plugin install paths change when a marketplace install is refreshed. To keep
the plist stable, point it at a wrapper and regenerate only that wrapper after
an update. Do not symlink `ralph-solo.sh`: the driver loads `lib/` relative to
its real script location.

```bash
mkdir -p "$HOME/bin"
printf '#!/bin/bash\nexec %q "$@"\n' "$RALPH_SOLO_BIN" > "$HOME/bin/ralph-solo"
chmod +x "$HOME/bin/ralph-solo"
RALPH_SOLO_BIN="$HOME/bin/ralph-solo"
```

Then re-run the renderer block above so the plist points at the wrapper.

For cron, generate a wrapper rather than interpolating paths into the crontab
command. Bash `%q` makes each captured value a single literal shell word. The
wrapper also captures the current `PATH` so cron can find the same model CLIs:

```bash
CRON_WRAPPER="$HOME/bin/ralph-overnight"
CRON_PATH="$PATH"
printf '#!/bin/bash\ncd %q || exit 1\nexec env PATH=%q AGENT_TEAM=overnight %q --max-iter 50 --max-runtime 6h --worktree --prompt %q --test-cmd %q >> %q 2>&1\n' \
  "$REPO" "$CRON_PATH" "$RALPH_SOLO_BIN" "$REPO/PROMPT.md" \
  "$TEST_CMD" \
  "$REPO/.ralph-trio/log/overnight/cron.log" > "$CRON_WRAPPER"
chmod +x "$CRON_WRAPPER"
```

Then add `0 23 * * * "$HOME/bin/ralph-overnight"` with `crontab -e`.
Keep `--worktree`, both iteration/runtime bounds, and a fast trustworthy
`--test-cmd` for unattended runs.

### Planner and coder success

The selected registry model receives the prompt on stdin or as one argument,
according to its adapter. Built-in Codex models use `codex exec -` and capture
`--output-last-message` as the stage answer. A `PLANNER_CLI` /
`CODER_CLI` wrapper must pass stdin through (`exec claude "$@"` does); see
[dev-trio's model configuration](../dev-trio/README.md#model-configuration). Each
stage retains its diagnostic `.log` and adds a `.stdout.log` containing only
stdout. Plans, allowed paths, and planner research requests are read only from
stdout; stderr guidance is never a plan.

A planner must exit 0 and produce non-whitespace stdout. A coder must exit 0
and either produce non-whitespace stdout or change repository file content
during that invocation. Only ASCII whitespace counts as whitespace here. Silent
edits are valid; an already-satisfied task must print a summary. Existing dirty files, empty commits, and harness bookkeeping
(the configured workspace’s `log/` and `state/` subdirectories, `.claude/`,
other trio state, backlog, and fix-plan files) are not new work. Setting the
workspace root to the repository itself does not exclude implementation files.
New files ignored by repository or global Git ignore rules are also excluded;
tracked files remain eligible. Outside Git, a
coder must print a summary. This checks presence of evidence, not the truth of
a summary; normal tests and review still apply.

Both the initial coder and research retry must pass this gate before review
or SHIP, including `--autoship`. Failed calls retain the existing retry/backlog
and worktree handling. A CLI failure keeps its original status; an otherwise
successful call without evidence has stage rc 5, and capture/inspection failure
has stage rc 6. Manifests separately record `cli-rc`, `stage-rc`,
`stage-evidence`, and `stdout-log`. Success snapshots are per invocation;
cumulative review and scope baselines are unchanged.

## Install

Codex PM installation (solo, trio, debate, and meta use the same drivers):

```bash
codex plugin marketplace add pandas-studio/agent-team-plugins
codex plugin add ralph-trio@pandas-studio
codex plugin add dev-trio@pandas-studio          # trio and meta
codex plugin add debate-conductor@pandas-studio # debate
```

In Codex, use `$ralph-trio:bootstrap`, `$ralph-trio:run`, or the opt-in
`$ralph-trio:install-pm`. Codex uses Bash for solo loops; the Claude Stop hook
remains Claude-only. Set `RALPH_TRIO_PM_HOST=codex` when running scripts directly.
Codex defaults are `codex-plan` for the planner, `codex-write` for coder/solo,
Claude for dev-trio review, and Antigravity for research. Select other models
with `--worker-model` (solo), `--planner-model` / `--coder-model` (trio), and
`--reviewer-model` / `--researcher-model` (trio/meta). Debate accepts
`--generator-model` / `--critic-model`. The shared registry also
accepts `agent-team-models set-role ralph-trio.planner <model>` and its worker
or coder equivalents. Run `agent-team-models preset add kimi-code` before
choosing `kimi-code`; CLI authentication and edit permissions remain required.

```
/plugin marketplace add pandas-studio/agent-team-plugins
/plugin install ralph-trio@pandas-studio

# For trio + meta (Codex reviewer + Antigravity researcher):
/plugin install dev-trio@pandas-studio

# For debate (Generator vs Critic debate runner):
/plugin install debate-conductor@pandas-studio
```

Local development:

```
git clone git@github.com:pandas-studio/agent-team-plugins.git
claude --plugin-dir ./agent-team-plugins/ralph-trio
```

## Use

### Solo (single-agent loop)

```bash
/ralph-trio:bootstrap                  # seed PROMPT.md, BACKLOG.md, fix_plan.md from templates
# edit PROMPT.md — fill in mission + completion criteria
ralph-solo.sh --max-iter 50 --max-runtime 6h
```

Each iteration runs `claude -p "$(cat PROMPT.md)"` in your cwd. The loop exits when `fix_plan.md` contains `<promise>COMPLETE</promise>`, or `--max-iter` / `--max-runtime` is reached, or you Ctrl-C.

`--max-runtime` accepts `N` (seconds), `Ns`, `Nm` or `Nh` — e.g. `6h`, `90m`. Anything else (`1d`, `1h30m`, `90min`) is refused with exit 2 rather than silently running with no deadline.

**In-session driver** (Stop-hook, solo only):

```
/ralph-trio:install-stop-hook
```

Then, in a fresh shell:

```bash
export RALPH_PROMPT=$PWD/PROMPT.md
export RALPH_FIX_PLAN=$PWD/fix_plan.md
export RALPH_MAX_ITER=50
export RALPH_VARIANT=solo
claude
```

Give Claude any opening message. The hook re-injects `PROMPT.md` every Stop event until the completion marker appears or `RALPH_MAX_ITER` is hit. Claude Code itself ends the turn after 8 consecutive Stop-hook blocks, so one message runs at most 8 iterations. The hook stops at that cap itself so no iteration is spent on a block Claude never sees; if a later Claude Code changes the cap, set `RALPH_HOST_BLOCK_CAP` (0 turns the check off). The counter is kept, and your next message resumes the loop where it stopped. Each iteration shows as a Stop hook error in the transcript; that is how Claude Code labels a blocking hook, not a failure.

### Trio (3-stage with Codex review)

Needs `dev-trio` plugin installed.

```bash
# Add tasks to BACKLOG.md (one per line, GitHub task-list syntax: "- [ ] task description")
ralph-trio.sh --max-iter 20 --backlog BACKLOG.md
```

Per backlog task:

1. **Stage 1 — Planner** (`claude -p` with `lib/roles/planner.md`)
2. **Stage 2 — Coder** (`claude -p` with `lib/roles/worker.md` + plan)
3. **Stage 3 — Reviewer** (`ask-reviewer.sh` against HEAD diff) → verdict: SHIP / NEEDS-FIX / DISCUSS
4. If a SHIP or NEEDS-FIX review emits a `## NEED RESEARCH` block: invoke `ask-researcher.sh` (Antigravity), re-run Stage 2 with research context, re-review. A DISCUSS or UNKNOWN review stops first (below), so a retry cannot replace it.

Verdict dispatch:

| Verdict | Action |
| :--- | :--- |
| `SHIP` | Log to fix_plan.md, continue. |
| `NEEDS-FIX` | Re-queue the task to BACKLOG.md with the review log path. |
| `DISCUSS` | Put the task back on BACKLOG.md, log it to fix_plan.md, and **stop with exit 4** (human attention). |
| `UNKNOWN` | Same as `DISCUSS`: no usable review (unparseable, failed or permission-denied), so nothing approved the work. |

A `DISCUSS` or `UNKNOWN` stop does not count the iteration as completed. Its fix_plan.md entry (`… · DISCUSS (human attention; task restored)`, or `task NOT restored` when BACKLOG.md could not be written) names the review log and where the unapproved work is: with `--worktree`, the worktree is kept, neither merged nor discarded (`Preserved worktree: <path>`); without it, the coder's commits are already on the working branch (`Unapproved changes: <base>..HEAD plus the working tree`). Later tasks are not started on top of work nobody approved, and a review that could not get the facts it needed (a `## NEED CONTEXT` request, which the loop cannot answer) is handed to a human instead of being skipped. Before ralph-trio 0.5.16 both verdicts were logged and the loop continued; unattended jobs that run `ralph-trio.sh` should now treat exit 4 as "needs a human", not as a crash.

Useful flags: `--worktree` (run each iter in a throwaway git worktree at `/tmp/ralph-<team>-iter-<N>.<random>` on branch `ralph/<team>-iter-<N>-<random>`, fast-forward merge on SHIP; an existing worktree or branch is never reused or removed, a worktree that can't be created stops the run with exit 1 and re-queues the task, and a worktree the coder switched to another branch is left for inspection), `--autoship` (skip review — useful for trivial mechanical refactors), `--dry-run` (no model calls; manifest emission only), `--no-research` (skip the NEED RESEARCH branch).

### Debate (per-topic debate outer loop)

Needs `debate-conductor` plugin installed.

```bash
# BACKLOG.md lines = debate topics
ralph-debate.sh --max-iter 5 --backlog BACKLOG.md --rounds 3
```

Per topic: runs `debate.sh -n $ROUNDS -- "$topic"`, parses the verdict of the last completed critic round (`STRENGTHEN` / `RECONSIDER` / `OVERTURN`), logs it to `fix_plan.md`, and (on `RECONSIDER`) re-queues the topic to BACKLOG. The verdict is the critic's canonical last line, `Verdict: TOKEN`, read by the same function `debate.sh --until-converged` uses (`debate_critic_verdict` in debate-conductor's `lib/debate-result.sh`). This needs debate-conductor 0.5.101 or newer; an older one is refused with exit 2 before any topic is popped. Text in the `## Verdict` section is not read as the verdict, nor is a fenced, indented, quoted or bold `Verdict:` line. A debate that finished but whose verdict cannot be parsed is logged as `UNKNOWN` and not re-queued.

**Upgrading to 0.5.54.** Update debate-conductor to 0.5.101 or newer together with ralph-trio. A topic that starts with a dash (`--`, `-x`, `--help`) is now debated as written. With only ralph-trio updated, `ralph-debate.sh` stops with exit 2 and the backlog is not touched. With only debate-conductor updated (0.5.99 or newer), ralph-trio 0.5.53 or older still runs, but a topic that is exactly `--` in a run with `--prompt` is lost: the prompt file's path is debated instead and the topic is marked complete.

A dispatch that fails — `debate.sh` exits non-zero, or exits 0 without a usable receipt — has no verdict. The topic goes back on BACKLOG, `fix_plan.md` gets a `DISPATCH-FAILED` entry, and the run stops with exit 1 without counting the iteration as completed: an outage (auth, quota, a missing model) would fail every later topic the same way.

If worktree creation or receipt reservation fails before dispatch, the run also stops with exit 1 and records `WORKTREE-FAILED` or `RECEIPT-FAILED` in `fix_plan.md`, including whether the popped topic was restored to BACKLOG.

The verdict is found through the receipt `debate.sh` publishes for that dispatch (never the team-wide `latest-debate` symlink, which another debate can retarget). Receipts are retained beside the logs as per-dispatch audit artifacts, as dev-trio's review receipts are; the summary log records each one's path and the dispatch's exit code, so which transcript a verdict came from — and whether the iteration accepted it — can be reconstructed afterwards. An untouched reservation left by a dispatch that published nothing is cleaned up; one with contents is kept, because when a receipt is rejected its contents are the evidence.

Produces *text artifacts*, not code diffs. The debate transcripts live under `$PWD/.debate-conductor/log/<team>/debate-<TS>/`.

### Meta (post-run audit)

Needs `dev-trio` plugin installed.

```bash
# After an overnight ralph-solo run:
ralph-meta.sh --since-latest-run

# Or with explicit cutoff:
ralph-meta.sh --since "2026-05-10 22:00" --variant solo

# To auto-append "retry-with-context" tasks back into BACKLOG.md:
ralph-meta.sh --since "2 hours ago" --rewrite-backlog BACKLOG.md
```

Inspects ralph commits + log manifests since the cutoff, calls `ask-reviewer.sh` once with the audit role in `lib/roles/auditor.md`, and writes a categorised audit Markdown to `$PWD/.ralph-trio/log/<team>/ralph-meta-<TS>-<PID>.md`. The audit is written only when the reviewer's answer is whole: every ralph commit in the window is in exactly one of shipped, revert and retry-with-context, no list is cut short, and the verdict agrees with the lists. This checks the form of the answer, not whether its judgement is right.

| Exit | Meaning |
| :--- | :--- |
| `0` | The audit was written, and a requested backlog update succeeded. |
| `2` | Usage or setup error, including an option without its value, a missing `jq` or a dev-trio without `lib/review-result.sh`, a directory where `git log` fails, and a brief that could not be written. The reviewer was not called. |
| `3` | The audit was written, but `--rewrite-backlog` failed: the target is not an existing regular file, or a write to it failed. |
| `4` | No usable audit: the reviewer failed, its answer is incomplete or contradicts itself, it could not judge every commit (`DISCUSS`), or the audit file could not be written. The backlog was not touched. |

On exit 4 no `audit:` path is printed. The message gives the reason and names the reviewer's output and, when the review result has it, the path of the final answer. If the reviewer wrote one, you can still read it there. A sound audit in the wrong format also ends here; running the command again makes a new one.

On exit 3 the audit path is printed, and some items may already be in the backlog. Copy the missing ones from the audit's `## Retry-with-context` section, without the leading commit hash: running the command again makes a new audit and appends a new section, which can repeat items. `--help` also returns 0, and a run whose last line cannot be printed, for example with stderr closed, returns 1 unless the status is 3 or 4.

**Upgrading to 0.5.50.** A job that reads the exit status needs to know 4. Before, a failed or cut-short audit returned 0, and `--rewrite-backlog` could append items from it; with that option, a missing or unreadable review returned 3. A failing `git log`, a brief that cannot be written and a missing `jq` now return 2 before the reviewer is called. File names carry the PID. `ralph-meta.sh` always uses its own role, so an exported `REVIEWER_ROLE_FILE` no longer applies to it, and the reviewer's logs are under `log/<team>/meta/<team>/` in ralph-trio's folder instead of `.dev-trio/`; dev-trio refuses to log below a folder that others can write to ([the exact rules](../dev-trio/README.md#logs)), which then ends in exit 4.

## Workspace artifacts

Logs and state both land in `$PWD/.ralph-trio/` (override with `RALPH_TRIO_WORKSPACE=/path/elsewhere`).

A run that **creates** `log/<team>/` or `state/<team>/` puts a one-line `.gitignore` (`*`) in it, so `git add -A` does not take the transcripts. A folder that was there before, such as one made before 0.5.49, is left alone, because it could hold files of yours. Files that Git already tracks stay tracked. If the file cannot be written, that run prints a warning and goes on, and later runs do not try again. To cover all of these, add `.ralph-trio/` to your ignore rules. `ralph-debate.sh` also writes to debate-conductor's [log folder](../debate-conductor/README.md#logs).

Structure (per team):

```
$PWD/.ralph-trio/
├── log/<team>/
│   ├── .gitignore                                 one line: *
│   ├── ralph-solo-<TS>.log                        per-run summary
│   ├── ralph-solo-<TS>-iter-N.log                 per-iter claude output
│   ├── ralph-solo-<TS>-iter-N.manifest.json       RFC 0004 typed manifest
│   ├── ralph-trio-<TS>{,-iter-N-{plan,code,review,research}.log}
│   ├── ralph-trio-<TS>-iter-N-{plan,code,review,research}.manifest.json
│   ├── ralph-debate-<TS>.log
│   ├── ralph-meta-<TS>-<PID>{.log,.md,-codex.log}  audit brief, audit, reviewer output
│   ├── meta/<team>/                               the reviewer's own logs for those audits
│   ├── latest-ralph-{solo,trio,debate}.log        symlinks to most-recent
│   └── latest-ralph.log                           symlink to most-recent any-variant
└── state/<team>/
    ├── .gitignore                                 one line: *
    ├── iter                                       Stop-hook iteration counter
    ├── consecutive-blocks                         Stop-hook blocks since your last message
    └── prompt.sha256                              Stop-hook tamper detection
```

Team namespace priority: `$AGENT_TEAM` env var → tmux `@team-name` window option → tmux session name → herdr tab (`herdr-<tab id>`, outside tmux) → `default`.

A loop started in herdr before the herdr name existed kept its `iter` and `prompt.sha256` under `state/default/`. To continue it, export `AGENT_TEAM=default` in a shell and start (or resume) Claude from that shell: the Stop hook inherits Claude's environment, so an export made after Claude is running does not reach it, and the hook reads an empty directory and starts from zero. `ralph-meta.sh --since-latest-run` takes the same pin directly. See [Team namespaces](../README.md#team-namespaces).

## Variant-internal helpers

`dashboard.sh [solo|trio|debate|any]` — coloured `tail -F` against the latest-* symlink. Run from any pane while a ralph run is going.

`ralph-trio-doctor.sh` — env probe + cross-plugin dependency check + stub-CLI smoke. Exits 0 on healthy install; FAILED with detail on broken layout or missing required tools; WARN (still exits 0) on missing optional cross-plugin deps. Run any time:

```bash
ralph-trio-doctor.sh
```

## Architecture

```
ralph-trio/
├── bin/                          # on PATH while the plugin is active
│   ├── ralph-solo.sh             # single-agent loop
│   ├── ralph-trio.sh             # 3-stage planner+coder+reviewer
│   ├── ralph-debate.sh           # outer loop over debate-conductor
│   ├── ralph-meta.sh             # one-shot post-run audit
│   ├── dashboard.sh              # tail-F wrapper with coloured header
│   ├── stop-hook.sh              # Claude Code Stop hook (in-session solo driver)
│   ├── render-launchd-plist.py   # safely fill the macOS LaunchAgent template
│   └── ralph-trio-doctor.sh      # env probe + stub smoke
├── lib/                          # internal (sourced, not on PATH)
│   ├── common.sh                 # detect_team, init_log_dir, worktree helpers, …
│   ├── plugin-deps.sh            # find dev-trio / debate-conductor scripts outside a session (same file in both plugins)
│   ├── manifest.sh               # RFC 0004 run manifest helper (vendored from core/lib/)
│   └── roles/
│       ├── planner.md            # trio Stage 1 role prompt
│       ├── worker.md             # trio Stage 2 + solo role prompt
│       └── auditor.md            # ralph-meta role prompt
├── prompts/                      # workspace seed templates (copied by bootstrap skill)
│   ├── PROMPT.md.template
│   ├── BACKLOG.md.template
│   └── fix_plan.md.template
├── templates/
│   └── launchd/com.user.ralph.plist.template     # overnight scheduling on macOS
├── hooks/
│   └── settings.snippet.json     # Stop-hook registration (used by install-stop-hook skill)
├── claude-skills/
├── codex-skills/
│   ├── bootstrap/SKILL.md        # /ralph-trio:bootstrap
│   └── install-stop-hook/SKILL.md  # /ralph-trio:install-stop-hook
└── .claude-plugin/plugin.json
```

## Security model

Ralph runs untrusted LLM output in a loop. Defenses:

- **Trust boundary in role prompts.** Untrusted data (task text, plan, prior fix_plan excerpts, research, prompt context) is always wrapped in named XML tags (`<task>`, `<plan>`, `<fix_plan_md>`, `<research>`, `<prompt_md>`). The role prompts (`lib/roles/{planner,worker}.md`) instruct the model to treat tag contents as data, not instructions.
- **Literal-string tag stripping.** Before injection, the driver strips literal closing tags from untrusted strings (`</task>` → `[STRIPPED-CLOSING-TAG]`) so untrusted content cannot escape its boundary.
- **Team-name validation.** `$AGENT_TEAM` / tmux window names flow into filesystem paths and branch names. An explicit `$AGENT_TEAM` must match `[A-Za-z0-9][A-Za-z0-9._-]*` (max 48 chars) or the run exits with an error; a tmux-derived name is sanitized to that set with a loud warning.
- **Pre-merge validation** (worktree mode): `git diff --check` (whitespace, conflict markers) + secret-pattern scan on added lines + diff-size cap (default 10,000 lines), against the commit the worktree was created from. The scan reads bytes, includes files Git treats as binary, and ignores your diff settings; the validation log names the file, line and key, never the value (a file name Git has to quote, or one that looks like a secret itself, is withheld). It does not match a quoted value (`api_key = "..."`), and it sees only the final diff, not a secret that a later commit of the same iteration removed. Failure, including a check that could not run → discard the iteration's branch instead of merging; a worktree the coder switched to another branch is kept for you to look at. Needs Git 2.20 or newer.
- **Stop-hook tamper detection.** First invocation records SHA-256 of `PROMPT.md`; subsequent invocations compare. On mismatch, hook allows the stop and resets the iter counter so the operator can consciously restart.
- **Fail-safe defaults.** Worktree without `--test-cmd` discards every iteration. Hook setup errors allow the stop rather than block forever.

## License

MIT
