# spec-trio

Spec-anchored ralph-trio: an external `spec.md` is the load-bearing contract that gates the planner / coder / reviewer pipeline. Each agent sees the same frozen spec snapshot in its prompt; the driver enforces an allowlist scope check on the planner's `<allowed-paths>` and (optionally) a §5.N coverage classifier against commits made during the run.

Use spec-trio when you want **user intent to live outside the model** — the spec is the thing you edit when the model goes off-mission, not a re-prompt.

## When to use spec-trio vs ralph-trio

- **ralph-trio**: BACKLOG.md is your source of truth, completion is "agent writes `<promise>COMPLETE</promise>`". Good for open-ended exploration, refactors, "keep going until done".
- **spec-trio**: `spec.md` is your source of truth; BACKLOG entries cite `§N.M` sections of it. Reviewer rejects diffs that drift from the spec contract or touch §4 Constraints. Good for shipping a defined feature with verifiable test criteria — when you can write down what success looks like before the loop starts.

## Prerequisites

- `bash` (works with macOS 3.2; ≥ 4 recommended)
- `git`
- `jq` 1.6+ — required for RFC 0004 run manifests
- `claude` or `codex` for the selected planner and coder models; other CLIs require a registry adapter
- **`dev-trio` plugin** (provides `ask-reviewer.sh` reviewer + `ask-researcher.sh` Antigravity researcher; see [Sibling plugins outside a Claude Code session](#sibling-plugins-outside-a-claude-code-session))

Override the model CLI per stage:

```bash
CLAUDE_CLI=/path/to/claude       # default for every claude-driven stage
PLANNER_CLI=...                  # override planner only
CODER_CLI=...                    # override coder only
```

When `PLANNER_CLI` or `CODER_CLI` is set (non-empty), bash resolves its value when the stage starts: a builtin of that name (`true`, `:`) runs as the builtin, a shell function of that name is skipped (#396), and otherwise the executable it names runs (a path as given, a bare name from `PATH`). Nothing checks the value before then; a command that cannot be found fails its stage with rc 127.

`ask-reviewer.sh` also honors `CODEX_CLI` / `REVIEWER_CLI` (set inside dev-trio) for stubbing the reviewer.

### Sibling plugins outside a Claude Code session

A plugin's `bin/` is on PATH only inside a Claude Code session with that plugin enabled. Started from a plain terminal, launchd or cron, `spec-trio.sh` finds `ask-reviewer.sh` / `ask-researcher.sh` in this order:

1. `DEV_TRIO_BIN` — the dev-trio plugin's `bin/` directory. When it is set (non-empty) but lacks the script, the driver stops; it never falls back to another copy.
2. `PATH`, as inside a session.
3. The active host's plugin list: `claude plugin list --json` or `codex plugin list --json`. Claude project or local installs count only in the matching project; Codex uses the enabled installed cache version.

Under cron or launchd, either set `DEV_TRIO_BIN` to the installed plugin's real `bin/` (not a directory of symlinks; the scripts find their `lib/` next to it), or put the directory holding `claude` on PATH (e.g. `PATH=/Users/you/.local/bin:/usr/bin:/bin`). Step 3 always runs the `claude` it finds on PATH, never `CLAUDE_CLI`: that is the planner/coder model override, and a wrapper there could take `plugin list --json` as a prompt. Write absolute paths: launchd and crontab do not expand `~` or `$HOME` in these values. The model CLIs those scripts start (`codex`, `agy`) still come from PATH or their own `*_CLI` variables. `spec-trio-doctor.sh` shows which step found each script.

### Planner and coder success

The selected registry model receives the prompt on stdin or as one argument,
according to its adapter. Built-in Codex models use `codex exec -` and capture
`--output-last-message` as the stage answer. A `PLANNER_CLI` / `CODER_CLI` wrapper
must pass stdin through (`exec claude "$@"` does); see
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
These evidence exclusions do not exempt CLI state such as `.claude/` from the
planner allowlist or strict scope checks. Scope checks retain their existing
Git visibility rules: ignored untracked files are not inspected, while tracked
changes remain subject to the allowlist.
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

### Model configuration

The reviewer (`ask-reviewer.sh`) and researcher (`ask-researcher.sh`) come from the **dev-trio** plugin, which resolves each role through a shared, configurable model registry (`agent-team-models`). spec-trio inherits that resolution unchanged — point the reviewer or researcher at a different CLI globally with `agent-team-models set-role`, or per-run with dev-trio's `*_MODEL` env vars. See dev-trio's README for the registry reference.

## Install

Codex PM installation:

```bash
codex plugin marketplace add pandas-studio/agent-team-plugins
codex plugin add spec-trio@pandas-studio
codex plugin add dev-trio@pandas-studio
```

In Codex, use `$spec-trio:bootstrap`, `$spec-trio:run`, or the opt-in
`$spec-trio:install-pm`. Set `SPEC_TRIO_PM_HOST=codex` for direct script use.
Planner defaults to read-only `codex-plan`, coder to `codex-write`, reviewer to
Claude, and researcher to Antigravity. `--planner-model`, `--coder-model`,
`--reviewer-model`, and `--researcher-model` select alternatives per run;
`agent-team-models set-role spec-trio.planner <model>` and its coder equivalent
persist a binding. Run `agent-team-models preset add kimi-code` to select Kimi.
The selected CLI still needs authentication and appropriate edit permissions.

```
/plugin marketplace add pandas-studio/agent-team-plugins
/plugin install spec-trio@pandas-studio
/plugin install dev-trio@pandas-studio        # required (reviewer + researcher)
```

The reviewer dispatcher uses `DEV_TRIO_REVIEW_PROFILE=spec` with dev-trio 0.4.3 or newer so `OUT-OF-SCOPE` remains an explicit fourth verdict. Update both plugins together. Malformed reviews return a nonzero dispatcher exit code and are handled as UNKNOWN; nested reviewer dispatches do not overwrite the parent verdict.

Local development:

```
git clone git@github.com:pandas-studio/agent-team-plugins.git
claude --plugin-dir ./agent-team-plugins/spec-trio
```

## Quick start

```bash
/spec-trio:bootstrap                          # seeds spec.md, BACKLOG.md from templates
# edit spec.md — fill in §1 Goals, §2 Interfaces, §3 Behavior, §4 Constraints, §5 Test criteria, §6 Non-goals
# edit BACKLOG.md — add `- [ ] (§3.1) ...` task lines
spec-trio.sh --spec spec.md --backlog BACKLOG.md --max-iter 10 --test-cmd 'pytest -q'
```

Real runs require `--test-cmd 'COMMAND'`, including `--autoship`. Choose a
command that proves the task's behavior; the driver runs it with `bash -c` in
the active workspace (the iteration worktree when enabled). A missing or blank
command exits 2 before creating files or calling models. `--dry-run` needs no
test command and does not modify the backlog, even with `--coverage-requeue`.

Per backlog task, each iteration runs:

1. Select the first unchecked task without marking it complete. Capture one
   spec snapshot for the run; plan, code, review and coverage all use it.
2. Planner declares `<allowed-paths>`. Missing paths under strict scope block
   the run. Planner `## NEED RESEARCH` triggers research before implementation.
3. Coder implements the task. A failed coder cannot proceed to review or SHIP.
4. Check the contract and allowed paths, execute the test command, then check
   scope again. Record the command, test log and exit code in the coder manifest.
5. Reviewer returns its invocation-specific result. Research-informed retries
   repeat the coder, scope and test gates before re-review.
6. Mark the selected row `[x]` only after success and, in worktree mode, successful
   validation and merge. An agent's completion marker cannot skip pending rows.

Verdict dispatch:

| Result | Action |
| :--- | :--- |
| `SHIP` | Complete after gates and any required merge succeed. |
| `NEEDS-FIX`, planner/coder/test failure | Keep the same row pending; retry with failure-log context within the run caps. |
| `OUT-OF-SCOPE`, `DISCUSS`, `UNKNOWN` | Stop immediately, retain the pending task and preserve an active worktree for inspection. |
| Changed/deleted spec or changed backlog | Stop immediately; do not restore user files or silently adopt a new contract. |

In-place retries retain the task’s initial Git baseline for scope checks and review, including commits from failed attempts. A completed task starts a new baseline; worktree retries use the new workspace baseline because failed attempt branches are discarded.

The source spec, frozen snapshot and backlog are checked before and after each
external stage and before completion. A worktree's spec/backlog copies are also
protected against changes from their starting state. Guard stamps include the
resolved destination, so retargeting an intermediate symlink is detected even
when the destination files contain identical bytes. This detects changes at
stage boundaries; it is not an OS-level write sandbox.

### Exit status and migration

Existing real-run commands must add `--test-cmd`. Previous `[x]` entries remain
unchanged; inspect and reopen any historical tasks you want verified again.

| Exit | Meaning |
| :--- | :--- |
| 0 | All queued tasks completed, or successful dry-run (explicitly labeled). |
| 1 | Execution, persistence, coverage execution or worktree operation failed. |
| 2 | Invalid arguments or missing prerequisites. |
| 3 | Pending tasks remain after a cap, or coverage requeued work. |
| 4 | Human attention required: contract/backlog change or blocking review. |
| 130 | Interrupted; the current uncompleted task remains pending. |

The final summary records `status`, `completed`, `pending`, `reason` and `exit`.
A successful merge followed by cleanup failure counts the task completed but
exits 1; a failed merge leaves the task pending. A coverage gap alone remains
advisory, but `--coverage-requeue` creates pending work and therefore exits 3.

Coverage classification never edits the live backlog. The driver stages requeue
additions separately, checks the original backlog and resolved symlink destination,
then publishes the prepared contents atomically. Concurrent edits block the run;
persistence failures exit 1. Standalone `spec-coverage.sh --requeue` also exits 1
on append failure, retaining any rows successfully appended before the error.

Useful flags:

- `--strict-scope` (default ON) — enforce both gates. `--no-strict-scope` downgrades both to warnings.
- `--coverage-check` — after the run, classify each `### §5.N` test-criterion subsection against commits made during the run (`COVERED` / `PARTIAL` / `NOT-COVERED`).
- `--coverage-requeue` — additionally append each `NOT-COVERED` criterion as a new BACKLOG task.
- `--worktree` — run each iter in a throwaway git worktree; fast-forward merge after tests and SHIP; discard retryable failed attempts and preserve blocked worktrees.
- `--autoship` — skip the reviewer stage (still gates on contract, scope and tests). Useful for mechanical refactors with a tight allowlist.
- `--dry-run` — no model calls; still emits manifests. **Bypasses scope and test execution; preserves the backlog.**
- `--no-research` — skip both NEED RESEARCH branches (planner Stage 1.5 + reviewer Stage 3.5; no `ask-researcher.sh` dep).

## Workspace artifacts

Logs land in `$PWD/.spec-trio/log/<team>/` (override with `SPEC_TRIO_WORKSPACE=/path/elsewhere`).

A run that **creates** that folder puts a one-line `.gitignore` (`*`) in it, so `git add -A` does not take the transcripts. A folder that was there before, such as one made before 0.3.41, is left alone, because it could hold files of yours. Files that Git already tracks stay tracked. If the file cannot be written, that run prints a warning and goes on, and later runs do not try again. To cover all of these, add `.spec-trio/` to your ignore rules.

```
$PWD/.spec-trio/
└── log/<team>/
    ├── .gitignore                                        one line: *
    ├── spec-trio-<TS>.log                                per-run summary
    ├── spec-trio-<TS>-iter-N-{plan,code,review,research}.log
    ├── spec-trio-<TS>-iter-N-{plan,code,review,research}.manifest.json
    ├── spec-trio-<TS>-iter-N-scope.log                   when a gate fires
    ├── spec-trio-<TS>-coverage.log                       --coverage-check output
    └── latest-spec-trio.log                              symlink to most-recent summary
```

Team namespace priority: `$AGENT_TEAM` env > tmux `@team-name` window option > tmux session name > herdr tab (`herdr-<tab id>`, outside tmux) > `default`. A run started in herdr before the herdr name existed wrote under `default`; see [Team namespaces](../README.md#team-namespaces).

## Standalone coverage classifier

```bash
spec-coverage.sh --spec spec.md --since-ref HEAD~10
# or, for legacy audits, omit --since-ref to scan all reachable commits:
spec-coverage.sh --spec spec.md
# with reviewer verdict rollup (per-row [reviewer: X SHIP, Y NEEDS-FIX, …]):
spec-coverage.sh --spec spec.md --since-ref HEAD~10 \
                 --manifest-history $PWD/.spec-trio/log/<team>
```

**This is implementation-trace classification, not proof of passing tests.** Test
commands and their outcomes are recorded separately in coder manifests.

Classification rules:

- **COVERED**: at least one commit message in the range contains the exact `§5.N` identifier (so `§5.10` or `§5.1.2` cannot cover `§5.1`) (worker.md commit convention: `git commit -m "spec §N.M: ..."`).
- **PARTIAL**: no §-citation, but a distinctive keyword from the criterion heading appears in some commit's message or diff (catches "did the work, forgot to cite"). Skipped with `--no-partial`.
- **NOT-COVERED**: neither.

`--requeue BACKLOG.md` appends NOT-COVERED criteria as `- [ ] (spec coverage gap §5.N) <name>` for a follow-up run.

## When to reach for debate (spec amendment, not clarification)

Repeated `OUT-OF-SCOPE` verdicts or coverage gaps that won't close usually signal **the spec itself is wrong** — not the implementation. When the spec needs *amendment* (a §3 behavior contradicts §4 constraints; a §5 test criterion is unreachable without adding a non-goal), don't hand-edit `spec.md` in isolation. Frame the amendment as a stance and run the debate-conductor plugin against it:

```bash
debate.sh -n 3 \
  "spec.md §3.2 'idempotent retry' vs §4.1 'no shared state' — A: drop §4.1 / B: relax §3.2 to at-least-once" \
  spec.md
```

The transcript becomes the rationale for the spec edit. Re-run `spec-trio.sh` after committing the amended spec — coverage / scope verdicts now compare against an internally-consistent contract instead of diverging from a broken one.

## Variant-internal helpers

`spec-trio-doctor.sh` — env probe + cross-plugin dep check + stub smoke. Exits 0 on healthy install; FAILED on broken layout or missing required tools; WARN (still exits 0) on missing dev-trio (since `--dry-run` / `--autoship` can run without it).

```bash
spec-trio-doctor.sh
```

`tests/smoke-pr5.sh` — comprehensive manifest/scope smoke (RFC 0004 fixtures): both scope gates, dispatch states, manifest schema invariants, and the coverage `--manifest-history` rollup with anchored-regex behavior (§5.3 doesn't match §5.30).

```bash
bash $PLUGIN_ROOT/tests/smoke-pr5.sh
```

The smoke auto-discovers a sibling `dev-trio` plugin checkout and prepends its `bin/` to PATH; you don't need dev-trio installed if you're in a sibling-checkout layout.

## Verification tests

From the repository root, run `python3 spec-trio/tests/test_verification.py` for
model-free driver verification, or `bash scripts/check.sh` for the full sequential
check suite. Verification replaces external model CLIs with local fixtures.

The verification harness allows 120 seconds per driver invocation, 60 seconds
for readiness waits, 30 seconds for interrupt shutdown, and 10 seconds for
process teardown checks, including reaping and process-status polling. Slow or
busy machines can multiply all four limits with a test-only environment variable:

```bash
SPEC_TRIO_TEST_TIMEOUT_SCALE=2 python3 spec-trio/tests/test_verification.py
SPEC_TRIO_TEST_TIMEOUT_SCALE=2 bash scripts/check.sh
```

The default multiplier is `1`; the minimum is `0.1`. The accepted grammar is
`[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?`, matching the entire value. Use ASCII
digits with no leading sign and at least one digit on each side of a decimal
point, if present. Scientific notation permits a sign on the exponent: `0.5`,
`2e0`, `1e+1`, and `1e-1` are valid examples. Leading zeros are allowed.
Whitespace, underscores, empty values, non-ASCII digits, leading signs (such as
`+1`), `.5`, and `1.` are invalid. The value must be at least `0.1`, and all
scaled timeouts must be finite.

Direct execution, unittest import/discovery, and `check.sh` validate this setting
before running test fixtures (discovery reports invalid settings as a module
loading error). `python3 spec-trio/tests/test_verification.py --check-config`
validates the setting alone. This setting applies only to the spec verification
harness, not to the driver's `--max-runtime`, other suites, or the controlled
clock used to test runtime caps. Tests still finish as soon as their work
completes; the limits add no delay.

Timeout and readiness failures report the test, phase, command, effective limit,
and the first/last 4 KiB of each captured stream, with omitted byte counts.
Successful results retain the full output. Supervisor internal failures are
reported separately from driver exit codes, with their traceback in captured
stderr and `returncode=None` when no driver result is available. A genuine driver
exit code `125` remains `125`.

Each invocation keeps a supervisor alive as its process-group leader until
cleanup has signalled the group, then reaps it. This prevents a recycled PID
from receiving a later cleanup signal, including when the driver exits before
its children. A separate ownership pipe lets the supervisor terminate its
group if the test runner is forcibly killed, both during driver execution and
after driver completion.

Cleanup always attempts to close both control descriptors. If the initial reap
fails, the resulting owner EOF triggers supervisor termination before one final
bounded collection attempt, without signalling the group again. An unconditional
context-exit close also preserves owner EOF if cleanup is interrupted. Each
attempt uses the scaled 10-second cleanup budget (at most 20 seconds times the
scale across both waits). Both control descriptors are attempted even if a
close fails. Cleanup errors fail an otherwise successful test; when a test
already failed, they are reported without replacing its original exception.

Child stdin is `/dev/null` (reads return EOF). Fixture Git and standalone
coverage commands also use the scaled execution limit.
Interrupt fixtures wait for a signal instead of expiring after a fixed sleep.

## Architecture

```
spec-trio/
├── bin/                          # on PATH while the plugin is active
│   ├── spec-trio.sh              # main driver (3-stage + scope gates + coverage)
│   ├── spec-coverage.sh          # standalone §5.N coverage classifier
│   └── spec-trio-doctor.sh       # env probe + stub smoke
├── lib/                          # internal (sourced, not on PATH)
│   ├── common.sh                 # workspace / team / log / worktree / promise — vendored from ralph-trio
│   ├── plugin-deps.sh            # find dev-trio scripts outside a session (same file as ralph-trio's)
│   ├── manifest.sh               # RFC 0004 run manifest helper — byte-identical copy of ralph-trio's
│   ├── verification.sh           # frozen contract, test gate and task lifecycle
│   ├── spec-helpers.sh           # parse_allowed_paths, check_scope, parse_test_criteria, criterion_keywords
│   └── roles/
│       ├── planner.md            # Stage 1 spec-aware planner (emits <allowed-paths>)
│       ├── worker.md             # Stage 2 spec-aware coder (respects allowlist, cites §N in commits)
│       └── reviewer.md           # Stage 3 spec-aware reviewer (adds OUT-OF-SCOPE verdict tier)
├── prompts/                      # workspace seed templates (copied by bootstrap skill)
│   ├── spec.md.template          # §1–§6 spec scaffold
│   ├── BACKLOG.md.template       # task-list with §-citation examples
│   └── fix_plan.md.template      # iteration log; driver owns completion
├── tests/
│   └── smoke-pr5.sh              # manifest/scope smoke (manifests + gates + coverage rollup)
├── claude-skills/
├── codex-skills/
│   └── bootstrap/SKILL.md        # /spec-trio:bootstrap
└── .claude-plugin/plugin.json
```

## Security model

spec-trio runs untrusted LLM output in a loop against a spec contract. Defenses (mostly inherited from ralph-trio's playbook, plus spec-specific):

- **Trust boundary in role prompts.** Untrusted data (task text, spec body, plan, prior fix_plan excerpts, research, prompt context) is always wrapped in named XML tags (`<task>`, `<spec>`, `<plan>`, `<fix_plan_md>`, `<research>`, `<prompt_md>`). The role prompts instruct the model to treat tag contents as data, not instructions.
- **Literal-string tag stripping.** Before injection, the driver strips literal closing tags from untrusted strings (`</spec>` → `[STRIPPED-CLOSING-TAG]`) so untrusted content cannot escape its boundary.
- **Scope gates as hard contract enforcement.** The planner's `<allowed-paths>` block becomes a deterministic filter — gate 1 rejects plans without one (under strict-scope), gate 2 rejects coder output that touches anything outside it. §4 Constraints get an additional absolute check in the reviewer prompt.
- **Team-name validation.** `$AGENT_TEAM` / tmux window names flow into filesystem paths and branch names. An explicit `$AGENT_TEAM` must match `[A-Za-z0-9][A-Za-z0-9._-]*` (max 48 chars) or the run exits with an error; a tmux-derived name is sanitized to that set with a loud warning.
- **Pre-merge validation** (worktree mode): `git diff --check` (whitespace, conflict markers) + secret-pattern scan on added lines + diff-size cap (default 10,000 lines), against the commit the worktree was created from. The scan reads bytes, includes files Git treats as binary, and ignores your diff settings; the validation log names the file, line and key, never the value (a file name Git has to quote, or one that looks like a secret itself, is withheld). It does not match a quoted value (`api_key = "..."`), and it sees only the final diff, not a secret that a later commit of the same iteration removed. Failure, including a check that could not run → discard the iteration's branch instead of merging; a worktree the coder switched to another branch is kept for you to look at. Needs Git 2.20 or newer.
- **OUT-OF-SCOPE stops for human attention**, without marking the task done. A bad allowlist that loops the reviewer would burn iterations; the driver routes it to fix_plan with `human attention — spec violation` and lets the operator fix the spec or re-scope the task.

## License

MIT
