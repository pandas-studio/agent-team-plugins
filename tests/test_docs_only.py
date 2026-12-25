"""scripts/docs_only.py decides whether CI may skip the macOS jobs."""

import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

import git_isolation

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "docs_only.py"


class DocsOnlyTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        temporary = tempfile.TemporaryDirectory(prefix="docs only ")
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.write("dev-trio/bin/tool.sh", "echo\n")
        self.commit()
        self.git("checkout", "-q", "-b", "topic")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def write(self, path, text="text\n"):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def answer(self, *args):
        result = subprocess.run([sys.executable, str(SCRIPT), *(args or ("main",))], cwd=self.repo,
                                capture_output=True, text=True)
        return result.returncode, result.stdout

    def reset(self):
        self.git("checkout", "-q", "-B", "topic", "main")

    def test_listed_documents_are_documents(self):
        for path in ("README.md", "CONTRIBUTING.md", "LICENSE", "docs/configuration.md", "docs/한글.md",
                     "rfcs/0006-x.md", "ideas/README.md", "scenarios/README.md", "scenarios/01-bug-fix/README.md",
                     "scenarios/01-bug-fix/templates/case.json.template", "README.ko.md", "CHANGELOG.md",
                     "CODE_OF_CONDUCT.md", "SECURITY.md", ".github/PULL_REQUEST_TEMPLATE.md",
                     ".github/ISSUE_TEMPLATE/bug.yml", ".github/ISSUE_TEMPLATE/config.yml"):
            with self.subTest(path=path):
                self.reset()
                self.write(path)
                self.commit()
                self.assertEqual(self.answer(), (0, "true\n"))

    def test_anything_else_is_not(self):
        for path in ("dev-trio/README.md", "dev-trio/claude-skills/review/SKILL.md", "dev-trio/lib/pm.md",
                     "dev-trio/docs/x.md", "scripts/check.sh", ".github/workflows/ci.yml", "docs/build.sh",
                     "docs.md", "tests/README.md", "docs/a\nb.md",
                     "dev-trio/CHANGELOG.md", ".github/dependabot.yml", ".github/ISSUE_TEMPLATE/check.sh",
                     ".github/ISSUE_TEMPLATE/bin/bug.yml", ".github/workflows/SECURITY.md",
                     # Tests search the repository for files at such paths.
                     "docs/bin/example.template", "docs/codex-skills/example/SKILL.md",
                     "scenarios/bin/README.md", "scenarios/codex-skills/templates/SKILL.md"):
            with self.subTest(path=path):
                self.reset()
                self.write(path)
                self.write("README.md", path)
                self.commit()
                self.assertEqual(self.answer(), (0, "false\n"))

    def test_code_moved_or_deleted_is_a_code_change(self):
        for change in (("mv", "dev-trio/bin/tool.sh", "docs/tool.md"), ("rm", "-q", "dev-trio/bin/tool.sh")):
            with self.subTest(change=change[0]):
                self.reset()
                (self.repo / "docs").mkdir(exist_ok=True)
                self.write("README.md", change[0])
                self.git(*change)
                self.commit()
                self.assertEqual(self.answer(), (0, "false\n"))

    def test_a_listed_path_that_is_not_an_ordinary_file_is_not_a_document(self):
        self.git("checkout", "-q", "main")
        self.write("README.md")
        self.commit()
        readme = self.repo / "README.md"

        def link():
            readme.unlink()
            readme.symlink_to("dev-trio/bin/tool.sh")

        def submodule():
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True,
                                  capture_output=True, text=True).stdout.strip()
            self.git("update-index", "--add", "--cacheinfo", f"160000,{head},docs/example.md")

        for change in (link, lambda: readme.chmod(0o755), submodule):
            with self.subTest(change=change.__name__):
                self.git("checkout", "-q", "-f", "-B", "topic", "main")
                change()
                if change is not submodule:
                    self.git("add", "-A")
                self.git("commit", "-q", "-m", "change")
                self.assertEqual(self.answer(), (0, "false\n"))

    def test_replacing_or_deleting_one_that_was_not_an_ordinary_file_is_not_a_document_change(self):
        self.git("checkout", "-q", "main")
        self.write("README.md")
        (self.repo / "README.md").chmod(0o755)
        (self.repo / "LICENSE").symlink_to("README.md")
        self.commit()
        for change in (lambda: (self.repo / "README.md").chmod(0o644), lambda: (self.repo / "LICENSE").unlink()):
            with self.subTest():
                self.git("checkout", "-q", "-f", "-B", "topic", "main")
                change()
                self.commit()
                self.assertEqual(self.answer(), (0, "false\n"))

    def test_a_name_that_is_not_utf_8_is_read_and_is_not_an_error(self):
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.repo, input=b"x\n",
                              check=True, capture_output=True).stdout.strip()
        # Through the index: macOS refuses to create such a file.
        subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo", b"100644," + blob + b",src/\xff.py"],
                       cwd=self.repo, check=True)
        self.git("commit", "-q", "-m", "change")
        self.assertEqual(self.answer(), (0, "false\n"))

    def test_only_the_branch_counts_not_what_main_gained(self):
        self.write("README.md")
        self.commit()
        self.git("checkout", "-q", "main")
        self.write("dev-trio/bin/other.sh")
        self.commit()
        self.git("checkout", "-q", "topic")
        self.assertEqual(self.answer(), (0, "true\n"))

    def test_no_change_is_not_a_document_change(self):
        self.assertEqual(self.answer(), (0, "false\n"))

    def test_an_unreadable_range_prints_no_answer(self):
        self.assertEqual(self.answer("no-such-ref"), (2, ""))
        self.assertEqual(self.answer(""), (2, ""))


class RequiredCheckTests(unittest.TestCase):
    """ci.yml's `macos` job, which the ruleset on main requires."""

    def job(self, name):
        text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        found = re.search(rf"^  {re.escape(name)}:\n((?:    .*\n|\n)+)", text + "\n", re.M)
        self.assertIsNotNone(found, name)
        return found[1]

    def test_it_always_runs_and_waits_for_the_decision_and_the_parts(self):
        # A skipped required check does not block a merge.
        self.assertIn("    if: always()\n", self.job("macos"))
        self.assertIn("    needs: [changes, macos-part]\n", self.job("macos"))
        self.assertIn("    needs: changes\n    if: needs.changes.outputs.docs_only != 'true'\n",
                      self.job("macos-part"))

    def test_it_passes_only_when_the_parts_passed_or_only_documents_changed(self):
        job = self.job("macos")
        # The script is the block indented deeper than its `run:` key.
        step = re.search(r"^( +)run: \|\n((?:\1  .*\n|\n)+)", job, re.M)
        self.assertIsNotNone(step)
        script = textwrap.dedent(step[2])
        passed = set()
        for changes in ("success", "failure", "cancelled", "skipped"):
            for docs_only in ("true", "false", ""):
                for parts in ("success", "failure", "cancelled", "skipped", "abandoned"):
                    result = subprocess.run(
                        ["bash", "-e", "-c", script], capture_output=True,
                        env={"PATH": os.environ["PATH"], "CHANGES_RESULT": changes, "DOCS_ONLY": docs_only,
                             "PARTS_RESULT": parts})
                    if result.returncode == 0:
                        passed.add((changes, docs_only, parts))
        self.assertEqual(passed, {("success", "true", "skipped"), ("success", "true", "success"),
                                  ("success", "false", "success"), ("success", "", "success")})


if __name__ == "__main__":
    unittest.main()
