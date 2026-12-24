#!/usr/bin/env python3
"""The two API keys of a run that calls models: where they come from and where they must not end up.

The repository owner makes one key per vendor for this benchmark alone, with a
spending limit, stores it in the macOS keychain and revokes it after the run:

    credentials.py store codex
    credentials.py store claude

This asks for the key without showing it and reads it back. (The prompt of
`security` itself cuts a key after 128 characters without a word, and OpenAI's
are longer.) A runner reads a key when it starts and hands it to that CLI's
containers in one environment variable. `docker run` gets the variable's name
on its command line and the value through its own environment, so neither that
command line nor a record the runner writes holds it. Codex reads CODEX_API_KEY without
writing an auth.json.

As soon as an attempt's container is gone, search() looks for the key in
everything it left, before anything else reads it. It finds the key as it was
given, not an encoded or a divided one. An attempt the runner did not finish
was perhaps not searched; this does it by hand, with both keys:

    credentials.py search DIRECTORY
"""

import getpass
import os
import re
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
    wrong = why_no_key(cli, key)
    if wrong:
        raise Missing("the keychain item %s holds %s" % (service, wrong))
    return key


def why_no_key(cli, text):
    """None, or what text is instead of an API key of that CLI's vendor."""
    # A short or odd value is a slip of the hand, and searching for it would match anything.
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", text):
        return "no API key"
    if text.startswith("sk-ant-") != (cli == "claude"):
        return "a key of the other vendor"
    return None


def store(cli):
    key = getpass.getpass("API key for %s (not shown): " % cli).strip()
    wrong = why_no_key(cli, key)
    if wrong:
        raise Missing("what was typed is %s; nothing was stored" % wrong)
    # Through stdin: an argument would show in the process list.
    done = subprocess.run(["security", "-i"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
                          input=("add-generic-password -U -a stage0 -s %s -w %s\n" % (SERVICES[cli], key)).encode("ascii"))
    if done.returncode != 0 or read(cli) != key:
        raise Missing("the keychain did not keep the key as it was typed")
    return "stored %s, %d characters" % (SERVICES[cli], len(key))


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
    storing = len(argv) == 2 and argv[0] == "store" and argv[1] in VARIABLES
    if not storing and not (len(argv) == 2 and argv[0] == "search" and os.path.isdir(argv[1])):
        print("usage: credentials.py store codex|claude, or credentials.py search DIRECTORY", file=sys.stderr)
        return 2
    try:
        if storing:
            print(store(argv[1]))
            return 0
        found = {cli: search(argv[1], read(cli)) for cli in sorted(VARIABLES)}
    except Missing as missing:
        print("credentials: %s" % missing, file=sys.stderr)
        return 2
    for cli, result in found.items():
        print("%s: %s" % (cli, result))
    return 0 if set(found.values()) == {CLEAN} else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
