#!/usr/bin/env python3
"""Run the tests/test_*.py modules as one of check.sh's two unittest parts.

    python3 scripts/root_tests.py dev|other [TESTS_DIR]

Both parts discover the whole directory as `python3 -m unittest discover -s
TESTS_DIR -p 'test_*.py'` does, packages included, then keep the modules of
their own part: `dev` the top-level modules in DEV_MODULES, `other` every
other module, so a new module joins `other` without an edit here.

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


class _ModuleLoader(unittest.TestLoader):
    """A loader that remembers which module each discovered suite came from.

    discover returns one suite per module, after that module's load_tests.
    The module is told by the suite, not by a test's class: a module can
    run a TestCase class it imported from another module.
    """

    def __init__(self):
        super().__init__()
        self._names: dict[int, str] = {}
        self._suites: list[unittest.TestSuite] = []   # keeps each id() valid

    def loadTestsFromModule(self, module, *args, **kwargs):
        suite = super().loadTestsFromModule(module, *args, **kwargs)
        self._names[id(suite)] = module.__name__
        self._suites.append(suite)
        return suite

    def name_of(self, suite) -> str | None:
        if id(suite) in self._names:
            return self._names[id(suite)]
        # A module that failed to import, or raised SkipTest, is one test that
        # unittest.loader made and named after the module.
        tests = list(suite)
        if len(tests) == 1 and type(tests[0]).__module__ == "unittest.loader":
            return tests[0]._testMethodName
        return None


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
    loader = _ModuleLoader()
    wanted = argv[1] == "dev"
    suite = unittest.TestSuite(
        module for module in loader.discover(str(start), pattern="test_*.py")
        if (loader.name_of(module) in DEV_MODULES) == wanted)
    # unittest.main turns on the default warning filter the same way.
    runner = unittest.TextTestRunner(warnings=None if sys.warnoptions else "default")
    result = runner.run(suite)
    if result.testsRun == 0 and not result.skipped:
        return 5   # unittest.main's code for a run that found no tests
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
