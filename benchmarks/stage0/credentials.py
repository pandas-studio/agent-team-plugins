#!/usr/bin/env python3
"""The two API keys of a run that calls models: where they come from and where they must not end up.

The repository owner makes one key per vendor for this benchmark alone, with a
spending limit, stores it in the macOS keychain and revokes it after the run:

    security add-generic-password -a stage0 -s stage0-benchmark-codex -w
    security add-generic-password -a stage0 -s stage0-benchmark-claude -w

(`-w` as the last word makes `security` ask for the key, so it is in no shell
history.) A runner reads a key when it starts and hands it to that CLI's
containers in one environment variable. `docker run` gets the variable's name
on its command line and the value through its own environment, so no process
list and no record of an attempt holds it. Codex reads CODEX_API_KEY without
writing an auth.json.

As soon as an attempt's container is gone, found_in() looks for the key in
everything it left, before anything else reads it. It finds the key as it was
given, not an encoded or a divided one. An attempt the runner did not finish
was perhaps not searched; this does it by hand, with both keys:

    credentials.py DIRECTORY
"""

import os
import stat
import subprocess
import sys

VARIABLES = {"codex": "CODEX_API_KEY", "claude": "ANTHROPIC_API_KEY"}
SERVICES = {"codex": "stage0-benchmark-codex", "claude": "stage0-benchmark-claude"}
CHUNK = 1024 * 1024
# An attempt leaves some megabytes. More than this is not searched, and said to be so.
MOST_BYTES = 1024 * 1024 * 1024
MOST_ENTRIES = 200000


class Missing(Exception):
    """No usable key; the message names the keychain item and never holds what was read."""


def read(cli):
    service = SERVICES[cli]
    try:
        done = subprocess.run(["security", "find-generic-password", "-a", "stage0", "-s", service, "-w"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Missing("the keychain could not be asked for %s: %s" % (service, type(error).__name__))
    if done.returncode != 0:
        raise Missing("the keychain gave no item %s (exit %d); see credentials.py" % (service, done.returncode))
    key = done.stdout.decode("ascii", "replace").rstrip("\n")
    # A short or odd value is a slip of the hand, and searching for it would match anything.
    if len(key) < 20 or not all("!" <= letter <= "~" for letter in key):
        raise Missing("the keychain item %s does not hold an API key" % service)
    return key


def found_in(directory, key):
    """Paths under directory whose name or content holds key, and what could not be searched.

    No link is followed, no path is reported with the key in it, and the search is bounded:
    a container wrote these files.
    """
    needle, found, entries, budget = key.encode("ascii"), [], 0, MOST_BYTES

    def report(path, why=""):
        shown = os.fsencode(os.path.relpath(path, str(directory))).decode("utf-8", "backslashreplace")
        found.append(shown.replace(key, "<the key>") + why)

    for parent, names, files in os.walk(str(directory), followlinks=False,
                                        onerror=lambda error: report(error.filename, " (could not be read)")):
        for name in sorted(names + files):
            path = os.path.join(parent, name)
            entries += 1
            if entries > MOST_ENTRIES:
                report(path, " (and what follows: too many files to search)")
                return found
            if key in name:
                report(path)
                continue
            try:
                state = os.lstat(path)
                if stat.S_ISLNK(state.st_mode):
                    if needle in os.fsencode(os.readlink(path)):
                        report(path)
                elif stat.S_ISREG(state.st_mode):
                    budget -= state.st_size
                    if budget < 0:
                        report(path, " (and what follows: too large to search)")
                        return found
                    if _holds(path, needle):
                        report(path)
            except OSError:
                report(path, " (could not be read)")
    return found


def _holds(path, needle):
    kept = b""
    with open(path, "rb") as handle:
        while True:
            data = handle.read(CHUNK)
            if not data:
                return False
            if needle in kept + data:
                return True
            kept = (kept + data)[-(len(needle) - 1):]


def main(argv):
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        print("usage: credentials.py DIRECTORY", file=sys.stderr)
        return 2
    try:
        found = {cli: found_in(argv[0], read(cli)) for cli in sorted(VARIABLES)}
    except Missing as missing:
        print("credentials: %s" % missing, file=sys.stderr)
        return 2
    for cli, paths in found.items():
        print("%s: %s" % (cli, "not found" if not paths else ", ".join(paths)))
    return 1 if any(found.values()) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
