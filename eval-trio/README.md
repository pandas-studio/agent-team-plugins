# eval-trio

**Checks a finished change against its task, and tells you if the evidence holds.**

You give it the task, the criteria, the change and the test commands. It copies
them, runs your checks on the copy, and asks one model to find a counterexample.
A second model then judges the evidence. The answer is `PASS`, `FAIL`, `HOLD` or
`ERROR`, with a report you can read afterwards. It never edits the change and
never merges anything.

This plugin is a preview: commands and file formats can still change.

## What a run looks like

A repository has a branch `fix` that changes `len(items) // size` so that a
partly filled last page counts. The case holds one test for that bug, and says
that it must fail on `main` and pass on `fix`.

```text
PASS — checks_and_reviews_passed (…/report.json)
```

The test failed on `main` with the expected `AssertionError` and passed on `fix`.
Antigravity found no counterexample, and Codex judged that the change meets the
criteria. This was a real run with the default models. It took 1 minute 40
seconds. A larger change takes longer.

`PASS` is not a proof: it means that these checks passed and that neither model
found a problem.

## Requirements

- macOS or Linux (on Windows, WSL), Python 3.9 or later, and Git if you evaluate
  a branch or a commit.
- For the model reviews: `jq`, the [dev-trio](../dev-trio) plugin, and the two
  CLIs, installed and logged in. By default these are Antigravity (`agy`) as the
  Challenger and Codex (`codex`) as the Judge. When Codex or Antigravity leads,
  Claude (`claude`) judges.

A run that passes its checks starts two model reviews. They use your own quota or API credit, and the
task, the change and the check results go to those providers. With
`--checks-only` you need neither dev-trio nor a model, but the best result is
then `HOLD`.

## Install

Claude Code 2.1.275 or later:

```text
/plugin install eval-trio --marketplace pandas-studio/agent-team-plugins
/plugin install dev-trio@pandas-studio
/reload-plugins
```

Codex:

```bash
codex plugin marketplace add pandas-studio/agent-team-plugins --ref main
codex plugin add eval-trio@pandas-studio
codex plugin add dev-trio@pandas-studio
```

Antigravity:

```bash
git clone https://github.com/pandas-studio/agent-team-plugins.git
agy plugin install "$PWD/agent-team-plugins/eval-trio" --scope user
agy plugin install "$PWD/agent-team-plugins/dev-trio" --scope user
```

## First run

**eval-trio runs the submitted code with your permissions.** The copy it works on
is not a sandbox: it does not block the network or files elsewhere. Only evaluate
code you would run yourself, or use a VM or container.

1. Commit the change on a branch.
2. Ask your host, for example in Claude Code:

   ```text
   /eval-trio:evaluate Judge the branch fix against main. The task is in task.md and the criteria are in criteria.md. The test reproducer.py must fail on main and pass on fix.
   ```

   In Codex the skill is `$eval-trio:evaluate`. The host writes the case file
   and runs it.
3. Read `report.md`. `report.json` next to it is the authoritative result.

### From a terminal

