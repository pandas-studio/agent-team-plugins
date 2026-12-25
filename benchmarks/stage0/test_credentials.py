"""The API keys: read from the keychain, given to one container, looked for afterwards. No Docker, no real key.

Run: python3 -m unittest benchmarks/stage0/test_credentials.py
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import classify  # noqa: E402
import credentials  # noqa: E402
import run_authors  # noqa: E402
import run_reviews  # noqa: E402

KEY = "made-up-key-0123456789abcdef"


class Read(unittest.TestCase):
    def ask(self, output, status=0):
        done = subprocess.CompletedProcess([], status, stdout=output)
        with mock.patch.object(credentials.subprocess, "run", return_value=done) as run:
            return credentials.read("codex"), run

    def test_a_key_is_read_from_its_item(self):
        key, run = self.ask(KEY.encode() + b"\n")
        self.assertEqual(key, KEY)
        self.assertEqual(run.call_args[0][0], ["security", "find-generic-password", "-a", "stage0", "-s", "stage0-benchmark-codex", "-w"])

    def test_what_is_no_key_is_refused_without_being_shown(self):
        for output, status in ((b"", 44), (b"\n", 0), (b"short-secret\n", 0), (KEY.encode() + b" and more\n", 0),
                               (KEY.encode() + b"\nsecond line\n", 0), (KEY.encode() + b"\xc3\xa9\n", 0)):
            with self.assertRaises(credentials.Missing, msg=output) as caught:
                self.ask(output, status)
            self.assertIn("stage0-benchmark-codex", str(caught.exception))
            for shown in ("short-secret", KEY):
                self.assertNotIn(shown, str(caught.exception))

    def test_a_key_of_the_other_vendor_is_refused(self):
        for cli, key in (("codex", "sk-ant-" + KEY), ("claude", "sk-" + KEY)):
            done = subprocess.CompletedProcess([], 0, stdout=key.encode())
            with mock.patch.object(credentials.subprocess, "run", return_value=done), \
                    self.assertRaises(credentials.Missing, msg=cli) as caught:
                credentials.read(cli)
            self.assertIn("other vendor", str(caught.exception))
            self.assertNotIn(key, str(caught.exception))

    def test_a_key_is_stored_through_stdin_and_read_back(self):
        long = "sk-proj-" + "a1B2c3D4e5" * 16
        delete = ["security", "delete-generic-password", "-a", "stage0", "-s", "stage0-benchmark-codex"]
        for kept, status in ((long, 0), (long[:128], 2)):
            calls = []

            def security(command, **options):
                calls.append((command, options.get("input", b"").decode()))
                return subprocess.CompletedProcess(command, 0, stdout=kept.encode() + b"\n")
            with mock.patch.object(credentials.subprocess, "run", security), \
                    mock.patch.object(credentials.getpass, "getpass", return_value=long + "\n"), \
                    contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said):
                self.assertEqual(credentials.main(["store", "codex"]), status)
            self.assertEqual(calls[0], (["security", "-i"], "add-generic-password -U -a stage0 -s stage0-benchmark-codex -w %s\n" % long))
            self.assertNotIn(long[:20], said.getvalue() + " ".join(" ".join(command) for command, _ in calls))
            # what was not confirmed must not wait there for a runner
            self.assertEqual([command for command, _ in calls[2:]], [delete] if status else [])

    def test_a_write_that_fails_leaves_no_item_or_says_so(self):
        gone, left = "there is no item stage0-benchmark-codex now", "delete it by hand"
        for write in (1, OSError("x"), subprocess.TimeoutExpired("security", 1), KeyboardInterrupt()):
            for deletion, words in ((0, gone), (44, gone), (1, left), (OSError("x"), left)):
                outcomes = [write, deletion]

                def security(command, **options):
                    outcome = outcomes.pop(0)
                    if isinstance(outcome, BaseException):
                        raise outcome
                    return subprocess.CompletedProcess(command, outcome, stdout=b"")
                with mock.patch.object(credentials.subprocess, "run", security), \
                        mock.patch.object(credentials.getpass, "getpass", return_value=KEY), \
                        contextlib.redirect_stderr(io.StringIO()) as said:
                    self.assertEqual(credentials.main(["store", "codex"]), 2, (write, deletion))
                self.assertIn(words, said.getvalue(), (write, deletion))
                self.assertNotIn(KEY, said.getvalue(), (write, deletion))
                self.assertEqual(outcomes, [], (write, deletion))

    def test_a_prompt_that_would_show_the_key_or_is_left_stores_nothing(self):
        def shows(prompt):
            warnings.warn("Can not control echo on the terminal.", credentials.getpass.GetPassWarning)
            self.fail("the key was asked for all the same")
        for prompt, words in ((shows, "would show the key"), (EOFError(), "the prompt was left"),
                              (KeyboardInterrupt(), "the prompt was left")):
            with mock.patch.object(credentials.subprocess, "run") as run, \
                    mock.patch.object(credentials.getpass, "getpass", side_effect=prompt), \
                    contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual(credentials.main(["store", "codex"]), 2, words)
            self.assertIn(words, said.getvalue())
            run.assert_not_called()

    def test_what_is_no_key_is_not_stored(self):
        for typed in ("", "short", "sk-ant-" + KEY, KEY + " x", KEY + "\nfind-generic-password"):
            with mock.patch.object(credentials.subprocess, "run") as run, \
                    mock.patch.object(credentials.getpass, "getpass", return_value=typed), \
                    self.assertRaises(credentials.Missing, msg=typed):
                credentials.store("codex")
            run.assert_not_called()

    def test_no_security_program(self):
        with mock.patch.object(credentials.subprocess, "run", side_effect=FileNotFoundError("security")):
            with self.assertRaises(credentials.Missing):
                credentials.read("claude")


class Search(unittest.TestCase):
    FOUND = "the key was found"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_nothing_to_find(self):
        (self.root / "a").write_text("nothing " + KEY[:-1], encoding="utf-8")
        (self.root / "\ud55c\uae00 \u00e9").mkdir()
        os.mkfifo(str(self.root / "pipe"))
        self.assertEqual(credentials.search(self.root, KEY), credentials.CLEAN)

    def test_wherever_the_key_is(self):
        def content(root):
            (root / "db").write_bytes(b"\0\xff" + KEY.encode() + b"\0")

        def file_name(root):
            (root / ("log-" + KEY)).write_text("", encoding="utf-8")

        def long_path(root):
            deep = root / ("d" * 90) / ("e" * 90 + KEY)
            deep.mkdir(parents=True)

        def link(root):
            os.symlink("/nowhere/" + KEY, str(root / "link"))

        def sparse(root):
            with open(str(root / "sparse"), "wb") as handle:
                handle.seek(3 * credentials.CHUNK)
                handle.write(KEY.encode())
        for number, put in enumerate((content, file_name, long_path, link, sparse)):
            place = self.root / str(number)
            (place / "inside").mkdir(parents=True)
            put(place / "inside")
            self.assertEqual(credentials.search(place, KEY), self.FOUND, put.__name__)

    def test_across_two_reads(self):
        for chunk in range(len(KEY), 4 * len(KEY)):
            (self.root / "f").write_bytes(b"x" * 700 + KEY.encode() + b"y")
            with mock.patch.object(credentials, "CHUNK", chunk):
                self.assertEqual(credentials.search(self.root, KEY), self.FOUND, chunk)

    def test_a_link_is_not_followed(self):
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "outside").write_text(KEY, encoding="utf-8")
            os.symlink(other, str(self.root / "directory"))
            os.symlink(str(Path(other) / "outside"), str(self.root / "file"))
            self.assertEqual(credentials.search(self.root, KEY), credentials.CLEAN)

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_what_cannot_be_read_is_not_clean(self):
        for number, text in enumerate(("x", None)):  # an empty file hides nothing
            place = self.root / str(number)
            (place / "inside").mkdir(parents=True)
            locked = place / "inside" / "locked"
            locked.mkdir() if text is None else locked.write_text(text, encoding="utf-8")
            locked.chmod(0)
            self.addCleanup(locked.chmod, 0o700)
            self.assertIn("could not be read", credentials.search(place, KEY), text)

    def test_the_search_is_bounded(self):
        (self.root / "f").write_bytes(b"x" * 100000)
        for name, bound in (("MOST_BYTES", 1000), ("MOST_SECONDS", -1)):
            with mock.patch.object(credentials, name, bound):
                self.assertIn("too large", credentials.search(self.root, KEY), name)

    def test_by_hand(self):
        with mock.patch.object(credentials, "read", lambda cli: KEY + cli), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(credentials.main(["search", str(self.root)]), 0)
            (self.root / (KEY + "codex")).write_text(KEY + "claude", encoding="utf-8")
            self.assertEqual(credentials.main(["search", str(self.root)]), 1)
        self.assertEqual(said.getvalue(), "claude: not found\ncodex: not found\n"
                                          "claude: the key was found\ncodex: the key was found\n")
        with contextlib.redirect_stderr(io.StringIO()):
            for wrong in ([], ["search"], ["search", "/nowhere"], ["store", "other"], [str(self.root)]):
                self.assertEqual(credentials.main(wrong), 2, wrong)


class Containers(unittest.TestCase):
    def test_the_two_argument_lists_of_the_codex_reviewer_agree(self):
        codex = run_reviews.render_models("m-codex", "m-claude")["models"]["bench-codex"]
        self.assertEqual(codex["final_args"], codex["args"][:-1] + ["--output-last-message", "{final}", "-"])

    def test_every_call_asks_for_the_same_effort(self):
        def pairs(arguments):
            return list(zip(arguments, arguments[1:]))
        reviewers = run_reviews.render_models("m-codex", "m-claude")["models"]
        authors = run_reviews.render("authors.json", "m-codex", "m-claude")["authors"]
        for role, definitions in (("review", reviewers), ("author", authors)):
            self.assertIn(("-c", 'model_reasoning_effort="high"'), pairs(definitions["bench-codex"]["args"]), role)
            self.assertIn(("--effort", "high"), pairs(definitions["bench-claude"]["args"]), role)

    def commands(self, stub, api=None):
        """{(role, cli): (command, names of the environment)}"""
        place, made = Path("/run/a001"), {}
        definitions = run_reviews.render("authors.json", "m-codex", "m-claude")["authors"]
        for who, cli in run_reviews.REVIEWERS.items():
            made["review", cli] = run_reviews.container_command("n", "image", place, HERE, stub, cli, api)[:2]
            made["author", cli] = run_authors.container_command("n", "image", place, HERE, definitions[who], stub, api)[:2]
        return made

    def test_only_its_own_key_is_named_and_none_is_shown(self):
        with mock.patch.dict(os.environ, {name: KEY for name in credentials.VARIABLES.values()}):
            for (role, cli), (command, names) in self.commands(stub=False).items():
                given = [value for flag, value in zip(command, command[1:]) if flag == "--env"]
                own = credentials.VARIABLES[cli]
                other = [name for name in credentials.VARIABLES.values() if name != own][0]
                self.assertIn(own, given, (role, cli))
                self.assertIn(own, names, (role, cli))
                self.assertFalse([value for value in given if value.startswith(other)], (role, cli))
                self.assertNotIn(KEY, " ".join(command), (role, cli))
                self.assertNotIn("--network", command, (role, cli))

    def test_the_stub_gets_no_key_and_no_network(self):
        for role, (command, names) in self.commands(stub=True).items():
            self.assertFalse(set(names) & set(credentials.VARIABLES.values()), role)
            self.assertEqual(command[command.index("--network") + 1], "none", role)

    def test_every_container_has_the_same_limits(self):
        for stub in (True, False):
            for role, (command, _) in self.commands(stub).items():
                text = " ".join(command)
                self.assertIn("--memory 3g --memory-swap 3g --pids-limit 1024 ", text, role)
                self.assertIn("--cap-drop ALL --security-opt no-new-privileges --security-opt seccomp=", text, role)
                self.assertNotIn("unconfined", text.replace("systempaths=unconfined", ""), role)

    def test_the_key_goes_through_the_environment_of_docker(self):
        self.assertIsNone(run_reviews.client_environment("codex", None))
        given = run_reviews.client_environment("codex", KEY)
        self.assertEqual(given["CODEX_API_KEY"], KEY)
        self.assertNotEqual(os.environ.get("CODEX_API_KEY"), KEY)

    def test_a_left_key_stops_both_runners_before_anything_else_reads_the_attempt(self):
        """The call is replaced by one that leaves the key in the module and in a file name."""
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, task = Path(tmp) / "snapshot", Path(tmp) / "task"
            bench = snapshot / "benchmarks" / "stage0"
            bench.mkdir(parents=True)
            (bench / "author_prompt.md").write_text("write it", encoding="utf-8")
            for part, text in (("base", "x = 1\n"), ("candidate", "x = 2\n")):
                (task / part).mkdir(parents=True)
                (task / part / "m.py").write_text(text, encoding="utf-8")
            (task / "task.md").write_text("task", encoding="utf-8")
            models = run_reviews.render_models("m-codex", "m-claude")
            author = run_reviews.render("authors.json", "m-codex", "m-claude")["authors"]["bench-codex"]

            def observed(command, name, timeout, record, directory, stdin, stdout, stderr, env=None):
                self.assertEqual(env["CODEX_API_KEY"], KEY)
                record["process_exit"] = 0
                (directory / "repo" / "m.py").write_text("x = %r\n" % KEY, encoding="utf-8")
                (directory / "repo" / KEY).write_text("", encoding="utf-8")
            for role in ("review", "author"):
                directory = Path(tmp) / role
                directory.mkdir()
                record = {"attempt": role, "cli": "codex", "reviewer": "bench-codex", "model_approved": "m-codex",
                          "process_exit": None, "timed_out": False}
                with mock.patch.object(run_reviews, "observe", observed), \
                        mock.patch.object(run_authors.validate_tasks, "grade") as grade, \
                        self.assertRaises(run_reviews.Stopped, msg=role) as caught:
                    if role == "review":
                        run_reviews.run_attempt(directory, record, task, models, "image", 1, snapshot, False, None, key=KEY)
                    else:
                        run_authors.run_attempt(directory, record, task, "m.py", author, "image", 1, 1, snapshot,
                                                False, None, key=KEY)
                self.assertIn("API key of codex", str(caught.exception), role)
                self.assertEqual(caught.exception.finished, directory, role)
                grade.assert_not_called()
                self.assertFalse((directory / "solution").exists(), role)
                self.assertFalse((directory / "evidence.json").exists(), role)
                kept = (directory / "attempt.json").read_text(encoding="utf-8")
                self.assertEqual(json.loads(kept)["key_search"], "the key was found", role)
                self.assertNotIn(KEY, kept + str(caught.exception), role)
                proof, state = classify.load(directory / "evidence.json")
                self.assertFalse(classify.validity(record, proof, state)[0], role)


if __name__ == "__main__":
    unittest.main()
