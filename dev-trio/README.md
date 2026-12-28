# dev-trio

Supports **Claude Code or Codex as PM**, using the same CLI adapters and run artifacts.

The original Claude host orchestrates a 3-vendor dev team: Claude (PM/Coder) + Antigravity (Researcher) + Codex (Reviewer). Live 3-pane tmux view; ad-hoc research and review skills; opt-in PM orchestration policy that installs into your workspace's `CLAUDE.md`.

Default model assignment:

| Pane | Role | CLI |
| :--- | :--- | :--- |
| Left | PM / Coder | Claude Code (this session) |
| Top-right | Researcher dashboard | renders the latest `researcher` run |
| Bottom-right | Reviewer dashboard | renders the latest `reviewer` run |

## Codex PM

Codex acts as PM/coder, Antigravity researches, and Claude Code reviews by
default. Existing `DEV_TRIO_*_MODEL` overrides and shared `models.json` role
bindings take precedence. Claude must be installed and authenticated;
subscription, API, and provider selection remain under Claude Code's own
configuration. There is no subscription-only or API-key restriction.

Install from a local checkout containing this support:

```bash
codex plugin marketplace add /absolute/path/to/agent-team-plugins
codex plugin add dev-trio@pandas-studio
```

Start a new Codex session and invoke `$dev-trio:research`, `$dev-trio:review`,
`$dev-trio:bootstrap`, or `$dev-trio:install-pm`. The last skill optionally
installs persistent PM instructions into the current workspace's `AGENTS.md`;
it does not change `CLAUDE.md`. Installation of the plugin alone writes neither
project policy file. Both hosts keep the `dev-trio` namespace.

The scripts can also be called directly **from the workspace being reviewed**:

```bash
DEV_TRIO_PM_HOST=codex /absolute/path/to/dev-trio/bin/dev-trio-doctor.sh
DEV_TRIO_PM_HOST=codex /absolute/path/to/dev-trio/bin/dev-trio-doctor.sh --research
DEV_TRIO_PM_HOST=codex /absolute/path/to/dev-trio/bin/ask-researcher.sh "research question" </dev/null
DEV_TRIO_PM_HOST=codex /absolute/path/to/dev-trio/bin/ask-reviewer.sh "review focus" </dev/null
python3 -I /absolute/path/to/dev-trio/bin/install-pm.py --host codex
```

`DEV_TRIO_PM_HOST` accepts `claude` (default) or `codex` and applies only to that
invocation; it never rewrites shared role bindings. Codex resolves scripts from
the loaded skill path instead of assuming automatic `bin/` PATH registration.
When piping research context, replace `</dev/null` with that input pipe.
`ask-researcher.sh` reads a stdin that is not a terminal to its end. When no byte
arrives for 60 seconds and the stdin is still open, it exits 2 without starting
the model or writing a log, also when a part had arrived.
`DEV_TRIO_STDIN_TIMEOUT` sets another number of seconds (at most 6 digits), and `0`
removes the limit. A writer that keeps sending is never cut off, and without a working
`python3` there is no limit. A closed stdin counts as no context.
Context is text: NUL bytes are dropped.

