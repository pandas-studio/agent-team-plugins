#!/usr/bin/env python3
"""The two API keys of a run that calls models: where they come from and where they must not end up.

The repository owner makes one key per vendor for this benchmark alone, with a
spending limit, stores it in the macOS keychain and revokes it after the run:

    security add-generic-password -a stage0 -s stage0-benchmark-codex -w
    security add-generic-password -a stage0 -s stage0-benchmark-claude -w

(`-w` as the last word makes `security` ask for the key, so it is in no shell
history.) A runner reads a key when it starts and hands it to that CLI's
containers in one environment variable. `docker run` gets the variable's name
on its command line and the value through its own environment, so neither that
command line nor a record the runner writes holds it. Codex reads CODEX_API_KEY without
writing an auth.json.

As soon as an attempt's container is gone, search() looks for the key in
everything it left, before anything else reads it. It finds the key as it was
given, not an encoded or a divided one. An attempt the runner did not finish
was perhaps not searched; this does it by hand, with both keys:

    credentials.py DIRECTORY
"""

import os
import subprocess
import sys
import tempfile
import time

VARIABLES = {"codex": "CODEX_API_KEY", "claude": "ANTHROPIC_API_KEY"}
SERVICES = {"codex": "stage0-benchmark-codex", "claude": "stage0-benchmark-claude"}
CHUNK = 1024 * 1024
# An attempt leaves some megabytes. More than this is not searched, and said to be so.
MOST_BYTES = 1024 * 1024 * 1024
MOST_SECONDS = 120
CLEAN = "not found"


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
    if key.startswith("sk-ant-") != (cli == "claude"):
        raise Missing("the keychain item %s holds a key of the other vendor" % service)
    return key


def search(directory, key):
    """CLEAN, or in words that the key was found or that not everything could be searched.

    tar turns the whole tree into one stream: names, link targets and contents, without
    following a link or opening a pipe. Nothing it prints is passed on, because a name may
    hold a key. Any warning means that something is missing from the stream.
    """
    needle, kept, size = key.encode("ascii"), b"", 0
    deadline = time.monotonic() + MOST_SECONDS
    with tempfile.TemporaryFile() as warnings:
        tar = subprocess.Popen(["tar", "--format", "gnutar", "--no-xattrs", "--no-acls", "--no-mac-metadata",
                                "-cf", "-", "-C", str(directory), "."],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=warnings)
        try:
            while True:
                data = tar.stdout.read(CHUNK)
                if not data:
                    break
                if needle in kept + data:
                    return "the key was found"
                kept = (kept + data)[-(len(needle) - 1):]
                size += len(data)
                if size > MOST_BYTES or time.monotonic() > deadline:
                    return "not searched to the end: too large"
            if tar.wait() != 0 or warnings.seek(0, os.SEEK_END):
                return "not searched to the end: something could not be read"
            return CLEAN
        finally:
            tar.kill()
            tar.stdout.close()
            tar.wait()


def main(argv):
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        print("usage: credentials.py DIRECTORY", file=sys.stderr)
        return 2
    try:
        found = {cli: search(argv[0], read(cli)) for cli in sorted(VARIABLES)}
    except Missing as missing:
        print("credentials: %s" % missing, file=sys.stderr)
        return 2
    for cli, result in found.items():
        print("%s: %s" % (cli, result))
    return 0 if set(found.values()) == {CLEAN} else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
