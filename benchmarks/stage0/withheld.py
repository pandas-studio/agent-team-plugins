#!/usr/bin/env python3
"""The parts of the tasks that stay unpublished until the stage 0 run is over.

    withheld.py check [DIR]    exit 0 when DIR holds exactly the files that withheld.sha256 lists
    withheld.py write [DIR]    write withheld.sha256 from the files in DIR; refused, and the list kept,
                               when DIR is missing, empty or holds a file that is no withheld part

A task's hidden tests, its reference solution and its meta.json (class,
seeded bug, mutants) say what a reviewer must not know. This repository is
public and a real attempt has the network, so those files are kept out of it
until the run is over. withheld.sha256 lists their hashes: it fixes what they
are before the run and lets anyone check them once they are published.

DIR mirrors tasks/: DIR/<task>/meta.json, DIR/<task>/hidden_tests/...,
DIR/<task>/reference/.... By default it is the directory `withheld` beside
this file, which Git ignores. The runners copy it over the tasks in their
snapshot after checking it against the list.
"""

import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT = HERE / "withheld"
MANIFEST = HERE / "withheld.sha256"
PARTS = ("meta.json", "hidden_tests", "reference")


def listing(directory):
    """{path below directory: sha256} of its regular files."""
    found = {}
    for path in sorted(Path(directory).rglob("*")):
        if path.is_file() and not path.is_symlink() and "__pycache__" not in path.parts:
            found[path.relative_to(directory).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def manifest(path=MANIFEST):
    listed = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if name:
            listed[name] = digest
    return listed


def verify(directory=DEFAULT, path=MANIFEST):
    """What is wrong with directory as the withheld files; an empty list when nothing is."""
    directory = Path(directory)
    if not directory.is_dir():
        return ["%s is not there: the withheld task files are needed for this" % directory]
    listed, found = manifest(path), listing(directory)
    problems = ["%s is not listed" % name for name in sorted(set(found) - set(listed))]
    problems += ["%s is missing" % name for name in sorted(set(listed) - set(found))]
    problems += ["%s differs from the list" % name for name in sorted(set(listed) & set(found))
                 if listed[name] != found[name]]
    problems += misplaced(listed)
    return problems


def misplaced(names):
    """A line for each name that is not <task>/meta.json or a file below <task>/hidden_tests or <task>/reference."""
    problems = []
    for name in sorted(names):
        parts = name.split("/")
        # <task>/meta.json is a file; the other two parts are directories with files in them.
        if ".." in parts or not (parts[1:] == [PARTS[0]] or (len(parts) >= 3 and parts[1] in PARTS[1:])):
            problems.append("%s is not a withheld part of a task" % name)
    return problems


def overlay(directory, tasks_dir):
    """Copy the withheld files over tasks_dir, each into the task it belongs to."""
    for name in sorted(listing(directory)):
        task = Path(tasks_dir) / name.split("/")[0]
        if not task.is_dir():
            raise ValueError("%s belongs to a task that %s does not hold" % (name, tasks_dir))
        target = Path(tasks_dir) / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(str(Path(directory) / name), str(target))


def merged(destination, directory=DEFAULT, tasks_dir=HERE / "tasks"):
    """destination: the published tasks with the withheld files added. Raises ValueError when they do not check."""
    problems = verify(directory)
    if problems:
        raise ValueError("; ".join(problems))
    shutil.copytree(str(tasks_dir), str(destination))
    overlay(directory, destination)
    return Path(destination)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("check", "write") or len(argv) > 2:
        print(__doc__.strip().split("\n\n")[1], file=sys.stderr)
        return 2
    directory = Path(argv[1]) if len(argv) == 2 else DEFAULT
    if argv[0] == "write":
        # The list is committed and is what every later check trusts: a directory that is
        # missing, empty or holds something else must not replace it.
        found = listing(directory) if directory.is_dir() else {}
        problems = misplaced(found) if found else ["%s holds no file to list" % directory]
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            print("%s was left as it is" % MANIFEST.name, file=sys.stderr)
            return 1
        descriptor, temporary = tempfile.mkstemp(prefix=MANIFEST.name + ".", dir=str(MANIFEST.parent))
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write("".join("%s  %s\n" % (found[name], name) for name in sorted(found)))
            os.chmod(temporary, 0o644)
            os.replace(temporary, str(MANIFEST))
        except BaseException:
            if os.path.exists(temporary):
                os.unlink(temporary)
            raise
        print("%d files listed in %s" % (len(found), MANIFEST.name))
        return 0
    problems = verify(directory)
    for problem in problems:
        print(problem)
    print("%s: %s" % (directory, "does not match withheld.sha256" if problems
                      else "%d files, all as listed" % len(manifest())))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
