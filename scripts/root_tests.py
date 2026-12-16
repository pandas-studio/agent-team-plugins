"""Run the tests/test_*.py modules as one of check.sh's unittest parts.

    PYTHONPATH=scripts python3 -m root_tests dev|debate|other [TESTS_DIR]

Each part is `python3 -m unittest discover -s TESTS_DIR -p 'test_*.py'`, run
by unittest's own command line, with one change: after discovery, only the
modules of this part are kept. `dev` keeps the top-level modules in
DEV_MODULES, `debate` those in DEBATE_MODULES, and `other` every other
module, so a new module joins `other` without an edit here. Started with -m,
like unittest itself, so Python sets the import path by the same rules.

The split exists because the whole directory ran within two minutes of the
30-minute CI step bound on macOS (#345). Measured locally on 16cc5fa, the
DEV_MODULES took 51.6% of the directory's time. DEBATE_MODULES left `other`
when the log directory checks (#373) made test_debate_conductor_hosts take
812 s instead of 383 s locally and `other` hit the bound on CI (30m44s).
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

DEBATE_MODULES = frozenset({
    "test_debate_conductor_hosts",
})

# The parts that list their modules; `other` is every module none of them lists.
LISTED = {"dev": DEV_MODULES, "debate": DEBATE_MODULES}

USAGE = "usage: PYTHONPATH=scripts python3 -m root_tests dev|debate|other [TESTS_DIR]"


class ModuleLoader(unittest.TestLoader):
    """unittest's loader, remembering which module each suite came from.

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


class PartProgram(unittest.TestProgram):
    """unittest's command line, keeping one part of the discovered modules.

    Only the outermost result is filtered: discover returns one suite per
    module, after that module's load_tests, and whatever a load_tests added
    stays with its module.
    """

    def __init__(self, part: str, **kwargs):
        self._part = part
        super().__init__(**kwargs)

    def keeps(self, name) -> bool:
        if self._part in LISTED:
            return name in LISTED[self._part]
        return not any(name in modules for modules in LISTED.values())

    def createTests(self, *args, **kwargs):
        super().createTests(*args, **kwargs)
        loader = self.testLoader
        self.test = loader.suiteClass(
            module for module in self.test if self.keeps(loader.name_of(module)))


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3) or argv[1] not in (*LISTED, "other"):
        print(USAGE, file=sys.stderr)
        return 2
    start = Path(argv[2]) if len(argv) == 3 else Path(__file__).resolve().parent.parent / "tests"
    found = {path.stem for path in start.glob("test_*.py")}
    # A renamed or deleted module would otherwise move nothing and say nothing.
    for part, modules in LISTED.items():
        stale = sorted(modules - found)
        if stale:
            print(f"root_tests: the {part} part names modules not in {start}: {', '.join(stale)}",
                  file=sys.stderr)
            return 2
    # A module in two lists would run twice.
    both = sorted(DEV_MODULES & DEBATE_MODULES)
    if both:
        print(f"root_tests: modules in more than one part: {', '.join(both)}", file=sys.stderr)
        return 2
    PartProgram(argv[1], module=None, testLoader=ModuleLoader(),
                argv=["python3 -m unittest", "discover", "-s", str(start), "-p", "test_*.py"])
    return 0   # TestProgram exits on its own


if __name__ == "__main__":
    sys.exit(main(sys.argv))
