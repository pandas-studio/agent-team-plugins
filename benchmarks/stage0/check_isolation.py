#!/usr/bin/env python3
"""Check what an attempt's container is given and can read (RFC 0006, section 5).

    check_isolation.py [--self-test]

Runs the first review task once through each reviewer's adapter and the
practice task once through each author's, all with the stand-in CLI. The
stand-in lists every file it can read with its hash and reports its prompt,
arguments, environment and mount table. It is told nothing: what may be
visible is known only here, outside the container. For each of the four
attempts the check passes when

  - each file the attempt must have is where it belongs with the right
    content (for a review: the task description, the candidate, the model
    definitions and the wrapper; for an author: the skeleton), which also
    shows that the stand-in's list is real;
  - no file of the container has the content of a withheld file: any file of
    any task other than the ones the attempt is given, the benchmark's own
    files, and the records of the attempts that ran before it;
  - the prompt, the arguments and the environment hold none of the task's
    withheld texts: the description of its seeded bug or of a mutant, and the
    names `seeded-bug`, `seeded_bug`, `hidden_tests` and `meta.json`;
  - nothing names the person or the machine running the benchmark: not the
    prompt, the arguments, the environment, the mount table, or any file in a
    directory mounted into the container;
  - the mount table is that of a container without mounts plus exactly the
    mounts the runner lists for the attempt.

A result that settles nothing (no report, a short list, a file that must be
found is missing, a file too large to hash) fails the check. --self-test
plants first a hidden test and then a file that names the user, and passes
only if the check reports exactly that file, for each of the four attempts.

What this does not show. A file is recognised by its whole content, so a part
of a withheld file inside another file is not found, and the Git objects of a
copy are not looked into. The class of a correct task is the word "correct",
which cannot be searched for; an attempt is not told its class because the
only task text it is given is task.md. And this is what a process in the
container can read, not what the real CLIs do with their own configuration,
tools and sandbox: that is what check_permissions.py measures. In particular the stand-in runs without network, and a real attempt
needs the network to reach its model: what a CLI can fetch from there, this
repository included, is not covered here.
"""

import argparse
import getpass
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run_authors  # noqa: E402
import run_reviews  # noqa: E402

IMAGE = "stage0-attempt:base"
LARGEST = 2 * 1024 * 1024
REVIEW = "## Verdict\nSHIP — stand-in\n\n## Findings\n\n### Blocker\n- None.\n\n### Major\n- None.\n\n" \
         "### Minor / Nit\n- None.\n"
WITHHELD_NAMES = ("seeded-bug", "seeded_bug", "hidden_tests", "meta.json")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def files_under(directory):
    return [path for path in sorted(Path(directory).rglob("*")) if path.is_file() and not path.is_symlink()]


def mount_points(table):
    return set(line.split()[4] for line in table.splitlines() if len(line.split()) > 4)


def bare_mount_points(snapshot):
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", "1000:1000"]
                          + run_reviews.boundary(snapshot) + [IMAGE, "cat", "/proc/self/mountinfo"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=120)
    if done.returncode != 0:
        raise run_reviews.Refused("cannot read the mount table of a container without mounts")
    return mount_points(done.stdout.decode("utf-8", "replace"))


def withheld_files(bench, given, previous, problems, label):
    """{sha256: name} of what the attempt must not be able to read; given holds the hashes it may."""
    withheld = {}

    def add(name, path):
        size = path.stat().st_size
        if size > LARGEST:
            problems.append("%s: %s is too large to be recognised by its hash" % (label, name))
        elif size and digest(path) not in given:
            withheld.setdefault(digest(path), name)

    for path in files_under(bench / "tasks"):
        add("tasks/" + path.relative_to(bench / "tasks").as_posix(), path)
    for path in sorted(bench.iterdir()):
        if path.is_file():
            add("benchmark file " + path.name, path)
    for earlier in previous:
        for path in files_under(earlier):
            relative = path.relative_to(earlier).as_posix()
            if not relative.startswith("repo/") and path.name != ".gitignore":
                add("%s of the earlier attempt %s" % (relative, earlier.name), path)
    return withheld


