---
name: evaluate
description: Evaluate a submitted local result against a task and criteria with fixed checks, a Challenger, and an independent Judge.
---

# Eval Trio

Create a version 1 case JSON following [README](../../README.md). Put the task,
criteria, and independent check files beside it. Resolve the plugin root from
this skill's location, then run
`DEV_TRIO_PM_HOST=codex '<plugin-root>/bin/eval-trio' run --case='<case.json>' --output-dir='<fresh-private-dir>' --allow-execution`.
The path and each value are one single-quoted word, and a `'` inside one is
written `'\''`; never double quotes. Join each value to its option with `=`: after
a space, a value that starts with `-` can be read as another option.
Use `--checks-only` to skip model reviews and authentication. Check the
authoritative `report.json`, its `status`, `mode`, `reason`, and `exit_code`.
`PASS` requires fixed checks and both model reviews; `HOLD` is never a pass.
Never claim the copied workspaces are an OS sandbox. Submitted code and model
tools can run with the invoker's privileges. Do not modify the submission.
