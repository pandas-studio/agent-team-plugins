"""Keep git in test fixtures away from the developer's git config and repository.

A global or system `commit.gpgSign` or `core.hooksPath` would otherwise fail
a fixture commit before the code under test runs (#315). And `git -C <fixture>`
does not override an exported GIT_DIR, so fixtures would commit to and
reconfigure the repository it names (#477).
"""

import os
import subprocess
from unittest import mock

# Git reads neither the global nor the system config file (Git 2.32 or newer).
ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

# Git's own list of the variables that select a repository or inject config.
REPOSITORY_VARS = subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True,
                                 capture_output=True, text=True).stdout.split()


def isolate(case):
    """Call from setUp, before the first git command or copy of os.environ.

    Covers the fixture's own git and whatever the test starts with that
    environment; a cleanup restores it, removed variables included.
    """
    patcher = mock.patch.dict(os.environ, ENV)
    patcher.start()
    case.addCleanup(patcher.stop)
    for name in REPOSITORY_VARS:
        os.environ.pop(name, None)