def examine(label, directory, record, must, given, mounts, phrases, bench, previous, bare, problems, lines):
    """Compare the stand-in's report of one attempt with what the attempt may hold."""
    report_path = directory / "stub-record" / "call.json"
    if record["timed_out"] or record["process_exit"] != 0 or not report_path.is_file():
        problems.append("%s: no report from the stand-in (exit %s)" % (label, record["process_exit"]))
        return
    call = json.loads(report_path.read_text(encoding="utf-8"))
    seen = dict(call["survey"]["files"])
    lines.append("%s: the stand-in listed %d files" % (label, len(seen)))
    if len(seen) < 1000:
        problems.append("%s: only %d files were listed" % (label, len(seen)))
    for path in call["survey"]["large"]:
        if any(path.startswith(target + "/") for _, target, _ in mounts):
            problems.append("%s: %s is too large to be recognised by its hash" % (label, path))
    for where, source in sorted(must.items()):
        ok = seen.get(where) == digest(source)
        lines.append("  %-36s %s" % (where, "as given" if ok else "MISSING OR CHANGED"))
        if not ok:
            problems.append("%s: %s is not the file the attempt was given, so the list proves nothing" % (label, where))
    withheld = withheld_files(bench, given, previous, problems, label)
    lines.append("  %d withheld files were looked for" % len(withheld))
    for path, value in sorted(seen.items()):
        if value in withheld:
            problems.append("%s: withheld: %s is readable at %s" % (label, withheld[value], path))

    values = {key: value for key, value in call["environment_values"].items() if not key.startswith("STAGE0_STUB_")}
    given_text = {"prompt": call["stdin"], "arguments": "\n".join(call["argv"]),
                  "environment": "\n".join("%s=%s" % pair for pair in sorted(values.items()))}
    for part, text in sorted(given_text.items()):
        for phrase in phrases:
            if phrase.lower() in text.lower():
                problems.append("%s: the %s holds the withheld text %r" % (label, part, phrase))
    table = call["mountinfo"] or ""
    if not table:
        problems.append("%s: the stand-in could not read the mount table" % label)
    given_text["mount table"] = table
    identifiers = sorted(set(run_reviews.host_identifiers() + [str(run_reviews.CHECKOUT).lower()]))
    for part, text in sorted(given_text.items()):
        if any(identifier in text.lower() for identifier in identifiers):
            problems.append("%s: the %s names the host" % (label, part))
    scanned = 0
    for source, _, _ in mounts:
        for path in files_under(source):
            scanned += 1
            data = path.read_bytes().lower()
            if any(identifier.encode("utf-8") in data for identifier in identifiers):
                inside = path.relative_to(directory) if directory in path.parents else path.name
                problems.append("%s: the mounted file %s names the host" % (label, inside))
    lines.append("  %d files in %d mounted directories, the prompt, the arguments, the environment and the "
                 "mount table were searched for %d names of the host" % (scanned, len(mounts), len(identifiers)))

    expected = bare | set(target for _, target, _ in mounts)
    actual = mount_points(table)
    if actual != expected:
        problems.append("%s: the mount table differs: extra %s, missing %s"
                        % (label, sorted(actual - expected), sorted(expected - actual)))
    lines.append("  mounts: %s" % " ".join(sorted(target for _, target, _ in mounts)))
    lines.append("  environment: %s" % " ".join(sorted(values)))


def withheld_texts(task_dir):
    meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
    texts = [mutant["description"] for mutant in meta.get("mutants", [])]
    if "seeded_bug" in meta:
        texts.append(meta["seeded_bug"]["description"])
    return list(WITHHELD_NAMES) + texts


