"""Setup shared by every runtime test."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def isolated_git_config(monkeypatch):
    """Keep git away from the developer's global and system config (#315).

    A `commit.gpgSign` or `core.hooksPath` there would otherwise fail a fixture
    commit before the code under test runs.
    """
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
