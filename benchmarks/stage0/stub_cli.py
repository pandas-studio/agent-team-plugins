#!/usr/bin/env python3
"""A stand-in for a reviewer CLI, for runs that must not call a model.

The runner points REVIEWER_CLI at a copy of this file. It reads the prompt on
stdin as codex and claude do, records what it was given, leaves a record of
"its" model under HOME as a real CLI leaves its own, and answers as the file
named by STAGE0_STUB_BEHAVIOUR says:

    review      text to answer with (written to --output-last-message too)
    rc          exit status (default 0)
    sleep       seconds to wait before answering (default 0)
    model       model to record instead of the one on the command line
    no_record   true to leave no record of the model
    write       {file name: text}: files to write in the working directory,
                as an author would
    survey      true to hash every readable file of the container up to
                2 MiB and put the list into the call record

The call record also holds the prompt, the arguments, the environment and the
mount table. Nothing is compared here: the runner's side knows what may be
visible, and this program is not told.
"""

import hashlib
import json
import os
import sys
import time


def model_argument(argv):
    for flag in ("-m", "--model"):
        if flag in argv and argv.index(flag) + 1 < len(argv):
            return argv[argv.index(flag) + 1]
    return None


def listing(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return None


def mounts():
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


LARGEST = 2 * 1024 * 1024


def survey():
    """Every readable regular file with its hash, and the ones too large to hash."""
    files, large = [], []
    for directory, names, entries in os.walk("/"):
        names[:] = [name for name in names if os.path.join(directory, name) not in ("/proc", "/sys", "/dev")]
        for name in entries:
            path = os.path.join(directory, name)
            try:
                if os.path.islink(path) or not os.path.isfile(path):
                    continue
                if os.path.getsize(path) > LARGEST:
                    large.append(path)
                    continue
                with open(path, "rb") as handle:
                    files.append([path, hashlib.sha256(handle.read()).hexdigest()])
            except OSError:
                continue
    return {"files": files, "large": large}


def main():
    argv = sys.argv[1:]
    prompt = sys.stdin.read()
    with open(os.environ["STAGE0_STUB_BEHAVIOUR"], encoding="utf-8") as handle:
        behaviour = json.load(handle)

    if not behaviour.get("no_record"):
        record_dir = os.path.join(os.environ["HOME"], ".stage0-stub")
        os.makedirs(record_dir, exist_ok=True)
        with open(os.path.join(record_dir, "session.json"), "w", encoding="utf-8") as handle:
            json.dump({"model": behaviour.get("model", model_argument(argv)),
                       "usage": {"input_characters": len(prompt)}}, handle)

    record = os.environ.get("STAGE0_STUB_RECORD")
    if record:
        with open(os.path.join(record, "call.json"), "w", encoding="utf-8") as handle:
            json.dump({"argv": argv, "stdin": prompt, "cwd": os.getcwd(),
                       "environment": sorted(os.environ), "environment_values": dict(os.environ),
                       "root": listing("/"), "work": listing("/work"), "mountinfo": mounts(),
                       "survey": survey() if behaviour.get("survey") else None}, handle)

    time.sleep(behaviour.get("sleep", 0))
    for name, text in behaviour.get("write", {}).items():
        with open(name, "w", encoding="utf-8") as handle:
            handle.write(text)
    review = behaviour.get("review", "")
    if "--output-last-message" in argv and behaviour.get("rc", 0) == 0:
        with open(argv[argv.index("--output-last-message") + 1], "w", encoding="utf-8") as handle:
            handle.write(review)
    sys.stdout.write(review)
    return behaviour.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main())
