"""The API keys: read from the keychain, given to one container, looked for afterwards. No Docker, no real key.

Run: python3 -m unittest benchmarks/stage0/test_credentials.py
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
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
        self.assertEqual(run.call_args[0][0], ["security", "find-generic-password", "-s", "stage0-benchmark-codex", "-w"])

    def test_what_is_no_key_is_refused_without_being_shown(self):
        for output, status in ((b"", 44), (b"\n", 0), (b"short-secret\n", 0), (KEY.encode() + b" and more\n", 0),
                               (KEY.encode() + b"\nsecond line\n", 0), (KEY.encode() + b"\xc3\xa9\n", 0)):
            with self.assertRaises(credentials.Missing, msg=output) as caught:
                self.ask(output, status)
            self.assertIn("stage0-benchmark-codex", str(caught.exception))
            for shown in ("short-secret", KEY):
                self.assertNotIn(shown, str(caught.exception))

    def test_no_security_program(self):
        with mock.patch.object(credentials.subprocess, "run", side_effect=FileNotFoundError("security")):
            with self.assertRaises(credentials.Missing):
                credentials.read("claude")


class FoundIn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_nothing_to_find(self):
        (self.root / "a").write_text("nothing " + KEY[:-1], encoding="utf-8")
        self.assertEqual(credentials.found_in(self.root, KEY), [])

    def test_content_name_and_link(self):
        (self.root / "deep").mkdir()
        (self.root / "deep" / "db").write_bytes(b"\0\xff" + KEY.encode() + b"\0")
        (self.root / ("log-" + KEY)).write_text("", encoding="utf-8")
        os.symlink("/nowhere/" + KEY, str(self.root / "link"))
        self.assertEqual(sorted(credentials.found_in(self.root, KEY)), ["deep/db", "link", "log-<the key>"])

    def test_across_two_reads(self):
        for before in range(credentials.CHUNK - len(KEY) - 1, credentials.CHUNK + 2):
            (self.root / "big").write_bytes(b"x" * before + KEY.encode() + b"y")
            self.assertEqual(credentials.found_in(self.root, KEY), ["big"], before)

    def test_a_link_is_not_followed(self):
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "outside").write_text(KEY, encoding="utf-8")
            os.symlink(other, str(self.root / "directory"))
            os.symlink(str(Path(other) / "outside"), str(self.root / "file"))
            self.assertEqual(credentials.found_in(self.root, KEY), [])

    def test_a_pipe_does_not_block(self):
        os.mkfifo(str(self.root / "pipe"))
        self.assertEqual(credentials.found_in(self.root, KEY), [])

    @unittest.skipIf(os.geteuid() == 0, "root reads everything")
    def test_what_cannot_be_read_is_reported(self):
        (self.root / "file").write_text("x", encoding="utf-8")
        (self.root / "file").chmod(0)
        (self.root / "directory").mkdir(mode=0)
        self.addCleanup((self.root / "directory").chmod, 0o700)
        self.assertEqual(sorted(credentials.found_in(self.root, KEY)),
                         ["directory (could not be read)", "file (could not be read)"])


class Containers(unittest.TestCase):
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
                self.assertIn("--cap-drop ALL --security-opt no-new-privileges --security-opt seccomp=", text, role)
                self.assertNotIn("unconfined", text.replace("systempaths=unconfined", ""), role)

    def test_the_key_goes_through_the_environment_of_docker(self):
        self.assertIsNone(run_reviews.client_environment("codex", None))
        given = run_reviews.client_environment("codex", KEY)
        self.assertEqual(given["CODEX_API_KEY"], KEY)
        self.assertNotEqual(os.environ.get("CODEX_API_KEY"), KEY)

    def test_a_found_key_stops_the_run_before_anything_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "log").write_text(KEY, encoding="utf-8")
            (directory / "evidence.json").write_text(json.dumps({"model_observed": "m"}), encoding="utf-8")
            record = {"attempt": "a001", "cli": "codex", "model_approved": "m", "process_exit": 127, "timed_out": False}
            run_reviews.look_for_key(directory, record, KEY)
            with self.assertRaises(run_reviews.Stopped) as caught:
                run_reviews.judge_model(directory, record, False)
            self.assertIn("API key of codex", str(caught.exception))
            self.assertEqual(caught.exception.finished, directory)
            kept = (directory / "attempt.json").read_text(encoding="utf-8")
            self.assertEqual(json.loads(kept)["key_found_in"], ["log"])
            self.assertNotIn(KEY, kept + str(caught.exception))


if __name__ == "__main__":
    unittest.main()
