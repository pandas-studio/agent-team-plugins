"""Setup shared by every runtime test."""

from __future__ import annotations

import os
import subprocess

import pytest

# Git's own list of the variables that select a repository or inject config.
REPOSITORY_VARS = subprocess.run(
    ["git", "rev-parse", "--local-env-vars"], check=True, capture_output=True, text=True
).stdout.split()


@pytest.fixture(autouse=True)
def isolated_git_config(monkeypatch):
    """Keep git away from the developer's config and the caller's repository.

    A global or system `commit.gpgSign` or `core.hooksPath` would otherwise fail
    a fixture commit before the code under test runs (#315), and an exported
    GIT_DIR would send that commit to the repository it names (#477).
    """
    for name in REPOSITORY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
