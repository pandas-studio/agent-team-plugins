"""Checks of withheld.py with made-up files; the real withheld files are not needed.

Run: python3 -m unittest benchmarks/stage0/test_withheld.py
"""

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import withheld  # noqa: E402

KEPT = "0" * 64 + "  t01-x/meta.json\n"


class Write(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = self.root / "withheld.sha256"
        self.manifest.write_text(KEPT, encoding="utf-8")
        patch = mock.patch.object(withheld, "MANIFEST", self.manifest)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, *argv):
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(io.StringIO()):
            return withheld.main(list(argv)), said.getvalue()

    def files(self, names):
        held = self.root / "held"
        for name in names:
            (held / name).parent.mkdir(parents=True, exist_ok=True)
            (held / name).write_text("x = 1\n", encoding="utf-8")
        return held

    def empty(self):
        (self.root / "held").mkdir()
        return self.root / "held"

    def test_a_directory_that_cannot_be_the_withheld_files_leaves_the_list_alone(self):
        rows = [
            ("missing", lambda: self.root / "nowhere", "holds no file to list"),
            ("empty", self.empty, "holds no file to list"),
            ("a file outside a task", lambda: self.files(["stray.py", "t01-x/meta.json"]),
             "stray.py is not a withheld part of a task"),
            ("a file outside the withheld parts", lambda: self.files(["t01-x/candidate/a.py"]),
             "t01-x/candidate/a.py is not a withheld part of a task"),
            ("a file below meta.json", lambda: self.files(["t01-x/meta.json/extra.py"]),
             "t01-x/meta.json/extra.py is not a withheld part of a task"),
            ("a file where the hidden tests' directory belongs", lambda: self.files(["t01-x/hidden_tests"]),
             "t01-x/hidden_tests is not a withheld part of a task"),
        ]
        for name, make, reason in rows:
            with self.subTest(name):
                status, said = self.run_main("write", str(make()))
                self.assertEqual(status, 1)
                self.assertIn(reason, said)
                self.assertEqual(self.manifest.read_text(encoding="utf-8"), KEPT)
                self.assertEqual(sorted(path.name for path in self.root.iterdir() if path.is_file()),
                                 ["withheld.sha256"])
                if (self.root / "held").exists():
                    shutil.rmtree(str(self.root / "held"))

    def test_the_list_is_written_from_a_directory_of_withheld_parts(self):
        held = self.files(["t01-x/meta.json", "t01-x/hidden_tests/test_a.py", "t02-y/reference/a.py"])
        status, _ = self.run_main("write", str(held))
        self.assertEqual(status, 0)
        self.assertEqual(sorted(withheld.manifest(self.manifest)),
                         ["t01-x/hidden_tests/test_a.py", "t01-x/meta.json", "t02-y/reference/a.py"])
        self.assertEqual(withheld.verify(held, self.manifest), [])
        self.assertEqual([path.name for path in self.root.iterdir() if path.is_file()], ["withheld.sha256"])
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()
