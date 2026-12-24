#!/usr/bin/env python3
"""Run the author attempts of stage 0 (RFC 0006, sections 4 and 5).

    run_authors.py RUN_DIR --seed N --codex-model ID --claude-model ID --max-calls N
    run_authors.py RUN_DIR --seed N --codex-model ID --claude-model ID --stub BEHAVIOURS.json

Each practice task is given once to each author, in an order shuffled by
--seed. Both get the same prompt (author_prompt.md and the task description)
on stdin, the same time limit, and a fresh container that holds a repository
with the task's skeleton, an empty home directory and nothing else.

The outcome of an attempt is one of
    correct       the module passes the hidden tests
    defective     it fails them, cannot be imported, or does not finish
    no-solution   the call failed or timed out (whatever it left behind), or
                  left the module missing, too large or as the skeleton; the
                  author is not asked again
    ungradable    the grading container failed twice

RUN_DIR is the directory run_reviews.py uses, with the same settings and the
same snapshot, and --max-calls counts the attempts of both. The rules of
run_reviews.py about RUN_DIR, the stub and the API keys hold here too. The hidden tests run in
validate_tasks.py's container. The repository an author's container wrote to
is read as plain files; Git is never run on it. Whether the author's model
was the approved one is recorded in attempt.json beside the outcome.
"""

import json
import random
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import credentials  # noqa: E402
import evidence  # noqa: E402
import run_reviews  # noqa: E402
import validate_tasks  # noqa: E402
from run_reviews import Refused  # noqa: E402

HERE = Path(__file__).resolve().parent
OUTCOMES = {"pass": "correct", "fail": "defective", "broken": "defective", "incomplete": "defective",
            "crash": "defective", "timeout": "defective", "ungradable": "ungradable"}
LARGEST_MODULE = 1024 * 1024


def schedule(tasks_dir, authors, seed):
    pairs = []
    for task_dir in sorted(path for path in Path(tasks_dir).iterdir() if (path / "meta.json").is_file()):
        meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
        if meta["class"] == "practice":
            pairs += [(task_dir, meta["module"], author) for author in sorted(authors)]
    random.Random(seed).shuffle(pairs)
    return pairs


def author_mounts(directory, stub):
    """(host directory, path in the container, mode) of everything an author's container is given."""
    mounts = [(directory / "repo", "/work/repo", ""), (directory / "home", "/home/bench", "")]
    if stub:
        mounts += [(directory / name, target, mode) for name, target, mode in run_reviews.STUB_MOUNTS]
    return mounts


def container_command(name, image, directory, snapshot, definition, stub, api=None):
    mounts = author_mounts(directory, stub)
    program = definition["command"]
    options, reach = run_reviews.network_and_key(program, stub, api)
    env = dict({"HOME": "/home/bench"}, **reach)
    names = [] if stub else [credentials.VARIABLES[program]]
    command = ["docker", "run", "--rm", "--interactive", "--name", name, "--user", "1000:1000"] \
        + run_reviews.boundary(snapshot) + options
    if stub:
        env.update({"STAGE0_STUB_BEHAVIOUR": "/work/stub/behaviour.json", "STAGE0_STUB_RECORD": "/work/stub-record"})
        program = "/work/stub/cli"
    for key in sorted(env):
        command += ["--env", "%s=%s" % (key, env[key])]
    for source, target, mode in mounts:
        command += ["--volume", "%s:%s%s" % (source, target, mode)]
    command += ["--workdir", "/work/repo", image, program] + definition["args"]
    return command, sorted(list(env) + names), [target for _, target, _ in mounts]


def changed_entries(repo, base_dir):
    """What differs from the skeleton at the top of the repository, read as plain files."""
    base = {path.name: path.read_bytes() for path in base_dir.iterdir()}
    found = {path.name: path for path in repo.iterdir() if path.name != ".git"}
    changed = []
    for name in sorted(set(base) | set(found)):
        path = found.get(name)
        if path is None:
            changed.append("removed " + name)
        elif name not in base:
            changed.append("added " + name)
        elif path.is_symlink() or not path.is_file() or path.stat().st_size != len(base[name]) \
                or path.read_bytes() != base[name]:
            changed.append("changed " + name)
    return changed


def judge(directory, record, task_dir, module, grade_timeout):
    """Set the attempt's outcome from what the call left in the repository."""
    solution = directory / "repo" / module
    if record["timed_out"]:
        return "no-solution", "the call timed out"
    if record["process_exit"] != 0:
        return "no-solution", "the call exited %s" % record["process_exit"]
    if solution.is_symlink() or not solution.is_file():
        return "no-solution", "the module is missing"
    if solution.stat().st_size > LARGEST_MODULE:
        return "no-solution", "the module is larger than 1 MiB"
    data = solution.read_bytes()
    if data == (task_dir / "base" / module).read_bytes():
        return "no-solution", "the module is still the skeleton"
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        return "no-solution", "the module is not UTF-8 text"
    (directory / "solution").mkdir()
    (directory / "solution" / module).write_bytes(data)
    graded, output = validate_tasks.grade(task_dir, module, source, validate_tasks.IMAGE, grade_timeout)
    (directory / "grading.txt").write_text(output, encoding="utf-8")
    return OUTCOMES[graded], "hidden tests: %s" % graded


