#!/usr/bin/env python3
"""Run the tests/test_*.py modules as one of check.sh's two unittest parts.

    python3 scripts/root_tests.py dev|other [TESTS_DIR]

`dev` runs the modules in DEV_MODULES and `other` runs every other module, so
a new module joins `other` without an edit here. One process and one runner
per part, as `python3 -m unittest discover` would do for the whole directory.

The split exists because the whole directory ran within two minutes of the
30-minute CI step bound on macOS (#345). Measured locally on 16cc5fa, these
modules took 51.6% of the directory's time.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

DEV_MODULES = frozenset({
    "test_dev_trio_hosts",
    "test_research_diagnostics",
    "test_registry_jq_status",
    "test_registry_template_status",
    "test_capture_mode_once",
    "test_trio_models",
    "test_agy_denial_log",
})

USAGE = "usage: scripts/root_tests.py dev|other [TESTS_DIR]"


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or argv[1] not in ("dev", "other"):
        print(USAGE, file=sys.stderr)
        return 2
    start = Path(argv[2]) if len(argv) == 3 else Path(__file__).resolve().parent.parent / "tests"
    found = {path.stem for path in start.glob("test_*.py")}
    # A renamed or deleted module would otherwise move nothing and say nothing.
    stale = sorted(DEV_MODULES - found)
    if stale:
        print(f"root_tests.py: DEV_MODULES names modules not in {start}: {', '.join(stale)}",
              file=sys.stderr)
        return 2
    names = sorted(found & DEV_MODULES if argv[1] == "dev" else found - DEV_MODULES)
    loader = unittest.TestLoader()
    # discover per module, so each module's load_tests still runs. A module
    # that fails to import becomes a failing test, as under discover.
    suite = unittest.TestSuite(loader.discover(str(start), pattern=f"{name}.py") for name in names)
    # unittest.main turns on the default warning filter the same way.
    runner = unittest.TextTestRunner(warnings=None if sys.warnoptions else "default")
    result = runner.run(suite)
    if result.testsRun == 0 and not result.skipped:
        return 5   # unittest.main's code for a run that found no tests
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
