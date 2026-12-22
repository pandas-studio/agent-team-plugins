"""A UTF-8 locale to run a script under, for tests of byte handling (#304).

Imported by the test modules (not itself a test module), as process_group.py is.
"""

import os
import sys

import process_group


def utf8_locale():
    """The name of a UTF-8 locale this machine has. None found is an error, not a skip:
    a run under the C locale alone cannot show what these tests are for."""
    names = ("en_US.UTF-8",) if sys.platform == "darwin" else ("en_US.UTF-8", "C.UTF-8")
    for name in names:
        charmap = process_group.run(["locale", "charmap"], env=os.environ | {"LC_ALL": name},
                                    capture_output=True, timeout=15).stdout.strip()
        if charmap == b"UTF-8":
            return name
    raise AssertionError(f"no UTF-8 locale here (tried {', '.join(names)})")