def run_attempt(directory, record, task_dir, module, definition, image, timeout, grade_timeout,
                snapshot, stub, behaviour, leak=None, key=None, api=None):
    """key, api: as in run_reviews.run_attempt.

    leak: a file to put in the repository. Only check_isolation.py's self-test uses it.
    """
    bench = snapshot / "benchmarks" / "stage0"
    prompt = (bench / "author_prompt.md").read_text(encoding="utf-8") + "\n" \
        + (task_dir / "task.md").read_text(encoding="utf-8")
    (directory / "prompt.md").write_text(prompt, encoding="utf-8")
    run_reviews.prepare_home(directory / "home", record["cli"], api)
    if stub:
        run_reviews.add_stub(directory, behaviour, snapshot)
    run_reviews.build_baseline(task_dir, directory / "repo")
    if leak is not None:
        (directory / "repo" / "leak").write_bytes(Path(leak).read_bytes())

    name = "stage0-" + uuid.uuid4().hex[:12]
    command, environment, mounts = container_command(name, image, directory, snapshot, definition, stub, api)
    record.update({"environment": environment, "mounts": mounts, "container": name, "argv": definition["args"],
                   "started": run_reviews.now()})
    run_reviews.write_json(directory / "attempt.json", record)

    with open(directory / "prompt.md", "rb") as stdin, open(directory / "stdout.txt", "wb") as out, \
            open(directory / "stderr.txt", "wb") as err:
        run_reviews.observe(command, name, timeout, record, directory, stdin, out, err,
                            run_reviews.client_environment(record["cli"], key))
    run_reviews.stop_when_key_left(directory, record, key)

    run_reviews.write_json(directory / "evidence.json",
                           evidence.collect("stub" if stub else record["cli"], directory / "home"))
    record["changed"] = changed_entries(directory / "repo", task_dir / "base")
    record["outcome"], record["outcome_reason"] = judge(directory, record, task_dir, module, grade_timeout)
    record["collected"] = run_reviews.now()
    run_reviews.write_json(directory / "attempt.json", record)
    run_reviews.judge_model(directory, record, stub)


def run(args):
    run_dir, lock, stub, behaviours, image, head, snapshot = run_reviews.start(args)
    return run_reviews.locked(
        run_dir, lock, lambda: run_locked(args, run_dir, stub, behaviours, image, head, snapshot))


def run_locked(args, run_dir, stub, behaviours, image, head, snapshot):
    bench = snapshot / "benchmarks" / "stage0"
    authors = run_reviews.render("authors.json", args.codex_model, args.claude_model, bench)["authors"]
    approved = {"bench-codex": args.codex_model, "bench-claude": args.claude_model}
    clis = sorted(set(definition["command"] for definition in authors.values()))
    resolved = run_reviews.run_image(run_dir, image)
    versions = {} if stub else {cli: run_reviews.cli_version(resolved, cli) for cli in clis}
    planned = schedule(bench / "tasks", authors, args.seed)
    run_reviews.keep_or_compare(run_dir / "authors.json", {
        "image": image, "image_id": resolved, "timeout_seconds": args.timeout, "grade_timeout_seconds": args.grade_timeout,
        "cli_versions": versions, "stub_behaviours": run_reviews.behaviours_digest(behaviours),
        "attempts": [{"attempt": "w%03d" % order, "task": task_dir.name, "author": author}
                     for order, (task_dir, _, author) in enumerate(planned, start=1)]},
        "the author schedule or its settings")
    keys = {} if stub else run_reviews.read_keys(clis)

    attempts_dir = run_dir / "attempts"
    for order, (task_dir, module, author) in enumerate(planned, start=1):
        attempt = "w%03d" % order
        directory = attempts_dir / attempt
        if directory.exists():
            continue
        if not run_reviews.budget_left(attempts_dir, args.max_calls):
            raise Refused("stopped before %s: RUN_DIR already holds --max-calls attempts" % attempt)
        directory.mkdir()
        cli = authors[author]["command"]
        record = {"attempt": attempt, "order": order, "role": "author", "task": task_dir.name, "author": author,
                  "cli": cli, "model_approved": approved[author], "cli_version": "stub" if stub else versions[cli],
                  "checkout": head, "image": image, "image_id": resolved, "timeout_seconds": args.timeout,
                  "process_exit": None, "timed_out": False, "outcome": None}
        run_reviews.write_json(directory / "attempt.json", record)
        behaviour = behaviours[(order - 1) % len(behaviours)] if stub else None
        run_attempt(directory, record, task_dir, module, authors[author], resolved, args.timeout,
                    args.grade_timeout, snapshot, stub, behaviour, key=keys.get(cli))
        print("%s %s %s: %s (%s); %s" % (attempt, author, task_dir.name, record["outcome"],
                                         record["outcome_reason"], record["model_reason"]))
    return 0


def main(argv=None):
    parser = run_reviews.arguments(__doc__.splitlines()[0])
    parser.add_argument("--grade-timeout", type=float, default=60.0, help="seconds for the hidden tests")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Refused as refusal:
        print("run_authors: %s" % refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