`ask-reviewer.sh` runs whichever model the **reviewer** role resolves to; the
filename names the role, not the CLI, and so do its logs (`reviewer-*.log`,
`latest-reviewer.final.md`; see [Logs](#logs)). RFC 0004 manifests remain
compatible with consumers. The run header, the run metadata and the dashboard
identify the actual model. `--no-memories` still requires an explicitly
selected Codex reviewer; it is rejected for Claude.

Claude's `auth status --json` must report `loggedIn: true` before a Claude
invocation from the Codex host. Inside Codex's workspace sandbox Keychain is
hidden, and a logged-in Claude then answers exactly like a logged-out one
(measured with codex-cli 0.157.0: `loggedIn: false`, rc 1, `CODEX_SANDBOX=seatbelt`).
So any failed check exits 2 before inference with what it saw, never a
"logged out" verdict:

```text
dev-trio: Claude login unverified in this environment (auth status: loggedIn=false, rc=1, CODEX_SANDBOX=seatbelt); no invocation started
```

`CODEX_SANDBOX` is printed as a hint, not used as proof. The Codex review skill
makes one host-approval attempt for that exact wrapper command and stops if it
is denied or still fails; only then does it ask you to check `claude auth
status` in your own terminal. The plugin does not modify credentials, widen
host permissions, or retry using a different provider. Explicit custom CLI adapters retain their own auth
behavior; a Claude adapter should use the `claude` model ID or `claude` binary
name if it needs the built-in login probe.

The four Codex skills preserve the explicit invocation policy. Persistent PM
routing is opt-in through `install-pm`; otherwise use the skills when requested.
Research/review do not require tmux. In the Codex app, bootstrap creates a
detached tmux layout outside tmux and prints an attach command for a terminal.

## Prerequisites

- macOS or Linux. On Windows, run Claude Code inside WSL and install the tools
  below there (`sudo apt install jq`, for example). The wrappers exit 2 in Git
  Bash, MSYS2 and Cygwin. Their log checks rely on POSIX modes, and in Git Bash
  and MSYS2 on a GitHub Windows runner (NTFS mounted `noacl`) `chmod` had no
  effect, so the checks could not tell a private log from a readable one.
  Cygwin was not tested and is refused as well.
- `tmux` for optional dashboards (research/review work without it)
- `claude` (Claude Code)
- `agy` (Antigravity CLI) authenticated
- `codex` (OpenAI Codex CLI) authenticated
- Python 3.9+ for the policy installer and development tests
- `jq` (1.6+) — required for the model registry and RFC 0004 run manifests
- `gh` (GitHub CLI) authenticated — only for `pr-context.sh`, which also needs
  `python3` for its git probes, and for the `gh` forms of `repo-fact.sh`. In a
  partial clone (`--filter=…`) `pr-context.sh` and the `log`, `show` and `file`
  forms of `repo-fact.sh` need Git 2.45.0 or newer; an ordinary clone works with
  older Git

Models and CLI binaries are configurable — see [Model configuration](#model-configuration). Quick binary overrides still work: `AGY_CLI` / `RESEARCHER_CLI` (researcher), `CODEX_CLI` / `REVIEWER_CLI` (reviewer).

Before the first research call, run `dev-trio-doctor.sh --research` from the
workspace (Codex users: use the absolute plugin path and host variable shown
above). This checks setup without authentication or model calls. Headless
research also requires permission for the tools used by the particular
question; installation and authentication alone do not prove that access.
See [Research troubleshooting](#research-troubleshooting).

## Model configuration

The Researcher and Reviewer roles resolve through the shared model registry (the [marketplace README](../README.md#shared-model-configuration) covers it in full). Defaults are `agy` (researcher) and `codex` (reviewer); Codex PM defaults the reviewer to Claude. No model binding configuration is needed for these defaults. Each CLI still needs its own installation, authentication and applicable headless tool permissions.

**Workspace-aware models (agy).** Headless agy is not told which directory it was started for, so left alone it guesses with `cd <repo> && git …` or `lsof -p $$ || pwd`, which no simple `command(...)` allow-rule matches. The built-in `agy` model therefore defines `workspace_args` (`--add-dir {cwd}`) and `log_args` (`--log-file {cli_log}`), and both wrappers, for any model that defines `workspace_args`:
- pass the repository root (`git rev-parse --show-toplevel`, else the working directory) as `--add-dir`;
- when the repository's Git metadata is outside the root (a linked worktree from `git worktree add`, whose `.git` is a file naming `<common>/worktrees/<name>`; a `--separate-git-dir` checkout; a submodule), tell agy not to run git and to use the snapshot and its file viewer instead, and raise the default snapshot ceiling to 256 KiB (an explicit `DEV_TRIO_SNAPSHOT_MAX_BYTES` still wins). With agy's terminal sandbox on, every git command there fails with `fatal: not a git repository: (null)`, so a truncated snapshot's "run `git diff` for the rest" could not be followed (agy 1.5.9). Adding the metadata directory as a second `--add-dir` was measured and rejected: agy can write through it, and agy runs shell commands by default in the lexicographically smallest workspace directory, so a worktree whose path sorts after `<main>/.git` ran `git log` against the main checkout's HEAD. The manifest records the directory as `kind=workspace-git-outside`;
- add an `# Execution environment` section to the prompt naming the root and the working directory, asking for one simple read-only command per tool call — no `cd`, `&&`, `||`, `;`, pipes or redirections — and saying that a file read outside the workspace is denied and ends the run as well, so only paths under the root that the prompt, a git command or a listing has shown are to be read;
- inject a bounded `<workspace_snapshot>` into the prompt for default working tree reviews or explicit git revision ranges (`A..B` or `A...B`), precomputing status, diffs, and untracked files within `DEV_TRIO_SNAPSHOT_MAX_BYTES` (default 64 KiB; 256 KiB when Git metadata is outside the root, see above) and `DEV_TRIO_GIT_TIMEOUT` (default 10.0s per Git call). `DEV_TRIO_SNAPSHOT_TIMEOUT` (default 30 s) bounds the whole snapshot, from the repository-root lookup through the last untracked file: once it has passed, no further Git call or workspace file read starts, the call in flight is cut off within about a second, and nothing is injected. It covers Git and workspace reads only, not local work such as reading the model registry, and it cannot interrupt a read the kernel never returns from (a hung NFS hard mount, for example). Custom workspace-aware models that take prompts on argv are also capped by `REGISTRY_ARGV_MAX_BYTES`. A deleted or type-changed tracked file never shows its old content, which may now be an ignored file's; the snapshot says so and the other diffs and untracked files stay in. When working-tree status contains a sensitive path (`.env*`, `*.pem`, SSH keys, `secrets.json`, `*.tfvars*`, etc.), when a sensitive or log path is deleted or type-changed, or when anything is deleted or type-changed before the first commit, the snapshot retains status but omits all diff and untracked contents; a range snapshot omits its diff content when a sensitive path changed. This covers moves from tracked files into ignored sensitive files, and moves of a sensitive or log file into an ordinary path. Content that leaves no deletion or type change of a sensitive path behind cannot be detected from Git status: a copy (from a tracked, ignored or untracked file), a move whose source path is written again, or committed content moved or copied into an ignored file while its tracked path is written again. The removed lines of a modified file are its committed content, which the reviewer can also read with `git show`, and are shown. An unrelated deletion elsewhere in the tree does not change any of this. The omission notice asks the reviewer to inspect directly. The built-in agy model receives the complete prompt on stdin; set `DEV_TRIO_SNAPSHOT_MAX_BYTES=0` to omit the snapshot entirely;
- record whether the snapshot went in. The manifest keeps `kind=workspace-snapshot` for an injected snapshot and adds `kind=workspace-snapshot-skipped` with the reason otherwise; run.json gets `workspace-snapshot-status` as `ok:<working-tree|range>` or `skipped:<reason>`. The reasons are `disabled` (the opt-out, checked before any snapshot probe), `focus` (a free-form focus or more than one range; spellings that resolve to the same ordered pair of commits, such as full and abbreviated SHAs or a ref name, are one range, while `A..B` and `A...B` are two, and the snapshot diffs the commits verified when the range was accepted, not the spelling: `A..B` as `<a>..<b>` and `A...B` as `<merge-base>..<b>`, resolved once, so a ref that moves during the snapshot cannot change what is screened or shown; the heading adds the range as the focus first wrote it when that differs from the pin; at most four candidates are probed, and only a repeat of an already accepted spelling is free, so a spelling that failed verification costs a probe each time it recurs and a fifth candidate gives `focus` without being probed), `root` (the repository root could not be verified), `timeout` (a Git call hit `DEV_TRIO_GIT_TIMEOUT`, or the snapshot ran past `DEV_TRIO_SNAPSHOT_TIMEOUT`), `git-failed` (a range endpoint or merge-base probe failed, including a three-dot range with no merge base), `budget`, `oversize`, `empty`, and `helper-<unsupported|not-worktree|git-failed|parse-failed|failed>`. A timed-out or failed Git call drops the whole snapshot, never a partial one. Every reason except `disabled` and `focus` also prints one `[ask-reviewer] workspace snapshot skipped: <reason>` line on stderr, without paths or content. A range snapshot adds its own inspection rule: it covers only `git diff <pin>`, `git log <pin>` / `git show <commit>` cover the commits behind it and a rerun uses the pin, not the focus's ref names, and the working-tree `git status` step applies only when the focus asks about the working tree;
- pin agy's own per-run log to `<agy home>/log/cli-dev-trio-<review|research>-<TS>.log`, where agy keeps its other logs (it accumulates the same way). The wrapper creates that file itself (mode 0600, never an existing file) and passes it only if that worked: agy given a log path it cannot create writes its whole log, including your allow list, to stderr. The wrappers read the conversation id from it and never copy it. When agy's log directory cannot take that file (a host sandbox that blocks agy home, #193), the wrapper makes a new private directory under `$TMPDIR` (`/tmp` if unset), checked like a log directory (caller-owned, no group/other write, trusted ancestors, no foreign ACL entry), pins the log there, prints `could not create agy's per-run log …` on stderr and adds `=== AGY LOG: private temporary fallback ===` to the transcript header. It removes that directory when the run ends. A run killed with SIGKILL leaves it behind, still private. If that directory cannot be made either, agy gets no `--log-file`, as before. See the [full-volume measurement](docs/agy-open-log-write-failure-149.md) for the later write-failure case.

`<agy home>` is `$DEV_TRIO_AGY_HOME`, default `~/.gemini/antigravity-cli`. A models-config entry that redefines `agy` without these fields turns all of this off; any model that defines `workspace_args` is treated as agy-compatible and gets the same note and diagnosis (the diagnosis only fires on agy's own no-output notice). The registry applies the fields only when a caller passes `REGISTRY_WORKSPACE` / `REGISTRY_CLI_LOG`; debate-conductor does not.

**Prompts on stdin (agy, claude, codex).** The built-in `agy`, `claude`, `claude-write`, `codex` and `codex-no-memories` models take the prompt on stdin (`"prompt_via": "stdin"`): `agy --input-format text --output-format text`, `claude -p` and `codex exec … -` get no prompt argument. This keeps research context and workspace snapshots out of process arguments and avoids the Linux single-argument limit. Agy documents stdin input in its [headless flag reference](https://antigravity.google/docs/cli/headless/). See the [marketplace README](../README.md#shared-model-configuration).

If `REVIEWER_CLI`, `RESEARCHER_CLI` or `CODEX_CLI` / `CLAUDE_CLI` points at your own wrapper, it must now pass its stdin on to the CLI. `exec codex "$@"` already does. A wrapper that read the prompt from its last argument (`"${@: -1}"`, `$2`) gets `-` or nothing there and has to read stdin instead.

| Role | Default | Pick a different model | Override its binary |
| :--- | :--- | :--- | :--- |
| `dev-trio.researcher` | `agy` | `--model <id>` or `-m <id>` (one call), `DEV_TRIO_RESEARCHER_MODEL` env, or `agent-team-models set-role dev-trio.researcher <model>` | `RESEARCHER_CLI` (any model) · `AGY_CLI` (the `agy` model) |
| `dev-trio.reviewer` | Claude PM: `codex`; Codex PM: `claude` | `--model <id>` or `-m <id>` (one call), `DEV_TRIO_REVIEWER_MODEL` env, or `agent-team-models set-role dev-trio.reviewer <model>` | `REVIEWER_CLI` (any model) · `CODEX_CLI` (the `codex` model) |

Precedence is `--model` > the env var > the role binding > the default. `-m` is its short form. `--model` takes any id from `agent-team-models list`; an unknown id exits 2 before any CLI runs. It works the same through the skills: `/dev-trio:review --model agy "focus"`, `/dev-trio:research --model codex what changed in X?` (for research, only leading `--model`/`-m` options count; in a review focus, put text that mentions `-m` after `--`). One difference: `/dev-trio:review` also accepts several ids — a comma list (`-m agy,mymodel`), a repeated `-m`, or `agy`/`claude`/`codex` written after the value (`-m agy codex`) — and dispatches one wrapper call per id, while the wrapper itself takes one model per call and keeps the last `--model` it is given.

```bash
ask-reviewer.sh --model agy "second opinion on the parser"   # this call only
agent-team-models preset add kimi-code
agent-team-models set-role dev-trio.reviewer kimi-code   # reviews now run through Kimi Code
agent-team-models doctor                                  # verify binding + binary
```

The reviewer's final structured review is written to `<TS>.final.md` natively when the model supports it (codex's `--output-last-message`), and otherwise synthesised from the streamed transcript — so `/dev-trio:review` verdict parsing works regardless of which model fills the role.

**Review results.** Each invocation writes an atomic `reviewer-<TS>-<PID>.review.json` beside its unchanged `.final.md` and raw `.log`. The wrapper prints all three exact paths. The dashboard and review skill consume this result; the standalone manifest stores its normalized verdict and a hashed `review-result` input reference. Use the reported paths for automation: `latest` links can move during another invocation.

The result contains `schema_version: 1`, `profile`, `status`, `invocation_rc`, `exit_code`, `error`, `verdict`, `verdict_line`, and `findings` (`blocker`, `major`, `minor` arrays). Missing findings sections are `null` (unknown); empty sections are empty arrays. A successful review accepts one unfenced `## Verdict` immediately followed by `TOKEN — reason`, `TOKEN. reason` or `TOKEN: reason`, with `TOKEN` in `SHIP`, `NEEDS-FIX`, `DISCUSS`. Duplicate headings, unclosed/unsupported code fences, missing/empty native finals, and unknown verdicts fail parsing. Raw logs and earlier runs never supply a fallback verdict.

A parsed review exits **0**, including `NEEDS-FIX` or `DISCUSS`; inspect `verdict` to decide the next action. A parse failure after a successful invocation exits **3** (`status: "parse-failed"`). An invocation failure preserves its original nonzero exit code (`status: "invocation-failed"`). A headless agy run that auto-denied a tool and produced no review also exits **3**, with `status: "permission-denied"`, the targets agy recorded as denied in `denied` (`<kind>(<target>)`, e.g. `command(git rev-parse --show-toplevel)`, the shape of the rule it would take; agy 1.2.9 ignores `unsandboxed(...)` rules, see step 3 below; empty when agy recorded none) and agy's `conversation_ids`; see [Resolve a confirmed agy permission denial](#resolve-a-confirmed-agy-permission-denial). All failure statuses leave `verdict: null`. `error` explains the failure. The reviewer requests `- None.` for empty sections in every language; the parser also accepts `- none` (case-insensitive, optional period) and Korean `- 없음` / `- 없음.`, allowing trailing ASCII whitespace on these markers. Other short bullets remain findings, with their text and whitespace preserved. The final is read as bytes, so how it parses does not depend on the caller's locale: only ASCII whitespace is whitespace, and a byte that is not UTF-8 is not a read error (a finding that carries one is published with U+FFFD in its place, and the final keeps the byte).

A reviewer or researcher CLI that is not installed stops the wrapper with exit **2** before any log, result or receipt is written: stderr names the executable and model (`dev-trio: CLI not found: codex (model=codex)`) and, for a review, says what to do next. What is looked for is the executable the registry resolves for the model: for a model of your own whose `command` is a launcher such as `env` or `stdbuf`, that is the launcher, and a CLI missing behind it is still an ordinary invocation failure, with a log. A model whose command cannot be worked out stops the same way with exit **3** and the registry's reason. **Upgrading (0.8.110):** under a Claude Code PM a missing CLI, and a valid model definition whose command could not be worked out, used to go on to the dispatch, so a review left a log and an `invocation-failed` result that said only `reviewer invocation failed`, and a research call left a log; now neither wrapper writes anything, as was already the case under a Codex PM. A caller that looked for a `.review.json`, or for what the wrapper writes into its receipt file, after such a failure finds neither; the reason is on the wrapper's stderr, so a caller that discards stderr has only the exit code.

An empty marker and finding bullets in the same severity are contradictory, in either order and even across repeated headings. This fails parsing with an error naming the severity; the verdict and all finding arrays become `null`, and the dashboard reports the failure without counts. Put resolved-finding explanations and positive evidence under `## What I checked`, outside the Findings sections. The final Markdown is preserved unchanged. A `SHIP` verdict alone never clears finding arrays.

The structured findings format uses `- ` bullets at column 0. A list item indented 1–3 spaces directly under a finding (with any marker) is detail of that finding and is joined onto its line, separated by a space, so the count does not grow; this was the only shape left failing Claude reviews after the colon fix (3 of 131), and replaying 413 local finals changed only those parse failures. Other list items with text, including `None.` empty markers, fail parsing if indented 1–3 spaces or written with `*`, `+`, numbered markers (`1.` / `1)`), or a tab instead of the space after `-`: an indented item with no finding above it, or under an empty marker, would otherwise be dropped or counted. This avoids silently dropping findings or counting nested details as separate findings. List items containing only whitespace are ignored. Quoted, fenced, and four-space/tab-indented code examples remain excluded. Other prose is not parsed as findings; this is a structured review format, not a general Markdown parser.

Bullets indented four or more spaces or a leading tab are treated as code and contribute no findings; an otherwise-empty, present severity section therefore reports **0**, not unknown. Numbered-list syntax also includes sentences such as `2024. The year was …` inside a findings section; put that contextual prose under `## What I checked` instead.

**Loop callers.** ralph-trio and spec-trio reserve a fresh absolute receipt file for each review and re-review, and pass it as `DEV_TRIO_REVIEW_RECEIPT`. The wrapper atomically writes `{schema_version: 1, result_path, final_path}` after publishing its result. Callers load that result with the shared reader, bind its exit code to the actual wrapper exit code, and link it into their parent manifest. Receipts are retained beside the logs as per-dispatch audit artifacts. They use the exact final only for supporting text and research requests. Missing receipts or failed reviews never fall back to `latest` links or a second Markdown verdict parser.

A result/receipt I/O failure prints a diagnostic and completes the log with a nonzero rc: **2** after model success, or the original nonzero invocation rc. No successful result is retained. An invocation that itself exits **3** is distinguished from a parse failure by the result's `status`, when a result is available.

`DEV_TRIO_REVIEW_PROFILE=spec` explicitly adds `OUT-OF-SCOPE` to the vocabulary. The spec-trio driver sets this profile; update spec-trio alongside dev-trio when using the two plugins together. Other role overrides must follow the selected profile's output contract. Nested dispatches still leave verdict ownership to the parent manifest.

**Independence.** The defaults keep the reviewer on another CLI than the PM host: under a Claude PM the reviewer is `codex`, under a Codex PM it is `claude`. `--model`, `DEV_TRIO_REVIEWER_MODEL` and a role binding all win over the default, so every review run records whether its reviewer's CLI is another one than the declared PM host. Its `run.json` and its `--summary` document carry:

```json
"independence": {"basis": "pm-host", "model_family": "codex", "independent": true}
```

- `model_family` is the last path component of the reviewer model's `command` in the models config, lower-cased (A–Z only), without one trailing `.exe`. `codex`, `codex-plan`, `codex-write` and `codex-no-memories` are all `codex`; `claude` and `claude-write` are `claude`. It is `null` when the definition has no `command` (an `env_command` alone) or the command leaves no program name (`codex/`).
- `independent` is `true` when that family differs from the PM host, `false` when it is the PM host's own CLI (`ask-reviewer.sh -m claude` under a Claude PM), and `null` when the family is.
- Nothing is refused. A same-CLI review runs as before and is recorded as one. `dev-trio-doctor.sh` warns when the reviewer role resolves to the PM host's own CLI, and when it cannot tell.
- It is worked out once per run, before the log directory is made, from a definition the wrapper checked itself. If this step fails, the run ends with rc 3 before the wrapper creates a log directory or any run artifact; a definition that was already unreadable earlier in the run ends it with that earlier check's own code.

What it does not say:

1. It compares CLI programs, not language models. Which model a CLI runs is that CLI's own setting: an agy configured to use another vendor's model is still `agy`.
2. `REVIEWER_CLI`, `CODEX_CLI`, `CLAUDE_CLI` and `AGY_CLI` change the executable, not the family. The family is what the definition declares.
3. A model of your own whose `command` is a wrapper or a launcher (`npx`, `env`) for the PM's CLI counts as another family.
4. The basis is the PM host. In a review that `ralph-trio.sh` or `spec-trio.sh` starts, the code was written by the coder role's model, which can be bound to another CLI than the PM host. For a pull request someone else wrote, it says nothing about the author.
5. The PM host is the value of `DEV_TRIO_PM_HOST` (default `claude`): declared by the caller, not detected. The Antigravity plugin manifest loads the Codex skills, which declare `codex`, so `-m agy` under an Antigravity PM is recorded as independent.
6. It describes the definition as the wrapper read it. The launch reads the definition again (#335), so a models config edited in between can start another CLI than the one recorded.
7. `run.json` is written best effort and is not authenticated (see [Logs](#logs)): a run can finish without one, and a process of the same user can rewrite it. A missing `independence` member means "not recorded" (an older wrapper, a research run), which is not the same as `null`. The fixed `summary-unavailable` document and review-ledger records do not carry it; `*.review.json`, the receipt and the manifest never do.

**Reviewing without Codex memories.** With Codex's memories feature enabled in `~/.codex/config.toml`, `codex exec` adds the memory summary from earlier Codex sessions to the review prompt. Pass `--no-memories` (`ask-reviewer.sh --no-memories "focus"` or `/dev-trio:review --no-memories ...`) to run the built-in `codex-no-memories` model instead, which adds `-c features.memories=false`. Setting `DEV_TRIO_REVIEWER_MODEL=codex-no-memories` selects the same model without the flag (and without the checks below). With the flag, `ask-reviewer.sh` exits with rc=2 before starting any CLI when the reviewer role resolves to a model other than `codex` / `codex-no-memories`, or when the models config defines its own `codex-no-memories`.

**Continuing a Codex review session.** `ask-reviewer.sh --model codex --resume-session UUID "focus"` runs `codex exec resume UUID …` instead of a fresh `codex exec`, so the reviewer answers with its earlier turns in memory. (`--model codex` matters under a Codex PM, where the reviewer defaults to Claude.) The prompt is the one a fresh round gets, and the exit codes, the `.final.md`, the `.review.json`, `--summary` and the shape of the run metadata are those of a fresh codex round; the run metadata and the manifest gain one input, described below. A fresh round stays the default: a reviewer that remembers its earlier findings checks them well and looks past what it did not see the first time.

- **The id is yours to supply.** It is the value after `session id: ` in the Codex header of the earlier run's log: the block Codex prints first, right under the wrapper's `=== RESPONSE ===` line, between two `--------` rules. Copy the UUID alone, and take it from that header, not from a later line that merely contains those words. The wrapper does not look a session up, remember one or lock one. It records the id it was given: a `=== RESUME SESSION: … ===` line in the log, and a `resume-session` input in the run metadata and the manifest.
- **Refused with rc=2 before any CLI starts:** a value that is not a UUID (8-4-4-4-12 hexadecimal digits); a reviewer that resolves to anything but the built-in `codex` or `codex-no-memories` model; a models config that defines its own model under that id; a call made under another wrapper (`MANIFEST_PARENT_TMP` set), where the manifest could not record the session.
- **Built-in definitions only.** Once those checks pass, the run asks the registry's built-in definitions alone, so a models config edited while it runs changes nothing about it: the command (`REVIEWER_CLI`, then `CODEX_CLI`, then `codex`), the arguments (the built-in ones with `resume UUID` after `exec`), and the native final capture all stay Codex's.
- **Refused by Codex, as an ordinary failed run:** an id Codex does not know (measured: rc 1, `no rollout found for thread id …`), and a session another process is writing (`already has an active writer`). Start a fresh round by leaving the option out.
- **One writer at a time.** Close an interactive view of the session before resuming it. Measured with codex-cli 0.171.0: after `/quit` in an interactive Codex that runs through the shared background server, the session stayed locked for 45–60 seconds; one opened with `codex resume --no-daemon UUID` was free at once.
- **Same checkout.** Measured: a session resumed from another directory runs in the caller's directory under the caller's sandbox policy, not the one it started with. Resume a session only from the checkout it reviewed.
- **`--no-memories`.** The resumed command carries `-c features.memories=false` as the fresh one does. What that switch does to a turn of a session that already exists has not been measured.
- **One call.** Use it on a single `ask-reviewer.sh` call. The `/dev-trio:review` skills do not take the option, and an id copied across several reviewers would reach models that refuse it or put two writers on one session.

**Arguments.** Both wrappers read their arguments before loading anything, so `ask-reviewer.sh --help` / `ask-researcher.sh --help` (or `-h`) print usage and exit 0 without starting a CLI or writing a log. A token shaped like an option — `-name` or `--name[=value]`, where the name is a letter followed by letters, digits, `_` or `-` — must be one the wrapper knows; anything else exits **2** before any CLI runs, so a typo such as `--no_memories` never becomes the review focus. Prose that starts with a dash (`"- item"`, `"-What is X?"`, a multi-line `NEED RESEARCH` body) is still the focus or question. A one-word focus or question shaped like an option (`-foo`) needs `--` in front of it: `ask-reviewer.sh -- "--help"`. A mistyped option with trailing whitespace (`"--hlep "`) is not option-shaped and is passed through as text. Each wrapper takes at most one focus/question; a second one, a `--with-*` flag without a path, or `ask-researcher.sh` with no question also exit 2.

## Upgrading to 0.7.0 — the wrappers were renamed

`ask-codex.sh` is now `ask-reviewer.sh` and `ask-agy.sh` is now
`ask-researcher.sh`: the names say the role, and the role picks the model. There
is **no compatibility shim** — the old names are gone.

Because ralph-trio and spec-trio resolve these by `command -v`, upgrade the
three plugins together (dev-trio 0.7.0, ralph-trio 0.4.0, spec-trio 0.2.0). A
mixed set fails the driver's dependency check as soon as a stage that needs the
missing wrapper is enabled — and only then: `--dry-run` skips both checks,
`--autoship` skips the reviewer check, `--no-research` skips the researcher one,
so a mixed set can instead fail later, at the call itself.

The PM policy is *copied* into each workspace's `CLAUDE.md`, so a source upgrade
does not reach it. In every workspace that has the block, re-run
`/dev-trio:install-pm` and start a fresh session, or the PM keeps dispatching the
removed command names.

Log channels are named by role too: the reviewer writes `reviewer-*.log` and
`latest-reviewer.*`, the researcher `researcher-*.log` and `latest-researcher.*`,
whichever model fills the role, and the dashboard is `dashboard.sh
reviewer|researcher`. Before this they were `codex-*` / `agy-*`, which named the
wrong CLI whenever another model ran. `CODEX_CLI`, `AGY_CLI` and the `codex` /
`agy` model ids keep their names: they name the vendor CLI, not the role.

**Since dev-trio 0.8.55 the old names are gone.** The wrappers no longer update
`latest-codex.*` / `latest-agy.*` (0.8.46–0.8.54 kept them as aliases). A
script or `tail -F` reading one of them must move to `latest-reviewer.*` /
`latest-researcher.*`: an old link that already exists is left in place and
keeps naming the last run published before the upgrade. `dashboard.sh` accepts
only `reviewer` and `researcher` (`codex` / `agy` exit 2 with the usage line),
and reads nothing the old names left — a directory holding only old links shows
"no runs yet" until the next run.

## Install in Claude Code

```
/plugin marketplace add pandas-studio/agent-team-plugins
/plugin install dev-trio@pandas-studio
```

Local development:

```
git clone git@github.com:pandas-studio/agent-team-plugins.git
claude --plugin-dir ./agent-team-plugins/dev-trio
```

## Use

1. From your workspace, inside tmux:
   ```bash
   tmux new-session -s mywork
   claude
   ```

2. In the Claude session, set up the 3-pane layout once:
   ```
   /dev-trio:bootstrap
   ```

3. (Recommended on first install) Install the PM orchestration policy into the workspace's `CLAUDE.md`:
   ```
   /dev-trio:install-pm
   ```
   This appends a marked block to `$PWD/CLAUDE.md` between `<!-- BEGIN dev-trio PM policy -->` / `<!-- END dev-trio PM policy -->`. Re-running upgrades in place; safe to run again after plugin updates. The block is a copy, so a plugin update does not reach it: after updating to 0.8.117, re-run it in each workspace and start a new session. Under Codex the block is in `AGENTS.md`: re-run `$dev-trio:install-pm` there the same way. A block from before 0.8.117 tells the PM to run the commands a reviewer wrote; one from before 0.8.65 reads the full transcript and resolves PRs by hand; one from before 0.8.66 also trusts a result without comparing its `exit_code` with the wrapper's exit status; one from before 0.8.68 also puts the focus and reviewer questions in double quotes, where the shell still runs `$(...)`.

4. Drive normally. The PM policy tells Claude when to dispatch:
   ```
   ask-researcher.sh -- 'What'\''s the recommended way to stream tokens with langchain-anthropic 0.3.x?'
   ask-reviewer.sh --summary -- 'review the new retry logic in src/agent.py — concurrency safety'
   ```
   `ask-researcher.sh` exits **5** when the researcher CLI exits 0 with nothing but ASCII whitespace on stdout (for example, headless agy after soft-denying a tool). It exits **6** when the answer cannot be checked: the temp file cannot be created (the CLI is not run), or the CLI exits 0 but `tee` or the check fails. Treat both as failed research, not as an empty answer.

   Or use the wrapping skills:
   ```
   /dev-trio:research <question>
   /dev-trio:review  [focus] [-m <id>[,<id>...]] [--with-research <file>] [--with-spec <file>] [--with-context <file>]
   ```

   Name several reviewers (`-m agy codex`, `-m agy,codex`) and the skill dispatches one `ask-reviewer.sh` call per reviewer in parallel, with the same focus and attachments, and reports the verdicts side by side. The wrapper itself still runs one model per call.

   When calling `ask-reviewer.sh` directly, a long focus can be passed as `--focus-file <file>` instead of an argument. That works where a host refuses a computed `"$(cat angles.txt)"` argument, and it needs no shell quoting. `/dev-trio:review` itself takes the focus as text.

   **Reviewers may run without network access** (Codex's sandbox disables it by default), so the PM supplies repository facts. For a PR, the PM resolves the base/head commits with `pr-context.sh` (below) and passes them as `--with-context <file>` with a `<merge-base>..<head>` range focus; a bare `"pr 55"` focus leaves a sandboxed reviewer unable to identify the commits. When a reviewer still needs a remote fact it returns a `## NEED CONTEXT` block of read-only commands; for a review whose parsed result is `ok` and whose exit status matches the result's `exit_code`, the PM fetches each fact with `repo-fact.sh` (below), writes the output to a new context file that starts with a copy of the old one, and re-reviews once with every original flag.

   `pr-context.sh` does that PR resolution in one call. It asks `gh` once, checks that the head and base commits are in this repository, takes their merge base, writes the context file and prints one JSON line with `context_file` and `focus`:

   ```bash
   pr-context.sh 55        # or '#55', or the PR's URL; --with-context FILE appends a file
   # {"pr_context_version":1,"number":55,…,"context_file":"/abs/…/pr-55-context-…","focus":"review <merge-base>..<head> (PR #55)"}
   ask-reviewer.sh --summary --with-context '<context_file>' -- '<focus>'   # values from the JSON, single-quoted
   ```

   It starts no review and never fetches: a head or base commit that is missing locally ends it with exit 4, what to fetch, and `(pr: 55, missing: head, rc=4)` as the last stderr line (`missing: base`, `missing: head base`). Head and base that share no history here end it with exit 4 and `missing: merge-base`, with nothing to fetch named. A usage error is exit 2 with the `--help` hint as the last line; any other failure it detects is exit 2 with `(pr: 55, failed: <reason>, rc=2)`. A signal, or a tool failing where no check expects it, ends it with that status and no marker. A readonly IFS is refused with exit 2 before any argument is read, also with no marker. Discard stdout whenever the exit status is not 0. A PR URL must name the repository `gh` selects in this directory. `gh` runs with no timeout of its own, so the caller's time limit bounds the call.

   `repo-fact.sh` fetches one fact a reviewer asked for. A `## NEED CONTEXT` line is model output, so the PM never runs it: it picks a form, such as `repo-fact.sh pr-checks 55` or `repo-fact.sh show <commit> <path>`, and passes only the values. The script checks them and runs one fixed `gh` or `git` command, whose output and exit status it passes on. A value it refuses ends with exit 2 and `(repo-fact: refused: <reason>)` as the last stderr line, and the PM asks you. That includes branch names, `HEAD~3` and `A...B`: only commit IDs are taken. `repo-fact.sh --help` lists every form.

## Research troubleshooting

### Before the first Codex research call

agy needs three host resources: a localhost listener, external network access,
and writes under `~/.gemini/antigravity-cli`. The Codex research skill treats
all three as required. [Measured](docs/research-host-acceptance.md#2-live-wrapper-runs-real-agy-no-codex-session)
with agy 1.2.12 and 1.2.13 under `codex sandbox`, whose network grant allows
the listener and outbound access together:

- Without that grant agy stops at `bind 127.0.0.1:0` before it answers.
- With it but with the home writes blocked, agy answers. Before 0.8.34 the
  wrapper could not pin agy's log there, so agy's log, including its permission
  allow list, landed in the wrapper's transcript. It now uses a private
  temporary log instead (see the pinned-log bullet under Model configuration).

From the code path, not exercised: such a run cannot name a headless denial,
because agy's `brain/` record is missing.

The skill uses the host's supplied execution policy and known session
restrictions:

| Host state | Action before dispatch |
| --- | --- |
| Required resources already permitted | Use normal execution, honoring existing grants. |
| A required resource is known blocked; approval available | Request normal host approval for that wrapper invocation before starting it. |
| A required resource is blocked; approval unavailable or refused | Stop without starting research. |
| Restrictions unknown | State the uncertainty and follow host policy; do not use research as a probe. |

Approval says the listener and network access are needed to answer and the
home writes for agy's records and for naming a denial; the plugin does not
change host policy or request blanket persistent grants.
Other researchers/custom adapters retain their own execution requirements.
Host approval does not grant agy's internal `read_url`, command or MCP permissions.
An unexpected failure still needs its own diagnostic; `rc=1` alone is not proof
of a host restriction. The skill follows the host permission policy and does
not silently retry, switch models, or reuse a failed answer.

### After a failed call: read-only setup checks

The [host acceptance scenarios](docs/research-host-acceptance.md) separate
model-free regression coverage from actual host/model behavior verification.

If research fails, the wrapper prints the selected model, exit code, exact run
log (when the run got as far as creating one) and a read-only doctor command.
After a failed Claude login check it prints how to rerun with host approval
instead, and when stdin went silent or could not be read, only what to change about it. Both research skills run that check and explain recovery. Preserve any per-call model, registry and CLI overrides when
running the printed command yourself. The plugin does not change vendor
settings or retry the question automatically.

```bash
DEV_TRIO_PM_HOST=codex "/absolute/path/to/dev-trio/bin/dev-trio-doctor.sh" --research
```

Use `DEV_TRIO_PM_HOST=claude` for Claude Code. `--research` checks only the
selected researcher: it does not require the reviewer, start tmux, call a model,
run an authentication subprocess, create run artifacts, or write settings.
It reports an available CLI version for unmodified built-ins. Custom adapters
and binary overrides are not executed for probing because they may interpret
`--version` as a prompt; their settings and authentication remain unverified.
Missing executables or invalid/unreadable configuration fail the check (exit
1). Missing agy settings and unavailable version information produce warnings.
Once the shell checks reach the Python diagnostic, the final summary separates
three outcomes. Earlier failures, such as a missing Python interpreter or failed
model/command resolution, exit without this summary:

```text
[PASS] Installation/config checks passed (see warnings/skipped checks above).
[NOT_CHECKED] Host execution: selected CLI startup under the current host policy.
[NOT_CHECKED] Research permissions: effective tool grants and actual research access.
```

The first row reports `[FAIL] Installation/config checks failed (...)` when
those checks fail. The host row refers to the selected CLI's own requirements;
agy's home writes and localhost listener are not assumed for custom adapters.
Existing exit semantics are preserved: `NOT_CHECKED` does not change the exit
code, and exit 0 is not proof of execution readiness. Configured rule counts/modes
above the summary describe only the inspected file; neither presence nor absence
proves effective grants. No startup write/bind/network probe is performed. The
original doctor without arguments retains its broader checks.

Read the `.run.json` and `.log` belonging to the failed invocation, not a
`latest` link. Question/context sections can quote errors; use only actual CLI
diagnostics to identify the cause. If startup failed before creating a log,
read the wrapper's stderr.

| Evidence from this invocation | Recovery |
| --- | --- |
| Authentication required or login failure | Open the selected CLI in a terminal and complete its normal authentication flow. |
| Host sandbox blocks CLI startup, networking or Keychain | Use the PM host's normal permission flow. This is separate from the child CLI's tool permissions. |
| agy explicitly reports a headless tool permission denial | The wrapper prints `agy denied: <kind>(<target>)` when agy recorded the target (review: `status: "permission-denied"`). Review that one rule in agy's `/permissions`. |
| CLI exited 0 without an answer; wrapper returns 5 | Inspect the diagnostic. Headless denial is one possible cause, not a conclusion from the code alone. |
| Answer could not be captured/inspected; wrapper returns 6 | Check the reported file, temporary-directory or write error. Do not grant tool permissions to fix a capture failure. |
| Other failure, or no explanatory diagnostic | Keep the cause unknown and inspect the selected CLI's own diagnostics. Nonzero CLI codes, including 5 and 6, are preserved. |

### Resolve a confirmed agy permission denial

Headless agy cannot display an approval prompt. It can soft-deny a tool, emit
a notice on stderr and still exit 0. dev-trio rejects an empty answer from that
run. See the [official headless guide](https://www.antigravity.google/docs/cli/headless/).

1. Identify the action and target. The wrappers read it from agy's own record
   of this run (`<agy home>/brain/<conversation>/.system_generated/logs/transcript_full.jsonl`)
   and print `agy denied: <kind>(<target>)` plus `agy conversation: <id>`; the
   review result carries the same in `denied` and `conversation_ids`. They only
   do so when this run printed agy's headless no-output notice, never from code
   5 or an empty answer alone. If the target is reported as unknown — agy
   recorded none, the record was not written yet, or agy could not write its
   `brain/` record (likely when the wrapper also printed `could not create
   agy's per-run log`, as under a host sandbox) — open
   interactive agy from the same
   workspace and reproduce the original question/context to see the permission
   request. This is another model call and may repeat external actions; inspect
   the request before deciding whether to grant it. Do not infer a broad permission
   from code 5 or from the last command mentioned in the question.
2. Use agy's `/permissions` or edit `~/.gemini/antigravity-cli/settings.json`
   yourself. Under `permissions.allow`, review only the required
   `command(<target>)`, `read_url(<domain>)`, or `mcp(<server/tool>)` rule.
   If a denied `command(git ...)` entry contains backticks (`` ` ``), `$()`,
   pipes, or other shell operators (including backticks or `$` inside double
   quotes `"..."`), agy's safety monitor (`unquoted_shell_operators`) refused
   to match a `command(git ...)` prefix rule rather than lacking the base git
   permission — do not add a one-off rule for that quoted command; re-run with
   plain git arguments and built-in file reads instead.
   A `read_file(<path>)` target is a file read, not a missing command rule.
   Before adding anything, check whether the path is inside the workspace (the
   `--add-dir` root) and whether it exists. In the 7 such denials recorded
   through 2026-11-16 (agy 1.5.9), every path was outside the workspace and 3
   did not exist. A permission cannot make a missing file exist, so for a path
   the model made up, re-run or narrow the focus. Hand a real file the task
   needs to the reviewer with `--with-spec`, `--with-context` or
   `--with-research` and to the researcher on stdin, or run from the repository
   that holds it. Whether a `read_file(...)` allow rule lifts this denial in
   headless mode has not been measured.
   These are placeholders, not a permission bundle to copy wholesale. A Python
   query does not require allowing every Python command, and a documentation
   page does not require allowing all websites. Existing `ask`/`deny` rules may
   take precedence. See [official permission rules](https://www.antigravity.google/docs/permissions?tab=cli).
3. If agy warns that `unsandboxed(...)` rules are ignored, follow the guidance
   for that installed CLI. The doctor only flags their presence: support varies
   by version/platform, so neither it nor plugin installation migrates them.
4. Re-run `dev-trio-doctor.sh --research`, then explicitly request the failed
   run again with its original inputs — the question and stdin context for
   research, the focus and every `--with-*` file for a review. This is a new
   run and may repeat external calls; it is not automatic resumption. A
   different needed tool may require another permission decision.

Do not enable blanket permission bypass as the default fix. Successful recovery
requires exit 0 **and** a nonempty final answer that addresses the question with
appropriate sources. Pass that new `.final.md` to follow-up work; a failed run,
its diagnostics, or an older successful answer cannot replace it. Static and
stub checks are not evidence of a successful live research call.

## Skills

| Skill | What it does |
| :--- | :--- |
| `/dev-trio:bootstrap` | Optional, one-time per session: splits the current tmux pane into 3 and starts the researcher/reviewer dashboards. |
| `/dev-trio:research <question>` | One-shot Antigravity lookup. Streaming output lands in the top-right pane; chat-side surfaces the lead + cited URLs. |
| `/dev-trio:review [focus] [-m <id>[,<id>...]] [--with-research <file>] [--with-spec <file>] [--with-context <file>]` | One-shot Codex review (default = git-uncommitted scope); several `-m` ids run one review each, in parallel. A `pr N` or PR URL focus is resolved with `pr-context.sh` first; every review runs with `--summary`. Chat-side surfaces verdict (`SHIP / NEEDS-FIX / DISCUSS`) + Blocker/Major counts. Handles `## NEED RESEARCH` (via Antigravity) and `## NEED CONTEXT` (via `repo-fact.sh`) blocks. |
| `/dev-trio:install-pm` | Writes/upgrades the PM orchestration policy in the workspace's `CLAUDE.md` (idempotent, marker-guarded). |

Claude skills carry `disable-model-invocation: true`; Codex skills use
`policy.allow_implicit_invocation: false` in `agents/openai.yaml`. Invoke the
host-specific skills explicitly. Custom manifest paths avoid loading both
variants through the default `skills/` discovery path.

## Logs

Per-team log namespace. Each invocation writes to:

```
$PWD/.dev-trio/log/<team>/
├── .gitignore                         # one line: *
├── researcher-<TS>-<PID>.log          # raw researcher output + framing
├── researcher-<TS>-<PID>.final.md     # the answer alone
├── reviewer-<TS>-<PID>.log            # raw reviewer output + framing
├── reviewer-<TS>-<PID>.final.md       # unchanged final response
├── reviewer-<TS>-<PID>.review.json    # common parsed review result
├── <name>-<TS>-<PID>.run.json         # per-invocation run metadata (dashboard)
├── latest-researcher.log              # symlink to most recent researcher run
├── latest-researcher.final.md         # symlink to its answer
├── latest-reviewer.log                # symlink to most recent reviewer run
├── latest-reviewer.final.md           # symlink to its final response
└── <name>-<TS>-<PID>.manifest.json    # RFC 0004 typed run manifest
```

The `.gitignore` keeps the directory out of `git add -A`, and out of the next
review, which reads every untracked file. The wrappers and `pr-context.sh` write
it when they **create** the team directory, also under `DEV_TRIO_LOG_DIR`. A team
directory that was there before, such as one made before 0.8.107, is left alone,
because it could hold files of yours that `*` would hide from Git: add
`.dev-trio/log/` to your ignore rules, or put the one-line file there yourself.
Files that Git already tracks stay tracked. If the file cannot be written, that
run prints a warning and goes on; later runs do not try again, so add the rule
yourself.

The channel is the role, never the model: a reviewer run on agy still writes
`reviewer-*`, and its run metadata records `model: "agy"`. Directories written
before the role names hold `codex-*` / `agy-*` files and `latest-codex.*` /
`latest-agy.*` links; nothing renames or removes them, and nothing reads them
any more (see the upgrade note above). Each link is replaced atomically on its
own, before the model runs, so it names the run that published it last — under
concurrent runs not necessarily the one that started or finished last — and its
target may not exist yet. Whether that run finished is recorded in its
`run.json`, not by the link. Automation should use the paths the wrapper prints,
never a link. A directory, or a link to one, that is at a `latest-*` name or at
the run's staging name `.latest-<channel>-<TS>-<PID>` when the run checks it
ends the run before the model call, and nothing is moved into or out of it. One
put there while the run publishes is not guaranteed to be refused.

New raw researcher and reviewer logs, and new RFC 0004 manifests in dev-trio,
ralph-trio, and spec-trio, are created with mode `0600`. Existing artifacts are
not changed. Manifest updates use private temporary files in the same directory
and are published only after the complete JSON has been written.

**Run metadata.** Every invocation that gets as far as its log publishes
`<stem>.run.json` (`lib/runstate.sh`) atomically beside it, best effort: one
that cannot be written is reported on stderr (`run metadata unavailable`) and
the run goes on without it. A setup failure before the log (an unknown model, a
CLI that fails its check, a capture mode that cannot be read) leaves neither.
It records `channel` (`researcher`/`reviewer` — the log stream,
never a model; metadata written before the role names says `agy`/`codex` and the
dashboard reports it as unreadable), `role`, the resolved `model`, `team`, `started_at`, `pid`, `pm_host`,
`nested`, the absolute artifact paths, `final_source` (`native` or `stdout`:
the capture mode the run decided before it started, the same decision it then
launches with, never a separate read of the models config), and the `inputs`
the wrapper was given. A review also records `independence`: whether the
reviewer's CLI is another one than the PM host (see
[Independence](#model-configuration)).
A research stdin context is recorded there only as its `bytes` and `sha256`,
so a large context cannot push the file past the dashboard's size bound; the
manifest keeps its full text.
A second atomic rewrite of the same file adds `completion`
(`ended_at`, `exit_code`, `verdict`, `reason`, `timing`) when the run ends — including on
an abort, published from the wrapper's EXIT trap, so an interrupted run does not
read as live forever. Unlike the RFC 0004 manifest, this file exists while the
run is live and is written for nested dispatches too.

`completion.timing` splits the run in whole seconds: `pre_model_s` from the
wrapper's first line to the model call (argument parsing, the workspace
snapshot, building the prompt), `model_s` inside the wrapper's one registry
call (up to and including sampling the transcript's end, just after it
returns), and
`post_model_s` from there to just before the completion is written (parsing
the answer and publishing the result). `started_at` falls
inside `pre_model_s`: it is stamped once the prompt is built, so the setup
before that is in `pre_model_s` and not after `started_at`. For research,
`model_s` also covers capturing and checking the answer. A value is `null` when
the run never got that far: all three when the run ends before the start mark
(taken just before the model call), `post_model_s` when it ends after the start
mark but before the call returns. A run stopped between the start mark and the
launch therefore records a `model_s` near 0 for a call that never ran. The
clock is `date +%s`, a wall clock: a step of the system clock during a run
shifts the values, and one that would be negative is `null`. Each value needs
its own two readings and is `null` when either failed, so one failed reading
costs only the values that use it. Run metadata written before this field
existed has no `timing` key.
Research completion reasons are `ok` for exit 0, `failed` for a nonzero return,
and `aborted` for the EXIT-trap backstop. `failed` records the outcome, not a
diagnosis of permission denial.

Both wrappers append a final `=== END (rc=...) ===` log marker on a best-effort
basis. If that append fails, they warn on stderr and preserve the resolved
exit code and completion metadata; a published review keeps its verdict.
Required result, receipt and manifest publication failures still fail the run.
The dashboard uses `.run.json` for completion, so a missing END marker does not
leave a completed run looking live. Legacy logs without run metadata continue
to show completion as unavailable. This policy covers the final append;
logging failures during model execution retain their existing behavior.

Without END, a reader of the raw log cannot tell the answer from late output of
a descendant of the model CLI. The log is diagnostic text; use the invocation's
final/result artifacts for the authoritative review.

This final-append policy is specific to dev-trio. The
[debate-conductor role wrappers](../debate-conductor/README.md#logs) treat a
failed END append as a logging failure: a successful model run becomes rc=6,
while an already nonzero model exit code is preserved.

**Reviewer transcript.** The reviewer CLI writes straight into
`reviewer-<TS>-<PID>.log` on a descriptor, which `tail -F` follows as the review is
produced. The dashboard does not read it — it renders from the run's `*.run.json`
(above), so what it shows is the run's status and verdict, not the console text.
`ask-reviewer.sh` replays the transcript on its own stdout once, after the review
is published.

Nothing is piped: a pipeline only ends when every process holding its write end
closes it, so a CLI that left a background descendant holding either stream used
to hold the wrapper open long after the review existed. The wrapper samples the
transcript's length when the CLI returns, and both the replay and the
synthesized final read that frozen range — so a descendant that outlives its
parent no longer decides when the wrapper finishes, and what it writes past the
sampled length reaches the log but neither artifact. The cost is that the
wrapper's own stdout is no longer live.

An **interrupted** run (`ask-reviewer.sh` itself receives `SIGINT`, `SIGTERM` or
`SIGHUP` while the CLI is running, and did not start with that signal ignored)
publishes no
review — a result parsed from a partial transcript would be worse than none —
and puts nothing on stdout. It prints `(log: …, final: …, rc=…)` on stderr and
exits on the signal's own status (130 for `SIGINT`, 143 for `SIGTERM`, 129 for
`SIGHUP`), with the run's `*.run.json` recording
`reason: aborted`. A caller can take the log path out of that line and find the
partial transcript in the log itself, so naming the artifacts serves it better
than replaying bytes onto a stdout it may not have captured. `result:` is absent because no review exists.

The same holds for a signal that arrives while the call is still being prepared
(the model's command and arguments, the `stdbuf` choice), before the CLI has
started: the CLI is then not started at all, and the run ends as above. When
the preparation reaches the last check before the start, the log says
`nothing was started` (a preparation that fails earlier, such as a command that
cannot be resolved, logs its own error instead). A signal that arrives between that last check and
the CLI's start is still followed by the start; the check narrows that window,
it cannot close it.

**`--summary`.** With `ask-reviewer.sh --summary`, stdout carries one JSON
document on one line instead of the transcript replay (median 498 KB in local
run logs). The exit code, stderr, receipt, manifest, `*.review.json` and
`*.final.md` are what the same run writes without the flag.

```json
{"summary_version": 1, "exit_code": 0, "model": "codex",
 "paths": {"log": "…", "final": "…", "result": "…"},
 "result": {"…": "the published *.review.json, as it is"},
 "final_text": "## Verdict\nSHIP — …", "final_truncated": false, "error": null,
 "independence": {"basis": "pm-host", "model_family": "codex", "independent": true}}
```

- `result` is the published review result unchanged, so its fields keep their
  meaning (a `null` `findings.*` is unknown, not zero). Read the verdict and the
  counts from it once the process's exit status matches `result.exit_code`.
- `final_text` is the `*.final.md` text only when `result.status` is `ok` and
  the text is at most 64 KiB; otherwise it is `null`, and `final_truncated` is
  `true` when the size was the reason. A failed run's final is not a review.
  The text is jq's reading of the file: a byte that is not UTF-8 arrives as
  U+FFFD, and the file at `paths.final` keeps the bytes.
- A run whose result could not be written has `result: null`,
  `paths.result: null` and `error: "result-write-failed: <step>"`.
- `independence` is the object the run's `run.json` records (see
  [Independence](#model-configuration)), on a failed run as well. It is the
  last member, so the document still starts with `{"summary_version":1`.
- If the document cannot be rendered — an `ok` result whose final is no longer
  a readable regular file counts — stdout is the fixed
  `{"summary_version":1,"exit_code":N,"result":null,"final_text":null,"error":"summary-unavailable"}`.
  `N` is the exit code, or `null` if the wrapper's own code is not an integer.
  Neither case, nor a stdout with no reader, changes the exit code.
- `exit_code` is the code the wrapper was about to exit with when it wrote the
  document. The process status is the authority: a wrapper killed after that
  point (a stderr with no reader) exits differently.
- Stdout is empty for a usage error, a setup failure before the model call, and
  a signal during the call. `--help` still prints the usage.
- The one stderr difference: when the log could not be opened, the transcript
  went to a private temp file and, with no replay, that file is the only copy.
  It is kept even after a published review, and stderr names it once at exit,
  after the artifact line. So read the paths from the last line that starts with
  `(log:`, not from the last line of stderr. A run whose result could not be
  written has no such line: its paths are in the
  `[ask-reviewer] result write failed: <step> (log: …, rc=…)` line.

**A writable stderr is required.** Run both wrappers with a stderr that is open
and accepts writes: a terminal, a file, or a pipe whose reader stays until the
wrapper exits. To drop the diagnostics, use `2>/dev/null`, never `2>&-`. Anything
else is a known limit (#467), measured on macOS with `/bin/bash` 3.2.57, stub
CLIs exiting 0 and 7, and the log directory still writable:

- Writes to stderr fail from the start (closed, read-only, its disk full, a pipe
  with no reader): the run ends before the model is called, with exit 1 and
  nothing on stdout. With a reader-less pipe and SIGPIPE at its default, SIGPIPE
  ends it instead.
- Writes to stderr start to fail during the model call (its disk fills, or the
  reader goes away with SIGPIPE ignored): stdout is what the same run prints with
  a working stderr; none of the wrapper's own stderr lines were seen in it.
  `ask-researcher.sh` exits with the code it would have had; `ask-reviewer.sh`
  exits 1 even when it published a review. The run's `*.run.json` keeps
  `completion: null`, so the dashboard goes on showing it as running. If the
  reader goes away with SIGPIPE at its default, SIGPIPE ends the wrapper.

The likely cause of the missing completion is a bash 3.2 behaviour: text a
builtin could not write to stderr stays in its stdout buffer, and a later `$(…)`
can capture it. In isolated commands bash 3.2.57 did this and bash 5 did not; the
wrappers themselves were not measured on bash 5. No guard keeps that text off
stdout, so do not rely on a clean stdout after a failed stderr write.

**Researcher answer.** `researcher-<TS>-<PID>.final.md` holds the answer on its own,
captured by `registry_run_answer`: the model's own last message when it defines
`final_args`, otherwise that function's existing copy of stdout — stdout alone,
so a caller's `2>&1` merge never reaches it. The wrapper's stdout is that
answer, and the transcript goes to the log, which the pane and the dashboard
follow while the run is live. A caller that injects this wrapper's output
injects the answer.

Capture lives in the library because only there is the CLI's own exit status
still in hand. A caller sees one number and cannot tell a CLI that chose to
exit 5 from the library judging stdout empty. Which of the two captures applies
is read once, before the model starts, and holds for the run even if the models
config is edited while it runs. `ask-researcher.sh` reads it itself, before its
log exists, and passes it both to its run metadata and to `registry_run_answer`
as a fourth argument (`native` or `stdout`), so the two cannot disagree; a
caller that passes no mode gets the function's own read. The exit codes: **3**
when the model was not started because its capture mode cannot be read, its
definition breaks the definition rule (a non-empty final_args without `{final}`
among them, #330), or a config edit since that read left a native model with no
final_args. The wrapper's own read fails before the log exists and leaves no log
or metadata; a check at the launch comes after the log and (best effort) the
metadata were written. Then the model's own, which
an artifact on disk never promotes; **5** when it exits 0 leaving no answer;
**6** when the answer could not be captured or inspected. Passing no
answer path keeps the previous stdout-only behaviour, which is what
debate-conductor's generator and critic use.

`<team>` resolution (priority order):

1. `$AGENT_TEAM` env var
2. tmux window option `@team-name` (set by `bootstrap`)
3. tmux session name
4. `default`

Outside tmux, in a herdr tab, steps 2 and 3 are replaced by the tab:
`HERDR_TAB_ID` `w6:t2` → `herdr-w6-t2`. These runs used to land in `default`;
see [Team namespaces](../README.md#team-namespaces) for what moves on upgrade.

Override the log root with `DEV_TRIO_LOG_DIR=/path/to/logs`. The wrappers create
missing log directories with private permissions. An existing team log directory
must be owned by the caller and must not be writable by group or others. Every
link and directory the path goes through, however it is spelled (`link/`
included) and wherever a link's target leads, must be owned by root or the
caller. A link that leads to nothing, a component that is not a directory and a
`..` after a component that does not exist yet are refused before anything is
created. The checks follow a link by the text `readlink` prints: a Linux
`/proc/<pid>/fd/<n>` link can lead into another mount namespace, where that text
names something else, and a path through one is not checked as what it leads
to. A writable ancestor is accepted when it is sticky (as with `/tmp`). On macOS, a
caller-owned ancestor can also use a verified user-private primary group: the
group name must match the username, and account enumeration must find no other
supplementary or primary members. That membership check is a snapshot. On Linux,
group-writable ancestors are rejected even when the group name matches the
caller; account enumeration cannot establish exclusive access across all local
sources. On macOS, every path component is checked for ACLs: deny entries and
caller-only allow entries (including inherited entries) are accepted, while an
allow entry for anyone else is rejected even when mode bits appear safe.
Only that ACL check needs the caller's account name: on Linux the caller is
identified by uid alone, so a uid with no account entry (a container) can use a
private log directory.
The wrappers reject unsafe paths before invoking a model and never change
permissions on an existing directory. Choose a private log root or run the
repair command printed for each named ancestor. For a root-owned ancestor,
choose another log root or ask an administrator to repair it. A `umask 002`
can create new `0775` ancestors on Linux; `umask 022` affects future
directories, while existing ones still need repair. Existing team directories
created as `0775` must have group write removed before reuse (for example,
`chmod g-w .dev-trio/log/<team>`). The same applies to existing
`<ralph-or-spec-root>/log/<team>/{agy,codex,meta}/<team>` directories. The wrappers
do not change their modes. The team-directory rule is deliberately stricter
than the macOS user-private-group ancestor exception as a conservative policy;
it does not by itself remove the risk from a group-writable ancestor.
Artifact and receipt paths use the resolved physical log directory (for
example, `/private/tmp` when the requested path uses macOS `/tmp`). An unclean
termination can leave private `*.manifest.json.tmp.*`, `*.run.json.tmp.*`, or
`review-receipt.*.tmp.*` staging files there; remove them after confirming that
the run is no longer active.

## Review ledger

`review-ledger.sh` keeps the review runs you choose as private, immutable records, filed
under a named thread and a round number. With them, "what did past reviews say about this
file?" is a text lookup, and the per-round table of verdicts and counts is printed instead
of written by hand. It stores records and nothing else: which findings are fresh, which
unit they land in and which fix caused them stay your count.

```bash
export DEV_TRIO_LOG_DIR="$HOME/.dev-trio/log"   # the wrapper's run files, kept, outside the checkout
out=$(mktemp -d) || exit   # private (0700); it follows TMPDIR, which must be outside the checkout
ask-reviewer.sh --summary -- 'focus' > "$out/summary.json" 2> "$out/review.err"; status=$?
review-ledger.sh open auth-rework-code --title 'Code review of the auth rework'
review-ledger.sh record --thread auth-rework-code --round 1 --summary "$out/summary.json" --exit-status "$status" &&
  rm -r "$out"             # only when the record exists
review-ledger.sh show --thread auth-rework-code
review-ledger.sh recall -- 'src/agent.py'
```

The summary can hold the reviewer's whole final message, and your shell creates both files
before the wrapper can set a umask of its own. Send them to a private directory outside the
checkout, where `git add -A` cannot pick them up. Delete them only after `record` has
succeeded: when it fails, `$out/summary.json` is what you retry with. Without
`DEV_TRIO_LOG_DIR` the wrapper writes its transcript, final and result under
`$PWD/.dev-trio/log`; [Logs](#logs) says when that is kept out of `git add -A`. Keep that directory for as long as you want a
record's `paths.log` to lead somewhere.

| Command | What it does |
|---|---|
| `open <thread> [--title TEXT]` | Opens a thread: one review loop, such as the plan gate of a change or its code review. A name is 1 to 64 characters of `a-z`, `0-9`, `.`, `_` and `-`, and starts with a letter or a digit. Opening an open thread changes nothing. This is the only command that creates a ledger |
| `record --thread T --round N --summary PATH --exit-status S` | Records one `ask-reviewer.sh --summary` call. `PATH` holds that call's stdout and nothing else; `S` is the exit status you saw. Prints the record id. Recording the same summary again under the same thread and round changes nothing |
| `void --thread T --record ID --reason TEXT` | Takes a record out of `recall`. The reason is 1 to 1,000 characters. `show --thread` still lists it with its counts, flagged `void`, and the record file is not touched |
| `show` | The open threads, each with the number of record files it holds (void ones included), then anything else in the ledger directory |
| `show --thread T` | One row per record, by round: record id, model, verdict (or the status of a failed attempt), Blocker / Major / Minor counts (`?` for a section the review did not have, `-` for a failed attempt) and flags (`void`, `duplicate-source`); then damaged files and leftovers |
| `show --thread T --record ID` | One JSON object: `{"record": {…}, "void": {…}}`, with `void` `null` when the record is not void |
| `recall [--thread T] [--include-void] -- TEXT` | Every stored finding that contains `TEXT` (literal, case-sensitive), each on one line with thread, round, record id, model and position (`B1`, `M3`, `m1`). The last line says what was searched |

Rows and lines are tab-separated. Every command takes `--ledger-dir PATH`.

**What a record is.** The wrapper prints its summary only after it has published the result
and read it back, and it then exits with the result's `exit_code`. So `record` needs two
things that agree: the summary, and the exit status of the call. When they differ, the call
did not end the way its summary says (a wrapper killed after printing it, for example) and
nothing is recorded. A failed attempt (`parse-failed`, `invocation-failed`,
`permission-denied`) is recorded with its status and never contributes findings. The ledger
opens none of the run's own files, so a record can be made, and made again, after the log
directory is gone.

**Where it is.** `--ledger-dir PATH`, else `DEV_TRIO_LEDGER_DIR` (absolute), else
`.dev-trio/ledger` in this repository's **main** worktree, so every linked worktree shares
one ledger and it outlives them.

```
<ledger>/.gitignore                         # one line: *
<ledger>/<thread>/thread.json
<ledger>/<thread>/<record_id>.record.json   # record_id = <run stem>.<12 hex digits>
<ledger>/<thread>/<record_id>.void.json
```

**Privacy.** The ledger holds review text, so its directories get the checks a log
directory gets (owner, group and other write on every ancestor, and on macOS the ACL
check), and each must be yours with permission bits `0700`; a setgid bit inherited from the
parent directory is not looked at. Every command, reads included, checks every link and
every directory the path goes through to reach the ledger — a directory a later `..` leaves
and the targets of links inside links included — and each link must be yours or root's.
`open` refuses a `..` after a part of the path that is not there yet, and a link that
leads to nothing. The part that is not there yet is created one directory at a time: each
is asked for as `0700`, and its owner and permission bits are checked before the next is
made in it. A link found at a name `open` is creating is never followed. If `open` finds
one of those names taken when it goes to create it, it stops with exit 1 and creates
nothing in it; run it again, and the path is checked as one that is already there. A directory that
fails is refused with the `chmod` to run; nothing is repaired for you. Files are `0600`
whatever your umask. The `.gitignore` keeps the ledger out of `git add -A` in a repository
whose own ignore file does not mention it; it must stay a regular file holding `*`.

**Exit codes.** 0 done, a repeat that changed nothing included. 1 a file-system error: run
the same command again. A ledger or thread directory that cannot be created is one: the
message names the directory and the underlying error. 2 usage, an unsupported platform, a thread or record that is not
there, a ledger that is missing or not private, a readonly IFS. A thread whose `thread.json` is missing or
damaged is not open: `record`, `void`, `show --thread` and `recall --thread` exit 2 when
given that thread, while `open` finishes a missing one and refuses a damaged one with exit 4. 3 the summary cannot be recorded, or a read
was incomplete: `show` and `recall` print what they could read, name each damaged file and
each directory they did not read on stderr, and exit 3, so an empty answer with exit 0
means the whole ledger was searched. 4 the file that is already there is damaged, or is
another record.

**Repairs, all by hand.**

- A damaged file (cut short, edited, or copied in from another thread) is named and never
  used or overwritten. Move it out of the ledger, then put back what it held:
  - a damaged `*.record.json`: run `record` again with the summary;
  - a damaged `*.void.json`: its record is named as well ("its void marker is damaged"),
    and that record is sound. Leave it in place, move only the marker out, and run `void`
    again for the record, with the old reason if you can still read it. Until you do, the
    record is back in `recall`;
  - a damaged `thread.json`: run `open` again for the thread, with its title.
- A thread directory with no `thread.json` (an `open` that was killed): run `open` again.
- A leftover `*.tmp`: delete it. No command reads one.
- A record under the wrong round: `void` it and record it again under the right one. Until
  then both are flagged `duplicate-source`.
- Undo a `void`: delete its `.void.json`.

**Limits.**

- When `open` creates a ledger, it opens the nearest directory on the path that already
  exists with search permission only: `os.O_SEARCH`, else `os.O_PATH`, else on macOS the
  kernel's own `O_SEARCH` value (python.org's macOS 3.12.10, as on the GitHub runner, has
  neither constant). It opens with `O_RDONLY`, which needs read permission there as well,
  when a `python3` with neither constant runs on a system that is not macOS, and once more
  when a macOS kernel answers the value `open` supplied itself (the `python3` had neither
  constant) with `EINVAL`. There a directory you may search but not read (mode `0300`)
  is refused with exit 2 and nothing is created. Give yourself read permission on it
  (`chmod u+r`) and run `open` again.
- A summary written or edited by hand is recorded like any other, and `--exit-status` is
  your statement: the ledger cannot see the process. When a reviewer's own exit status
  equals the status the wrapper's death gives (137, 143, 130), the pair still agrees; what
  is recorded then is a failed attempt, which is what the call was.
- A run made without `--summary`, or whose stdout was not kept apart from stderr, cannot be
  recorded. The review skills share one output file for both; cut the line that starts with
  `{"summary_version":1` into a file of its own first.
- The record holds the result, the model and the three paths. It does not hold the focus,
  the attachments or the final's text; `paths.log` and `paths.final` point at them while
  the log directory lasts.
- The tool names every file and directory of a ledger, and one that is renamed by hand is
  outside what it promises. A record or a void marker renamed in case only is reported as
  damaged, and `show` lists what it does not recognize; nothing more is promised for a
  ledger that was rearranged by hand.
- `record` and `void` look at the thread directory before and after the directory checks.
  If you move or replace that directory later, while the command is still running, the
  file can land in the replacement. Nobody else can do that: the directory is yours alone.
- A title, a void reason and the text given to `recall` are read as UTF-8.
- A command whose stdout cannot be written is exit 1. `--help` is the exception: printed to
  a stdout that is open but not writable, it is Python's own exit 120. A closed stdout
  is seen only if it reaches the program closed: uutils `env` (Ubuntu 26.04's
  `/usr/bin/env`, which the script's first line runs) reopens it on `/dev/null`, so the
  command runs, its output is discarded and it exits as it would with stdout open (0 when it
  succeeds). Run it as `bash review-ledger.sh`
  there to keep the refusal.
- The round number is your label. Nothing checks it.
- Nothing is fsynced, as nothing is in the wrappers' own files. A file a crash cut short is
  reported as damaged.
- `show` and `recall` check the ledger directory and the path to it as every command does,
  ACL entries included; the thread directories under it get only the owner and mode check
  when read, and the ACL check when a command writes into one.
- An ignore rule does not untrack: ledger files someone force-added to a repository stay
  tracked.

## Live dashboard

Two side panes run a flicker-free dashboard showing **distilled key points only** — the full raw output stays in the Claude (PM) pane and on disk. Each side pane shows:

- **Researcher**: query, status, *answer lead* (first paragraph of the answer artifact), distinct cited URLs
- **Reviewer**: focus, status, **verdict box** (color-coded), findings counts, **Blocker/Major text** (when present)

```bash
dashboard.sh researcher   # in one side pane
dashboard.sh reviewer     # in another side pane
```

A pane follows `latest-<role>.log`. The pre-role arguments `agy` and `codex`
are not accepted (exit 2).

Color legend (reviewer verdict):

- 🟢 **SHIP** — green bar
- 🔴 **NEEDS-FIX** — red bar
- 🟡 **DISCUSS** — yellow bar

**Controls** (inside dashboard pane):

- `l` — open the full log in `less` (`q` to return)
- `space` — pause auto-refresh (so you can use `Ctrl-b [` to scroll), space again to resume
- `q` — quit
- `Ctrl-C` — also quits

Every value the dashboard renders comes from the run's `.run.json` and
`.review.json`; it never parses the log body, where the text under review sits
next to the wrapper's own `=== ... ===` framing and could otherwise forge the
model, the start time or the completion state. Untrusted text is stripped of
escape sequences and control characters and rendered behind a `│` gutter, so it
cannot repaint the pane or pass for a dashboard field.

The states are distinct: no runs yet · a latest link pointing at a missing log ·
**legacy** (a log with no metadata beside it — the start time is read from the
filename and nothing else is claimed) · unreadable metadata · metadata that
describes another run, or a run outside this team's directory · metadata too
large to load · ⏳ running · ✓ done / ✗ failed. Only the selected log's own
siblings are read, whatever paths the metadata names. Rendering only happens
when content actually changes (cksum-based skip), and uses cursor-home +
per-line erase instead of a full screen clear, so there's no visible flicker.

`dashboard.sh <channel> --once` renders a single frame and exits — for scripts
and tests rather than a pane.

**Raw fallback** (when the dashboard misbehaves or you want unfiltered output):

```bash
tail -F .dev-trio/log/${AGENT_TEAM:-default}/latest-researcher.log
tail -F .dev-trio/log/${AGENT_TEAM:-default}/latest-reviewer.log
```

`default` is the team only when nothing else names one: inside a tmux layout or
a herdr tab, use the directory the wrapper prints when it starts.

**In herdr** there is no layout command yet. Create a pane in the tab the PM
runs in, with the same checkout as its working directory, and start the
dashboard there by the absolute path of dev-trio's `bin/dashboard.sh`
(the directory `ask-reviewer.sh` is in) followed by `reviewer` or
`researcher`. A bare `dashboard.sh` is not enough: a new pane's shell does not
have the plugin's `bin/` on `PATH`, and ralph-trio ships a `dashboard.sh` of
its own. A pane created in the same tab has the same `HERDR_TAB_ID`, so the
dashboard follows the team the wrappers write to. `AGENT_TEAM` or
`DEV_TRIO_LOG_DIR` exported only in the PM's shell are not inherited by a new
pane; set them there too.

The wrapper scripts print both the dashboard command and the raw `tail -F` hint to stderr when they start.

## Layout commands

`/dev-trio:bootstrap` already wires the layout from inside Claude Code. For other entry points, the underlying `team-layout.sh` is on the plugin PATH:

```bash
team-layout.sh                # creates session "dev-trio", attaches
team-layout.sh -n myteam      # custom session/team name
team-layout.sh --here         # split current tmux window in place
team-layout.sh --no-attach    # create session detached
```

The left pane is left as an idle shell — run `claude` (or whatever) yourself.

For users who skip Claude Code and want to spawn the layout from a raw shell via `prefix + R`, add this to `~/.tmux.conf`:

```tmux
# Adjust the path to your dev-trio install dir.
# Local-marketplace install lands under ~/.claude/plugins/dev-trio/ by default,
# but the exact path depends on how you added the marketplace.
bind-key R run-shell "~/.claude/plugins/dev-trio/bin/team-layout.sh --here"
```

Reload tmux: `tmux source-file ~/.tmux.conf`. See `tmux/keybinding.conf.example`.

## Architecture

```
dev-trio/
├── .claude-plugin/plugin.json  # skills: ./claude-skills/
├── .codex-plugin/plugin.json   # skills: ./codex-skills/
├── codex-skills/              # bootstrap/research/review/install-pm
├── claude-skills/
│   ├── bootstrap/SKILL.md
│   ├── research/SKILL.md
│   ├── review/SKILL.md
│   └── install-pm/SKILL.md
├── bin/                       # on plugin PATH while active
│   ├── ask-researcher.sh             # Researcher wrapper
│   ├── ask-reviewer.sh           # Reviewer wrapper
│   ├── pr-context.sh          # PR → review range + context file (gh, no fetch)
│   ├── repo-fact.sh           # one checked, read-only gh/git query for NEED CONTEXT
│   ├── review-ledger.sh       # review runs kept as private records, by thread and round
│   ├── agent-team-models.sh   # shared model-registry CLI (vendored)
│   ├── dashboard.sh           # live dashboard (researcher|reviewer)
│   ├── team-layout.sh         # tmux 3-pane splitter
│   └── dev-trio-doctor.sh     # env probe + stub-CLI smoke
├── lib/                       # internal
│   ├── manifest.sh            # RFC 0004 run-manifest helper (byte-identical copy of ralph-trio's)
│   ├── registry.sh            # shared model registry + runner (vendored)
│   ├── host.sh                # host defaults and CLI/login checks
│   ├── ledger-helpers.sh      # the shell functions review_ledger.py calls
│   ├── review_ledger.py       # the review ledger's logic
│   ├── pm.md                  # Claude PM policy
│   ├── pm-codex.md            # Codex PM policy
│   └── roles/
│       ├── researcher.md      # Antigravity role prompt
│       └── reviewer.md        # Codex role prompt
└── tmux/keybinding.conf.example
```

## Doctor

A one-shot env probe + stub-CLI smoke is bundled:

```bash
dev-trio-doctor.sh
```

Checks required helpers and resolved role binaries, probes Claude login for the Codex host, treats tmux as optional, verifies that `ask-researcher.sh` produces a well-formed RFC 0004 manifest under stub CLIs, and exercises the `agent-team-models` registry CLI (list / preset / set-role / doctor / remove against an isolated config). **Stub smokes are necessary but not sufficient** — verdict / dashboard / parse-affecting changes need a real-CLI dry-run on top.

A reviewer role that resolves to the PM host's own CLI gets a warning, because its reviews are not independent of the PM; so does one whose definition names no CLI program, where that cannot be told. Neither changes the exit code.

`dev-trio-doctor.sh --smoke-only` skips the PM host and role CLI/login probes, which depend on this machine's configuration and login state, and runs everything else. `scripts/check.sh` runs it this way.

## Development checks

```bash
bash scripts/check.sh
python3 tests/check_dev_trio_loaders.py   # requires local claude + codex, no inference
```

Run these from the repository root. The native discovery test copies the plugin
into a temporary path containing spaces, installs it in a disposable
`CODEX_HOME`, and checks both hosts expose exactly their own four skills. It
leaves user plugin installations unchanged. CI uses recording CLI stubs for
role precedence, authentication, argv/context handoff, failures, and policy
updates. Live model calls are a separate acceptance check.

Both manifests explicitly select their host skill directory; there is no root
`skills/` directory. The Codex scaffold validator assumes that fixed directory,
so it rejects the custom `skills` path even though the native loader supports
it. Validate Codex skill metadata separately and use the native discovery test
for the actual package paths. A temporary view normalized to `skills/` can also
be used with the scaffold validator for its remaining metadata checks.

## Security model

The wrappers use **two layers** of injection defense:

1. **Role-prompt level** — each role file has a `Trust boundary` section telling the agent to ignore directives inside `<user_question>` / `<review_target>` / `<research_context>` tags.
2. **Literal-string level** — the wrapper scripts strip the matching closing tag from untrusted input before embedding.

We **deliberately did not** add JSON/base64 encoding of payloads (which Codex flagged as the "proper" fix). This is a local dev tool, not a production surface receiving adversarial input. The most realistic attack vector is **Antigravity's research output flowing into Codex**; if the threat model changes (e.g., Antigravity starts pulling untrusted external content as context), upgrade to encoded payloads. Until then, the two layers above are sufficient.

## License

[MIT](../LICENSE).
