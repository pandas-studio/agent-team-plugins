#!/usr/bin/env python3
"""Check every task of the stage 0 benchmark against its hidden tests.

A task is accepted when its reference solution passes, each of at least three
different mutants of the reference fails, and its candidate ends as its class
says: a "correct" candidate passes, a "seeded-bug" candidate fails and passes
once the recorded fix is applied. A "practice" task has no candidate.

meta.json records how many tests a task has. "Passes" means that exactly that
many ran, none was skipped and none failed. "Fails" means that exactly that
many ran and at least one failed. A module that cannot be imported, a run
that ended early or with another count, and a run that did not finish in time
are other outcomes, and none of them counts as a mutant that the tests caught.

Each run happens in a throwaway container with no network, a read-only file
system and limits on time, memory and processes. A run that the container
runtime itself failed, or that ran no test, is graded once more and is then
"ungradable".

The tests and the code under test share one Python process. That is enough
for code that is merely wrong; it is no defence against code written to
deceive its tests. Stage 0 grades the files of this directory and two answers
to a practice task.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import withheld  # noqa: E402

IMAGE = "python@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534"
CLASSES = ("correct", "seeded-bug", "practice")
MIN_MUTANTS = 3
RUNNER = r"""
import json, sys, unittest
loader = unittest.TestLoader()
suite = loader.discover(".", pattern="test_*.py")
result = {"load_errors": len(loader.errors), "ran": 0, "failed": 0, "skipped": 0}
if loader.errors:
    sys.stderr.write("\n".join(loader.errors))
else:
    outcome = unittest.TextTestRunner(stream=sys.stderr, verbosity=0).run(suite)
    result.update(ran=outcome.testsRun, skipped=len(outcome.skipped) + len(outcome.expectedFailures),
                  failed=len(outcome.failures) + len(outcome.errors) + len(outcome.unexpectedSuccesses))
sys.stdout.write("\nstage0-result %s\n" % json.dumps(result))
"""
RESULT = "stage0-result "
OUTCOMES = ("pass", "fail", "broken", "incomplete", "crash", "timeout", "error")


def substitute(text, find, replace, what):
    count = text.count(find)
    if count != 1:
        raise ValueError("%s: the text to replace occurs %d times, not once" % (what, count))
    return text.replace(find, replace)


def read_outcome(returncode, stdout, expected):
    """The outcome of one container run that ended by itself; expected is the task's number of tests."""
    if returncode in (125, 126, 127):
        return "error"
    lines = [line for line in stdout.splitlines() if line.startswith(RESULT)]
    if returncode != 0 or len(lines) != 1:
        return "crash"
    try:
        result = json.loads(lines[0][len(RESULT):])
        counts = [result[key] for key in ("load_errors", "ran", "failed", "skipped")]
    except (ValueError, KeyError, TypeError):
        return "crash"
    if any(isinstance(count, bool) or not isinstance(count, int) or count < 0 for count in counts):
        return "crash"
    load_errors, ran, failed, skipped = counts
    if load_errors:
        return "broken"
    if ran == 0:
        return "error"
    if ran != expected or skipped or failed > ran:
        return "incomplete"
    return "fail" if failed else "pass"


def run_container(workdir, image, timeout, expected):
    """(outcome, output) of the hidden tests in workdir: one of OUTCOMES."""
    name = "stage0-grade-" + uuid.uuid4().hex[:12]
    command = [
        "docker", "run", "--rm", "--name", name,
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--user", "65534:65534",
        "--memory", "256m", "--memory-swap", "256m", "--pids-limit", "64", "--cpus", "1",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--volume", "%s:/work:ro" % workdir, "--workdir", "/work",
        image, "python", "-B", "-c", RUNNER,
    ]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "timeout", ""
    stdout = done.stdout.decode("utf-8", "replace")
    return read_outcome(done.returncode, stdout, expected), done.stderr.decode("utf-8", "replace") + stdout


def grade(task_dir, module, source, image, timeout, runner=run_container):
    """Outcome of the hidden tests against one version of the module."""
    expected = json.loads((task_dir / "meta.json").read_text(encoding="utf-8")).get("tests")
    outcome, output = "error", ""
    for _ in range(2):
        workdir = Path(tempfile.mkdtemp(prefix="stage0-grade-"))
        try:
            workdir.chmod(0o755)
            for path in sorted((task_dir / "base").iterdir()):
                shutil.copy(path, workdir / path.name)
            (workdir / module).write_text(source, encoding="utf-8")
            for path in sorted((task_dir / "hidden_tests").iterdir()):
                shutil.copy(path, workdir / path.name)
            for path in workdir.iterdir():
                path.chmod(0o644)
            outcome, output = runner(str(workdir), image, timeout, expected)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        if outcome != "error":
            return outcome, output
    return "ungradable", output


