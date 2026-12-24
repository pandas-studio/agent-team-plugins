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

After an attempt found_in() looks for the key in everything the attempt left.
It finds the key as it was given, not an encoded or a divided one.
"""

import os
import stat
import subprocess
from pathlib import Path

VARIABLES = {"codex": "CODEX_API_KEY", "claude": "ANTHROPIC_API_KEY"}
SERVICES = {"codex": "stage0-benchmark-codex", "claude": "stage0-benchmark-claude"}
CHUNK = 1024 * 1024


class Missing(Exception):
    """No usable key; the message names the keychain item and never holds what was read."""


def read(cli):
    service = SERVICES[cli]
    try:
        done = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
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
    """Paths under directory whose name or content holds key, and those that could not be read.

    No link is followed: a container wrote these files.
    """
    needle, found = key.encode("ascii"), []

    def unreadable(error):
        found.append("%s (could not be read)" % os.path.relpath(error.filename, str(directory)))

    for parent, names, files in os.walk(str(directory), onerror=unreadable, followlinks=False):
        for name in sorted(names + files):
            path = os.path.join(parent, name)
            shown = os.path.relpath(path, str(directory))
            if key in shown:
                found.append(shown.replace(key, "<the key>"))
                continue
            try:
                mode = os.lstat(path).st_mode
                if stat.S_ISLNK(mode):
                    if needle in os.fsencode(os.readlink(path)):
                        found.append(shown)
                elif stat.S_ISREG(mode) and _holds(Path(path), needle):
                    found.append(shown)
            except OSError:
                found.append("%s (could not be read)" % shown)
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
