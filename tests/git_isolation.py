"""Keep git in test fixtures away from the developer's git config (#315).

A global or system `commit.gpgSign` or `core.hooksPath` would otherwise fail
a fixture commit before the code under test runs.
"""

import os
from unittest import mock

# Git reads neither the global nor the system config file (Git 2.32 or newer).
ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def isolate(case):
    """Call from setUp, before the first git command or copy of os.environ.

    Covers the fixture's own git and whatever the test starts with that
    environment; a cleanup restores it.
    """
    patcher = mock.patch.dict(os.environ, ENV)
    patcher.start()
    case.addCleanup(patcher.stop)