def check_task(task_dir, image, timeout, runner=run_container):
    """Rows of (version, expected, outcome, ok) and the problems found."""
    rows, problems = [], []
    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    module = meta["module"]
    kind = meta["class"]
    if kind not in CLASSES:
        return rows, ["unknown class %r" % kind]
    if meta["id"] != task_dir.name:
        problems.append("id %r is not the directory name" % meta["id"])
    for key in ("source", "written"):
        if not meta.get(key):
            problems.append("%s is missing" % key)
    tests = meta.get("tests")
    if isinstance(tests, bool) or not isinstance(tests, int) or tests < 1:
        return rows, problems + ["tests must be the number of hidden tests, at least 1"]

    def record(version, source, expected):
        outcome, output = grade(task_dir, module, source, image, timeout, runner)
        ok = outcome == expected
        rows.append((version, expected, outcome, ok))
        if not ok:
            tail = "\n".join(output.strip().splitlines()[-6:])
            problems.append("%s: expected %s, got %s\n%s" % (version, expected, outcome, tail))

    reference = (task_dir / "reference" / module).read_text(encoding="utf-8")
    record("reference", reference, "pass")

    mutants = meta.get("mutants", [])
    sources = {}
    for mutant in mutants:
        version = "mutant " + str(mutant.get("id"))
        try:
            source = substitute(reference, mutant["find"], mutant["replace"], version)
        except (KeyError, ValueError) as error:
            problems.append("%s: %s" % (version, error))
            continue
        if version in sources:
            problems.append("%s appears twice" % version)
        elif source in sources.values():
            problems.append("%s is the same change as another mutant" % version)
        elif source == reference:
            problems.append("%s changes nothing" % version)
        else:
            sources[version] = source
            record(version, source, "fail")
    if len(sources) < MIN_MUTANTS:
        problems.append("%d different mutants, need at least %d" % (len(sources), MIN_MUTANTS))

    candidate_path = task_dir / "candidate" / module
    if kind == "practice":
        if candidate_path.exists():
            problems.append("a practice task has no candidate")
        return rows, problems
    candidate = candidate_path.read_text(encoding="utf-8")
    if candidate == reference:
        problems.append("the candidate is the reference solution")
    if kind == "correct":
        if "seeded_bug" in meta:
            problems.append("a correct task records a seeded bug")
        record("candidate", candidate, "pass")
    else:
        record("candidate", candidate, "fail")
        bug = meta.get("seeded_bug") or {}
        if not bug.get("description"):
            problems.append("the seeded bug has no description")
        try:
            fixed = substitute(candidate, bug["find"], bug["replace"], "seeded bug")
        except (KeyError, ValueError) as error:
            problems.append("seeded bug: %s" % error)
        else:
            record("candidate, bug fixed", fixed, "pass")
    return rows, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tasks", nargs="?",
                        help="directory that holds one complete directory per task (default: the "
                             "published tasks with the withheld files of withheld.py added)")
    parser.add_argument("--image", default=IMAGE)
    parser.add_argument("--timeout", type=float, default=30.0, help="seconds for one run")
    args = parser.parse_args(argv)
    if args.tasks is None:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                tasks = withheld.merged(Path(tmp) / "tasks")
            except ValueError as error:
                print("validate_tasks: %s" % error, file=sys.stderr)
                return 2
            return validate(tasks, args.image, args.timeout)
    return validate(Path(args.tasks), args.image, args.timeout)


def validate(tasks, image, timeout):
    task_dirs = sorted(path for path in tasks.iterdir() if (path / "meta.json").is_file())
    if not task_dirs:
        print("no task under %s" % tasks, file=sys.stderr)
        return 2
    rejected = 0
    for task_dir in task_dirs:
        rows, problems = check_task(task_dir, image, timeout)
        print("%s: %s" % (task_dir.name, "REJECTED" if problems else "accepted"))
        for version, expected, outcome, ok in rows:
            print("  %-22s expected %-5s got %-10s %s" % (version, expected, outcome, "ok" if ok else "MISMATCH"))
        for problem in problems:
            print("  problem: " + problem.replace("\n", "\n    "))
        rejected += bool(problems)
    print("%d of %d tasks accepted" % (len(task_dirs) - rejected, len(task_dirs)))
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(main())
