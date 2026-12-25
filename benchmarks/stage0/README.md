# Stage 0 of the review benchmark

[RFC 0006](../../rfcs/0006-review-benchmark.md) asks whether a
review by another vendor's model finds more than a review by the author's own
model. Stage 0 answers none of that. It checks that the apparatus works: 40
reviews (10 candidates with a seeded bug and 10 correct ones, each read once
by two reviewers) and 2 author calls on a practice task. This directory is
that apparatus. It is not a plugin and has no version.

No model has been called yet. Everything below was run with a stand-in CLI or
a stand-in API, and a run without them stops before its first attempt as long
as no API key is stored (see the last section).

## Layout

| Path | What it is |
| --- | --- |
| `tasks/<id>/` | The published part of a task: `task.md` (the only text a reviewer or author gets), `base/` (the skeleton, which becomes the baseline commit) and `candidate/` (the change under review) |
| `withheld.sha256`, `withheld.py` | The hashes of the parts that are not published yet, and the tool that checks them: each task's `hidden_tests/`, `reference/` and `meta.json` (class, number of tests, mutants, the seeded bug and its fix) |
| `validate_tasks.py` | Accepts a task when its reference passes the hidden tests, each of at least three different mutants fails, and the candidate ends as its class says. "Fails" means every test ran and one failed |
| `run_reviews.py` | One container per review, through `ask-reviewer.sh --summary -m <id> --with-spec` |
| `run_authors.py` | One container per author call, then the hidden tests |
| `models.json`, `authors.json` | The two reviewers and the two authors, with sandbox and model name fixed |
| `evidence.py` | Reads the model and the token counts from each CLI's own records |
| `classify.py` | The four classes of RFC section 3, and separately whether an attempt may be counted |
| `make_sheet.py` | The sheet a person labels, without reviewer names |
| `check_isolation.py` | What a reviewer's and an author's container is given and can read |
| `credentials.py` | Reads the API keys from the keychain and looks for them in what an attempt left |
| `seccomp.json` | The system calls an attempt's container is refused |
| `check_permissions.py`, `fake_api.py` | What the real CLIs let a model do in an attempt, measured with a stand-in for both vendors' APIs |
| `stub_cli.py` | The stand-in CLI |
| `Dockerfile` | `base` (what the wrapper needs) and `cli` (adds codex and Claude Code at fixed versions, and what Claude Code's sandbox needs) |

## Withheld until the run is over

This repository is public and a real attempt has the network. A task's hidden
tests, its reference solution and its `meta.json` say what a reviewer must
not know, so they are not in the repository before the run. `withheld.sha256`
lists the hash of each of those 63 files: it fixes them before the run, and
`python3 benchmarks/stage0/withheld.py check DIR` shows that a directory holds
exactly those files. They are published, beside the tasks, with the results.

Until then they are in a directory `withheld/` beside this file, which Git
ignores, on the machine of whoever runs the benchmark. Without it the
commands below stop with a message, and the tests that build attempts are
skipped.

## Run it without a model

```sh
docker build --target base -t stage0-attempt:base benchmarks/stage0
python3 benchmarks/stage0/withheld.py check          # 63 files, all as listed
python3 benchmarks/stage0/validate_tasks.py          # 21 of 21 tasks accepted
python3 benchmarks/stage0/check_isolation.py         # isolation check: passed
python3 benchmarks/stage0/check_isolation.py --self-test
python3 -m unittest benchmarks/stage0/test_*.py
```

`scripts/check.sh` does not find these tests. The tests that need Docker are
skipped, with a message, when an image is missing; one of them needs the
`cli` image.

## What a run leaves

`RUN_DIR` must be outside the checkout, and its path must not hold the user's
name, the home directory or the machine's name: a container can read the host
path of every directory mounted into it (`/proc/self/mountinfo`).

The first invocation copies `dev-trio/` and this directory, without ignored
files, to `RUN_DIR/snapshot`, and adds the withheld files after checking them
against `withheld.sha256`. Every attempt is built from that copy, so a change
in the checkout during a run changes nothing. `RUN_DIR` also keeps the
settings and the schedule of its first invocation; a later invocation with
other ones, or one that finds the snapshot changed, is refused.

Each attempt has a directory under `RUN_DIR/attempts` (`a001`… for reviews,
`w001`… for authors):

- `attempt.json` is written before the container starts, as soon as it ends
  and after the results are collected. The exit status and a timeout in it
  are what the runner saw.
- `review.json` is the wrapper's result file, when the call left one.
- `evidence.json` is what the CLI's own records say about the model.
- `home/`, `log/` and `repo/` are the container's home, the wrapper's log
  directory and the reviewed copy.

An attempt that has a directory is never run again. A failed attempt stays a
failure. The runner puts the file `done` into the directory once everything
about the attempt is on disk. A directory without it is an attempt the runner
did not get to the end of, because of an error, a signal or a power cut, and
both runners refuse to start in that `RUN_DIR` until a person has looked into
it and put an empty `done` there. `attempt.json` names the attempt's container
(`container`): a runner that was killed outright could not end it, so look
for it with `docker ps --all` first. An attempt that stops the run gets its
`done` only after `RUN_DIR/stopped` is written.

A run stops, and `RUN_DIR/stopped` says why, when Docker could not start a
container, when Docker does not confirm after a call that the container is
gone (asked after every call, and after a `docker kill` when the call timed
out, its client was killed, or the runner itself was interrupted or failed
during the call), and, in a run that calls models, at the first attempt that
left the API key in a file, that used no tokens, whose call failed, or whose
model is not confirmed to be the approved one. Nothing starts in that `RUN_DIR` until the file is
removed. An attempt runs the image by its id, which `RUN_DIR/image.json` keeps from the
first invocation of either runner, so a tag that is moved meanwhile changes
nothing, and an invocation of either runner that finds another id is refused.

## Limits

- **Network and this repository.** A real attempt needs the network to reach
  its model, and nothing here narrows it to that. The repository is public,
  and the wrapper's manifest, which is in the container, names it. That is
  why the hidden tests, the references and `meta.json` are withheld (above).
  What is published can still be fetched by a CLI that chooses to: every
  task's description and candidate, and this directory's programs. Whether
  the CLIs can and do is not measured.
- **Permissions.** Each CLI's own sandbox limits the commands it runs, and
  `check_permissions.py` measures the outcome with the real CLIs and a
  stand-in API. It tries one shell command per attempt and one connection, to
  the only server there is: a reviewer's command can read and run the code, cannot write
  to the repository or the home directory, opens no connection and sees no
  key; an author's command can also write to the repository. Web search and
  subagents are off for both. Three differences are left; the first two were seen while the check was
  written and are not part of it. Codex refuses
  commands of the form `rm -f`, Claude Code does not. Claude Code's commands
  can write to a temporary directory, a Codex reviewer's cannot. Claude Code
  has a Read tool, and an author's also Edit and Write, beside the shell.
- **What holds the key back.** The CLI has the key and the network; only its
  sandbox keeps them from a command. To let that sandbox start, the container
  runs with `seccomp.json`, which is Docker's default profile plus the calls
  that build a namespace, and with an unmasked `/proc`, but without any
  capability. The search for the key finds it as it was given, not encoded or
  divided. An attempt during which the runner was interrupted, or whose
  container was not confirmed gone, has not been searched: do that with
  `credentials.py search DIRECTORY` before anything else.
- The containers were run on Docker Desktop for macOS, which shows a mounted
  directory as owned by the container's user. A Linux host has not been tried.
- `check_isolation.py` says what a process in the container can read. What
  the real CLIs let a command do is measured by `check_permissions.py`. It recognises a
  withheld file by its whole content: a part of one inside another file, and
  the Git objects of a copy, are not looked into.
- The hidden tests and the code under test share one Python process. That is
  enough for code that is merely wrong, and no defence against code written
  to deceive its tests. Stage 0 grades this directory's files and two answers
  to a practice task.
- The reviewers differ from the product's defaults: the sandbox and the model
  are fixed in `models.json`, where the built-in `codex` model passes no
  `--sandbox` argument.
- An attempt whose records name no model or more than one, or hold more than
  one session, cannot be counted. A Claude Code subagent that ran another
  model makes it more than one, and a session or subagent transcript that
  cannot be read or names no model, or a directory of the home that cannot be
  listed, makes the attempt one without a model: either could hide another
  model. So does a record with a line that is not valid UTF-8 and one JSON object
  without a repeated key, `NaN` or an infinity
  (a call that is killed while it writes one leaves such a line) or with a
  `model` entry that cannot be a model's name, and a link or a `.jsonl`
  file under `.claude/projects` or `.codex/sessions` that is not one of the
  records read. Whether the CLIs write such files in ordinary use is not
  known; the first real attempt will show it in `evidence.json`.
- The records are written inside the container. A confirmed model means that
  the CLI's own records name it, not that nothing else could have written
  them.
- An author's call that exits with an error or times out is `no-solution`
  whatever it left in the module. The hidden tests run on Python 3.13 and the
  attempt containers hold Python 3.11.
- What a container writes to its output, its home and its log directory is
  kept without a size limit. Only what the runner reads back from there is
  bounded, and no link is followed when it does.
- The images are recorded by their id for each run, but the Dockerfile
  installs Debian packages without fixing their versions, so two builds can
  differ.
- A container sees the host path of `RUN_DIR` and the attempt's number in its
  mount table. The runner refuses a `RUN_DIR` whose path would name the user
  or the machine there.
- The repository an author's container wrote to is read as plain files. Git
  is never run on it. A reviewed copy is read again only by the search for the
  API key.

## Calling models

Decided by the repository owner on 2026-12-25: one API key per vendor made for
this benchmark alone, the models `gpt-6.3-astra` and `claude-opus-5-6`, 42
calls without a retry, and reviewers that may read the repository and run
commands but not write to it or reach the network from a command. Both CLIs run
at the effort `high`, set in `models.json` and `authors.json`. Left alone they
differ: Codex asked for `low` and Claude Code for `medium`.

### Before the run

The owner makes the two keys. The spending limit of each must cover the whole
run, because an attempt that fails on it is not repeated; for the same reason
look up both accounts' limits per minute. From the root of the checkout:

```bash
docker build --target cli -t stage0-attempt:cli benchmarks/stage0
python3 benchmarks/stage0/credentials.py store codex    # asks for the key
python3 benchmarks/stage0/credentials.py store claude
python3 benchmarks/stage0/check_permissions.py          # made-up keys, no model
```

The check prints the id of the image it ran. `RUN_DIR/image.json` must name
the same one.

### The run

`RUN_DIR` holds results that cannot be made again, so not a temporary
directory, and its path must not name the user. The runners let only the user
enter it. The author runner calls each CLI once, which tries both keys first:

```bash
RUN_DIR=/Users/Shared/stage0-run1
RUN=("$RUN_DIR" --seed 20261225 --codex-model gpt-6.3-astra
     --claude-model claude-opus-5-6 --max-calls 42)
python3 benchmarks/stage0/run_authors.py "${RUN[@]}"
python3 benchmarks/stage0/run_reviews.py "${RUN[@]}" --limit 1  # repeat until each reviewer has one
python3 benchmarks/stage0/run_reviews.py "${RUN[@]}"            # the rest
```

Before going on from one line to the next, read `attempt.json` and
`evidence.json` (model, tokens, effort) of the new attempts, and `review.json`
of a review.

A runner gives a key only to that vendor's CLI, in one environment variable
of the attempt's container. When the container is gone it looks for the key
in what the attempt left, before anything reads, copies or grades that, and
stops the run when it finds the key or cannot search everything (1 GiB or two
minutes at most).

A call that fails or times out also stops the run. The attempt stays a failure
and stays in the count; when the cause is gone, remove `RUN_DIR/stopped` and
start the same command again, which goes on with the next attempt. The same
holds for a refused key, but first search `RUN_DIR` for it (step 1 below), as
that is not possible once it is replaced, and then store the right one. A new
`RUN_DIR` counts its calls from zero and repeats those already made, so ask
the repository owner before starting one.

### After the run

1. `python3 benchmarks/stage0/credentials.py search "$RUN_DIR"`. It needs both
   keys, so do it before the next step. Unless it says `not found` for both,
   publish nothing of the run. Publish nothing either of an attempt whose
   `attempt.json` has another `key_search` than `not found`.
2. Revoke both keys, whatever came of the run, and delete the two items:
   `security delete-generic-password -a stage0 -s stage0-benchmark-codex`, and
   the same for `-claude`.
3. Of an attempt, publish `attempt.json`, `evidence.json`, `review.json`, the
   review's full text and the wrapper's record (`log/*/*.final.md` and
   `log/*/*.run.json`) and an author's `solution/`, after taking out paths and
   account data. Not `home/`: it holds the CLI's databases, telemetry and
   installation ids.

Both runners also refuse to call a model without `--max-calls`, with
uncommitted changes under `dev-trio/` or `benchmarks/`, once `RUN_DIR` holds
that many attempts (reviews and authors together), and while another runner
is working in `RUN_DIR`.