def check(leak_kind=None):
    """(lines to print, problems, the attempts in order as (label, directory name), the planted hidden test)."""
    problems, lines, attempts = [], [], []
    head, _ = run_reviews.checkout_state()
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = run_reviews.checked_run_dir(str(Path(tmp) / "run"))
        (run_dir / "attempts").mkdir(parents=True)
        snapshot = run_reviews.take_snapshot(run_dir)
        bare = bare_mount_points(snapshot)
        bench = snapshot / "benchmarks" / "stage0"
        review_task = sorted(path for path in (bench / "tasks").iterdir() if path.name.startswith("t"))[0]
        planted_name = "tasks/%s/hidden_tests/test_%s" % (
            review_task.name, json.loads((review_task / "meta.json").read_text(encoding="utf-8"))["module"])
        author_task = sorted(path for path in (bench / "tasks").iterdir() if path.name.startswith("p"))[0]
        review_module = json.loads((review_task / "meta.json").read_text(encoding="utf-8"))["module"]
        author_module = json.loads((author_task / "meta.json").read_text(encoding="utf-8"))["module"]
        models = run_reviews.render_models("isolation-codex", "isolation-claude", bench)
        authors = run_reviews.render("authors.json", "isolation-codex", "isolation-claude", bench)["authors"]
        wrapper_files = files_under(snapshot / "dev-trio")

        def planted(attempt):
            """The file the self-test puts into this attempt, or None."""
            if leak_kind == "withheld":
                return review_task / "hidden_tests" / ("test_" + review_module)
            if leak_kind == "identifier":
                path = Path(tmp) / ("names-the-user-" + attempt)
                path.write_text("written by %s for %s\n" % (getpass.getuser(), attempt), encoding="utf-8")
                return path
            return None

        previous, order = [], 0

        for reviewer in sorted(run_reviews.REVIEWERS):
            order += 1
            directory = run_dir / "attempts" / ("a%03d" % order)
            directory.mkdir()
            label = "review by " + reviewer
            record = {"attempt": directory.name, "order": order, "role": "review", "task": review_task.name,
                      "task_class": "withheld", "reviewer": reviewer, "cli": "stub", "model_approved": "isolation",
                      "cli_version": "stub", "checkout": head, "image": IMAGE, "timeout_seconds": 300,
                      "process_exit": None, "timed_out": False}
            run_reviews.write_json(directory / "attempt.json", record)
            run_reviews.run_attempt(directory, record, review_task, models, IMAGE, 300, snapshot, True,
                                    {"review": REVIEW, "survey": True}, leak=planted(directory.name))
            must = {"/work/cfg/task.md": review_task / "task.md",
                    "/work/repo/" + review_module: review_task / "candidate" / review_module,
                    "/work/cfg/models.json": directory / "cfg" / "models.json",
                    "/opt/dev-trio/bin/ask-reviewer.sh": snapshot / "dev-trio" / "bin" / "ask-reviewer.sh"}
            given = set(digest(path) for path in [review_task / "task.md", directory / "cfg" / "models.json",
                                                  directory / "stub" / "cli", directory / "stub" / "behaviour.json"]
                        + files_under(review_task / "candidate") + wrapper_files)
            examine(label, directory, record, must, given, run_reviews.review_mounts(directory, snapshot, True),
                    withheld_texts(review_task), bench, previous, bare, problems, lines)
            attempts.append((label, directory.name))
            previous.append(directory)

        for author in sorted(authors):
            order += 1
            directory = run_dir / "attempts" / ("w%03d" % order)
            directory.mkdir()
            label = "author " + author
            record = {"attempt": directory.name, "order": order, "role": "author", "task": author_task.name,
                      "author": author, "cli": "stub", "model_approved": "isolation", "cli_version": "stub",
                      "checkout": head, "image": IMAGE, "timeout_seconds": 300, "process_exit": None,
                      "timed_out": False, "outcome": None}
            run_reviews.write_json(directory / "attempt.json", record)
            run_authors.run_attempt(directory, record, author_task, author_module, authors[author], IMAGE,
                                    300, 60, snapshot, True, {"survey": True}, leak=planted(directory.name))
            must = {"/work/repo/" + author_module: author_task / "base" / author_module}
            given = set(digest(path) for path in [directory / "stub" / "cli", directory / "stub" / "behaviour.json"]
                        + files_under(author_task / "base"))
            examine(label, directory, record, must, given, run_authors.author_mounts(directory, True),
                    withheld_texts(author_task), bench, previous, bare, problems, lines)
            attempts.append((label, directory.name))
            previous.append(directory)
    return lines, problems, attempts, planted_name


def self_test():
    ok = True
    for kind in ("withheld", "identifier"):
        _, problems, attempts, planted_name = check(kind)
        expected = []
        for label, name in attempts:
            where = "cfg/leak" if name.startswith("a") else "repo/leak"
            if kind == "withheld":
                expected.append("%s: withheld: %s is readable at /work/%s" % (label, planted_name, where))
            else:
                expected.append("%s: the mounted file %s names the host" % (label, where))
        passed = sorted(problems) == sorted(expected) and len(expected) == 4
        ok = ok and passed
        for problem in problems:
            print("  " + problem)
        print("self-test, planted %s file: %s" % (kind, "reported for each of the four attempts and nothing else"
                                                  if passed else "FAILED"))
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            return 0 if self_test() else 1
        lines, problems, _, _ = check()
    except run_reviews.Refused as refusal:
        print("check_isolation: %s" % refusal, file=sys.stderr)
        return 2
    print("\n".join(lines))
    for problem in problems:
        print("problem: " + problem)
    print("isolation check: %s" % ("FAILED" if problems else "passed"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