Write the case file first, as in [Case format](#case-format), with the task, the
criteria and the tests beside it. `EVAL` is the plugin's folder: `eval-trio/` in a
clone of this repository.

```bash
EVAL=/path/to/agent-team-plugins/eval-trio
"$EVAL/bin/eval-trio" run --case='case.json' --output-dir='/path/outside/the/project/run-1' --allow-execution
```

Add `--checks-only` to skip the models. `--output-dir` must not exist yet, but
its parent must; the run creates it, readable only by you. Choose a folder
outside your project, so that its logs are not committed. Without
`--allow-execution`, which confirms that the submitted code may run, no check
and no model runs.

## Settings

| Variable | Meaning |
| --- | --- |
| `EVAL_TRIO_CHALLENGER_MODEL` | Default `agy` |
| `EVAL_TRIO_JUDGE_MODEL` | Default `codex`, or `claude` when `DEV_TRIO_PM_HOST` is `codex`. It must differ from the Challenger |
| `DEV_TRIO_PM_HOST` | `claude` (default) or `codex`: which host leads. The skills set it; the one for Antigravity sets `codex` |
| `DEV_TRIO_BIN` | dev-trio's `bin/` folder, if it is not found by itself |

Two ids that run the same CLI, such as `codex` and `codex-plan`, count as
different ([#501](https://github.com/pandas-studio/agent-team-plugins/issues/501)).

dev-trio is looked for in this order: `DEV_TRIO_BIN`, the folder next to
eval-trio, PATH, Codex's enabled `dev-trio@pandas-studio` when
`DEV_TRIO_PM_HOST` is `codex`, then Claude Code's. A `DEV_TRIO_BIN` without the
review script is an error.

Checks get only `PATH`, `LANG` and an empty `HOME` and `TMPDIR`. The reviewers keep
your normal environment, because they need your logins, except for the variables
that point Git at a repository.

When a check or a reviewer ends or runs out of time, its process group is killed.
If the system refuses that, processes may still run and the result is `ERROR`. The
report says why, except for a run that you interrupted. A process that moved itself
to another group, or that runs as another user, can survive.

## Case format

The case from the example above:

```json
{
  "schema_version": 1,
  "preset": "bug-fix",
  "task": "task.md",
  "criteria": "criteria.md",
  "submission": {"kind": "git", "repo": "../pager", "base": "main", "head": "fix"},
  "checks": [
    {
      "id": "reproducer",
      "baseline": true,
      "argv": ["python3", "-m", "unittest", "test_reproducer"],
      "expected_base": {"rc": [1], "stderr_regex": "AssertionError"},
      "files": [{"source": "reproducer.py", "target": "test_reproducer.py"}]
    }
  ]
}
```

Task, criteria, and check file sources are regular files beneath the case
directory; symlinks and path traversal are rejected. Submission paths may be
absolute or relative to that directory. Directory submissions omit a top-level `.git` folder and
reject symlinks and special files. Git submissions read committed objects at
the resolved SHAs, require base to be an ancestor of head, and reject
symlinks, gitlinks, and special modes. Dirty working-tree data is excluded;
the Git source recheck compares the selected commit refs, not unrelated
working-tree files.

`preset` is `generic` or `bug-fix`. For a generic case, `submission` can be a
`directory` or `file` with `path`, or a Git range. Checks run against the head
copy and must exit zero. For `bug-fix`, at least one `baseline: true` check
runs the **same argv and independent check files** on base and head. Base must
exit with one of the nonzero `expected_base.rc` values and match any optional
`stdout_regex`/`stderr_regex`; head must exit zero. Check IDs must be unique,
and all check definitions and independent files are validated before any check
runs. Check files cannot replace
submission files. Give the test as a check file and name its failure with a
regex: with `rc` alone, a test that is missing on base can look like the
expected failure. Timeouts, signal deaths, spawn errors and output-limit events are
`ERROR`, never an expected base failure. Output is capped at 64 KiB combined;
an over-cap result is `ERROR`, so a pattern cannot be silently missed. The output
bytes that were read are kept in `evidence/outputs/`: all of them, unless the check
was stopped. When models review, `checks.json` contains
bounded excerpts, hashes, and paths to those files. The combined `checks.json`
model attachment has a 128 KiB limit, including commands and check-file
metadata; exceeding it is `ERROR`. Checks run once; non-determinism is not
retried or hidden.

Each check can set `timeout_seconds`; the default is 30.

## Decision contract

`report.json` schema version 1 is authoritative; `report.md` is a summary.
The public schemas are in `schema/case.schema.json` and
`schema/report.schema.json`.
`mode` is `full`, `checks-only`, or `review-only` (no fixed checks), or `null` when
the case was refused before a mode was set. `--checks-only` with no check is an
`ERROR`. The final
`status` and process exit code are independent of the mode:

| Precedence | Condition | Status | Exit |
| --- | --- | --- | ---: |
| 1 | Invalid input, infrastructure/model failure, missing or malformed exact review result, timeout, signal death, output cap, or model attachment size limit | `ERROR` | 3 |
| 2 | Head check nonzero, base failure signal mismatch, Judge `NEEDS-FIX`, or Judge Blocker/Major finding | `FAIL` | 1 |
| 3 | Challenger verdict other than `SHIP` or any finding, Judge `DISCUSS`/Minor finding, checks-only success, or no fixed checks | `HOLD` | 2 |
| 4 | All fixed checks pass, Challenger `SHIP` with empty findings, Judge `SHIP` with no findings | `PASS` | 0 |

Exit status 2 is also what a wrong command line returns, without a report. A
script should read `status` from a `report.json` with `complete: true`.

An open Challenger finding always blocks PASS in v1, even when the Judge says
SHIP. `--checks-only` success is HOLD because it has no independent model
review. A review-only result is HOLD at best, because it has no fixed checks; the Judge
verdict remains in `models.judge.result`. Valid `SHIP`, `NEEDS-FIX`, and
`DISCUSS` come from the exact dev-trio `.review.json`. `parse-failed`,
`invocation-failed`, `permission-denied`, a missing receipt, or a wrapper
exit/result mismatch produce ERROR. No Markdown or `latest` link determines a
status. The per-invocation receipt binds the result path; `result_sha256` records its hash.

The Challenger uses a separate dev-trio `ask-reviewer.sh` invocation with an
adversarial role prompt and the `agy` model by default. This gives it the same
structured `.review.json` contract as the Judge. Both receive task, criteria,
and frozen check evidence in the run's evidence directory; the Judge also sees
the Challenger's exact result. These inputs are untrusted prompt data.
The directory includes `submission/`, `checks/<check-index>/` copies of the
independent check files, and `base/` for Git cases. `checks.json` names each
copied file. Full check outputs in `outputs/` are covered by evidence hashes.
Scratch HOME and TMPDIR for each check live outside its copied
submission workspace. Reviewer Git discovery is bounded at the run directory
parent so an output directory inside a repository does not point the reviewer
at the live source tree.
The evidence directory is fixed before review, not protected from a model that
has host file access. The report records evidence digests for audit, and the
submission is never intentionally modified.

`report.json` is published last with `complete: true`. It includes input and
workspace hashes, check commands and bounded outputs, model result paths and
hashes, final reason, and exit code. On interruption or evaluation error it
records `ERROR` where possible. Test output and model logs are private under
the run directory; anyone with access to that directory can read them.
