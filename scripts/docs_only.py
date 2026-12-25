#!/usr/bin/env python3
"""Print `true` when HEAD changes only documents that nothing runs or tests.

    python3 scripts/docs_only.py BASE

CI skips the macOS jobs of such a pull request (.github/workflows/ci.yml): a
hosted macOS runner is often not available, and these files cannot change what
those jobs check. The changes are the ones since merge-base(BASE, HEAD).

DOCUMENTS below names what counts, by the layout these files have. A Markdown
file inside a plugin does not count: a SKILL.md, a role prompt or a policy is
part of the program. The patterns are narrow because some tests search the
whole repository, for skills and for Bash files in a bin/ directory. A listed
path counts only while it is an ordinary file: a link, an executable or a
submodule there is not a document. Anything else prints `false`, and so does a
range with no change.

Exit 0: `true` or `false` was printed. Exit 2: the changes could not be read.
"""

from __future__ import annotations

import re
import subprocess
import sys

DOCUMENTS = re.compile(
    r"README(?:\.ko)?\.md|CHANGELOG\.md|CODE_OF_CONDUCT\.md|CONTRIBUTING\.md|SECURITY\.md|LICENSE"
    r"|\.github/PULL_REQUEST_TEMPLATE\.md|\.github/ISSUE_TEMPLATE/[^/\n]+\.yml"
    r"|(?:docs|ideas|rfcs)/[^/\n]+\.md"
    r"|scenarios/(?:[0-9]{2}-[^/\n]+/)?README\.md"
    r"|scenarios/[0-9]{2}-[^/\n]+/templates/[^/\n]+\.(?:md|template)")
# An ordinary file, or none on that side of the change.
MODES = frozenset({"100644", "000000"})


def is_document(change: tuple[str, str, str]) -> bool:
    old_mode, new_mode, path = change
    return {old_mode, new_mode} <= MODES and DOCUMENTS.fullmatch(path) is not None


def changes(base: str) -> list[tuple[str, str, str]]:
    """(old mode, new mode, path) of each change since merge-base(base, HEAD)."""
    # --no-renames: a file moved into docs/ must show where it came from.
    result = subprocess.run(
        ["git", "diff", "--raw", "--no-renames", "--ignore-submodules=none", "-z",
         "--end-of-options", f"{base}...HEAD", "--"],
        capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    # ":<old mode> <new mode> <old id> <new id> <status>" NUL "<path>" NUL ...
    fields = result.stdout.decode("utf-8", "surrogateescape").split("\0")
    if fields.pop() != "" or len(fields) % 2:
        raise RuntimeError("unexpected `git diff --raw` output")
    found = []
    for meta, path in zip(fields[::2], fields[1::2]):
        modes = re.fullmatch(r":(\d{6}) (\d{6}) [0-9a-f]+ [0-9a-f]+ [A-Z]\d*", meta)
        if modes is None:
            raise RuntimeError(f"unexpected `git diff --raw` record: {meta!r}")
        found.append((modes[1], modes[2], path))
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0]:
        print("usage: scripts/docs_only.py BASE", file=sys.stderr)
        return 2
    try:
        found = changes(argv[0])
    except (OSError, RuntimeError) as exc:
        print(f"docs_only: git failed: {exc}", file=sys.stderr)
        return 2
    print("true" if found and all(map(is_document, found)) else "false")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
