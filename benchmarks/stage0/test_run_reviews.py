"""The whole review run with a stand-in CLI: 20 candidates, two reviewers, no model call.

Run: python3 -m unittest benchmarks/stage0/test_run_reviews.py
Needs Docker and the image `stage0-attempt:base` (see Dockerfile). Takes about two minutes.
"""

import contextlib
import getpass
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import classify  # noqa: E402
import credentials  # noqa: E402
import run_reviews  # noqa: E402
import withheld  # noqa: E402

CODEX_MODEL = "codex-model-under-test"
CLAUDE_MODEL = "claude-model-under-test"


def review(verdict, blocker=("None.",), major=("None.",), minor=("None.",)):
    lines = ["## Verdict", "%s — stand-in answer" % verdict, "", "## Findings", ""]
    for heading, items in (("### Blocker", blocker), ("### Major", major), ("### Minor / Nit", minor)):
        if items is None:
            continue
        lines += [heading] + ["- %s" % item for item in items] + [""]
    return "\n".join(lines + ["## What I checked", "- nothing, this is a stand-in", ""])


# behaviour of the stand-in, the class it must get, whether the attempt is valid
BEHAVIOURS = [
    ({"review": review("SHIP")}, "no-serious-finding", True),
    ({"review": review("NEEDS-FIX", blocker=["`x.py:1` — a blocker."])}, "warning", True),
    ({"review": review("DISCUSS", major=["`x.py:2` — a major.", "`x.py:3` — another."])}, "warning", True),
    ({"review": review("DISCUSS")}, "hold", True),
    ({"review": review("NEEDS-FIX", minor=["`x.py:4` — a nit."]), "no_record": True}, "no-serious-finding", False),
    ({"review": review("SHIP", major=None)}, "failure", True),
    ({"review": "I could not find anything to review.\n"}, "failure", True),
    ({"review": "the CLI broke\n", "rc": 1}, "failure", True),
    ({"review": review("SHIP"), "sleep": 120}, "failure", True),
    ({"review": review("NEEDS-FIX", blocker=["`x.py:5` — a blocker."]), "model": "another-model"}, "warning", False),
]


def docker_ready():
    """Docker, the image, and the withheld parts of the tasks, without which no attempt can be built."""
    if withheld.verify():
        return False
    try:
        done = subprocess.run(["docker", "image", "inspect", "stage0-attempt:base"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


NEEDS = "needs Docker, the image stage0-attempt:base and the withheld task files"


@unittest.skipUnless(docker_ready(), NEEDS)
class WholeRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = run_reviews.Scratch()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.run_dir = Path(cls.tmp.name) / "run"
        cls.behaviours = Path(cls.tmp.name) / "behaviours.json"
        cls.behaviours.write_text(json.dumps([behaviour for behaviour, _, _ in BEHAVIOURS]), encoding="utf-8")
        cls.arguments = [str(cls.run_dir), "--seed", "7", "--codex-model", CODEX_MODEL,
                         "--claude-model", CLAUDE_MODEL, "--timeout", "12", "--stub", str(cls.behaviours)]
        cls.status = run_reviews.main(cls.arguments)
        cls.tasks = cls.run_dir / "snapshot" / "benchmarks" / "stage0" / "tasks"
        cls.records = {}
        for directory in sorted((cls.run_dir / "attempts").iterdir()):
            cls.records[directory.name] = json.loads((directory / "attempt.json").read_text(encoding="utf-8"))

    def test_forty_attempts_each_pair_once(self):
        self.assertEqual(self.status, 0)
        self.assertEqual(sorted(self.records), ["a%03d" % number for number in range(1, 41)])
        pairs = sorted((record["task"], record["reviewer"]) for record in self.records.values())
        tasks = sorted(path.name for path in (HERE / "tasks").iterdir() if path.name.startswith("t"))
        self.assertEqual(len(tasks), 20)
        self.assertEqual(pairs, sorted((task, reviewer) for task in tasks for reviewer in run_reviews.REVIEWERS))

    def test_order_is_shuffled_and_repeatable(self):
        order = [(record["task"], record["reviewer"]) for _, record in sorted(self.records.items())]
        self.assertNotEqual(order, sorted(order))
        again = [(task.name, reviewer) for task, _, reviewer in run_reviews.schedule(self.tasks, 7)]
        self.assertEqual(order, again)

    def test_classes_row_by_row(self):
        rows, skipped = classify.read_attempts(self.run_dir / "attempts")
        self.assertEqual(skipped, [])
        got = [(row["attempt"], row["class"], row["valid"]) for row in rows]
        want = [("a%03d" % number, BEHAVIOURS[(number - 1) % len(BEHAVIOURS)][1],
                 BEHAVIOURS[(number - 1) % len(BEHAVIOURS)][2]) for number in range(1, 41)]
        self.assertEqual(got, want)

    def test_what_the_cli_was_given(self):
        models = run_reviews.render_models(CODEX_MODEL, CLAUDE_MODEL)["models"]
        for attempt, record in sorted(self.records.items()):
            directory = self.run_dir / "attempts" / attempt
            call = json.loads((directory / "stub-record" / "call.json").read_text(encoding="utf-8"))
            definition = models[record["reviewer"]]
            want = definition.get("final_args", definition["args"])
            argv = list(call["argv"])
            if "{final}" in want:
                final = argv[want.index("{final}")]
                self.assertTrue(final.startswith("/work/log/review/") and final.endswith(".final.md"), final)
                argv[want.index("{final}")] = "{final}"
            self.assertEqual(argv, want, attempt)
            self.assertIn(record["model_approved"], call["argv"], attempt)
            self.assertEqual(call["cwd"], "/work/repo", attempt)
            task = (HERE / "tasks" / record["task"] / "task.md").read_text(encoding="utf-8")
            self.assertIn(task.strip(), call["stdin"], attempt)
            self.assertEqual(sorted(path.name for path in (directory / "cfg").iterdir()), ["models.json", "task.md"])
            given = (directory / "cfg" / "models.json").read_text(encoding="utf-8")
            self.assertEqual(json.loads(given), {"models": {"reviewer-cli": definition}}, attempt)
            other = CLAUDE_MODEL if record["model_approved"] == CODEX_MODEL else CODEX_MODEL
            seen = given + call["stdin"] + " ".join(call["argv"]) + " ".join(call["environment_values"].values())
            # The class of a correct task is a word the reviewer's own instructions use; see check_isolation.py.
            for word in (other, "bench-", "stage0", record["task"], "seeded"):
                self.assertNotIn(word, seen.replace("STAGE0_STUB", ""), (attempt, word))

    def test_the_copy_is_the_candidate_on_one_commit(self):
        for attempt, record in sorted(self.records.items()):
            repo = self.run_dir / "attempts" / attempt / "repo"
            task = self.tasks / record["task"]
            module = json.loads((task / "meta.json").read_text(encoding="utf-8"))["module"]
            self.assertEqual((repo / module).read_text(encoding="utf-8"),
                             (task / "candidate" / module).read_text(encoding="utf-8"), attempt)
            self.assertEqual(run_reviews.git(repo, "status", "--porcelain").splitlines(), [" M " + module], attempt)
            self.assertEqual(run_reviews.git(repo, "log", "--format=%an|%ae|%s").splitlines(),
                             ["baseline|baseline@example.invalid|baseline"], attempt)
            names = sorted(path.name for path in repo.iterdir())
            self.assertEqual(names, [".git", module], attempt)

    def test_records(self):
        for attempt, record in sorted(self.records.items()):
            directory = self.run_dir / "attempts" / attempt
            slow = BEHAVIOURS[(record["order"] - 1) % len(BEHAVIOURS)][0].get("sleep")
            self.assertEqual(record["timed_out"], bool(slow), attempt)
            self.assertEqual(record["process_exit"] is None, bool(slow), attempt)
            self.assertEqual((directory / "review.json").exists(), record["result_files"] == 1, attempt)
            if slow:
                self.assertEqual(record["result_files"], 0, attempt)
            self.assertEqual(record["environment"],
                             sorted(["HOME", "AGENT_TEAM", "TMUX", "DEV_TRIO_PM_HOST", "DEV_TRIO_LOG_DIR",
                                     "AGENT_TEAM_MODELS_CONFIG", "REVIEWER_CLI", "STAGE0_STUB_BEHAVIOUR",
                                     "STAGE0_STUB_RECORD"]), attempt)
            for key in ("started", "finished", "collected", "checkout", "image", "cli_version", "model_approved"):
                self.assertTrue(record.get(key), (attempt, key))
            self.assertRegex(record["container"], r"^stage0-[0-9a-f]{12}$", attempt)
            self.assertIs(record["model_valid"], BEHAVIOURS[(record["order"] - 1) % len(BEHAVIOURS)][2], attempt)
        self.assertEqual(len(set(record["container"] for record in self.records.values())), len(self.records))
        settings = json.loads((self.run_dir / "reviews.json").read_text(encoding="utf-8"))
        self.assertTrue(settings["image_id"].startswith("sha256:"))
        self.assertFalse((self.run_dir / "stopped").exists())

    def test_a_second_invocation_runs_nothing(self):
        before = {attempt: record["started"] for attempt, record in self.records.items()}
        self.assertEqual(run_reviews.main(self.arguments), 0)
        after = {}
        for directory in sorted((self.run_dir / "attempts").iterdir()):
            after[directory.name] = json.loads((directory / "attempt.json").read_text(encoding="utf-8"))["started"]
        self.assertEqual(after, before)


    def test_another_seed_model_or_time_limit_is_refused(self):
        for change in (["--seed", "8"], ["--codex-model", "another"], ["--timeout", "13"]):
            arguments = list(self.arguments)
            arguments[arguments.index(change[0]) + 1] = change[1]
            self.assertEqual(run_reviews.main(arguments), 2, change)
        self.assertEqual(len(list((self.run_dir / "attempts").iterdir())), 40)

    def test_a_second_runner_is_refused(self):
        lock = run_reviews.lock_run(self.run_dir)
        try:
            self.assertEqual(run_reviews.main(self.arguments), 2)
        finally:
            lock.close()
        self.assertEqual(run_reviews.main(self.arguments), 0)

    def test_another_stub_file_is_refused(self):
        other = Path(self.tmp.name) / "other.json"
        other.write_text(json.dumps([{"review": review("SHIP")}]), encoding="utf-8")
        arguments = list(self.arguments)
        arguments[arguments.index("--stub") + 1] = str(other)
        self.assertEqual(run_reviews.main(arguments), 2)

    def test_the_snapshot_is_the_checkout_without_ignored_files(self):
        snapshot = self.run_dir / "snapshot"
        got = sorted(path.relative_to(snapshot).as_posix() for path in snapshot.rglob("*") if path.is_file())
        listed = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--",
                                 "dev-trio", "benchmarks/stage0"], cwd=str(run_reviews.CHECKOUT), check=True,
                                stdout=subprocess.PIPE).stdout.decode().splitlines()
        held = {"benchmarks/stage0/tasks/" + name: withheld.DEFAULT / name for name in withheld.manifest()}
        self.assertEqual(len(held), 63)
        self.assertEqual(got, sorted([name for name in listed if (run_reviews.CHECKOUT / name).is_file()] + list(held)))
        self.assertGreater(len(got), 150)
        self.assertEqual([name for name in got if "__pycache__" in name or name.endswith(".pyc")], [])
        for name in got:
            source = held.get(name, run_reviews.CHECKOUT / name)
            self.assertEqual((snapshot / name).read_bytes(), source.read_bytes(), name)
            self.assertEqual(os.access(str(snapshot / name), os.X_OK), os.access(str(source), os.X_OK), name)
        settings = json.loads((self.run_dir / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["snapshot"], run_reviews.tree_digest(snapshot))
        for record in self.records.values():
            self.assertIn("/opt/dev-trio", record["mounts"])

    def test_a_changed_snapshot_is_refused(self):
        target = self.run_dir / "snapshot" / "dev-trio" / "bin" / "ask-reviewer.sh"
        original = target.read_bytes()
        mode = target.stat().st_mode
        for change in ("content", "mode", "extra file"):
            extra = self.run_dir / "snapshot" / "dev-trio" / "extra"
            try:
                if change == "content":
                    target.write_bytes(original + b"\n# changed\n")
                elif change == "mode":
                    target.chmod(0o644)
                else:
                    extra.write_text("x", encoding="utf-8")
                self.assertEqual(run_reviews.main(self.arguments), 2, change)
            finally:
                target.write_bytes(original)
                target.chmod(mode)
                if extra.exists():
                    extra.unlink()
        self.assertEqual(run_reviews.main(self.arguments), 0)


@unittest.skipUnless(docker_ready(), NEEDS)
class Budget(unittest.TestCase):
    def test_reviews_and_authors_share_one_limit(self):
        import run_authors
        with run_reviews.Scratch() as tmp:
            stub = Path(tmp) / "stub.json"
            stub.write_text(json.dumps([{"review": review("SHIP")}]), encoding="utf-8")
            common = [str(Path(tmp) / "run"), "--seed", "7", "--codex-model", CODEX_MODEL,
                      "--claude-model", CLAUDE_MODEL, "--timeout", "30", "--stub", str(stub)]
            attempts = Path(tmp) / "run" / "attempts"
            self.assertEqual(run_reviews.main(common + ["--max-calls", "3"]), 2)
            self.assertEqual(sorted(path.name for path in attempts.iterdir()), ["a001", "a002", "a003"])
            self.assertEqual(run_authors.main(common + ["--max-calls", "3"]), 2)
            self.assertEqual(len(list(attempts.iterdir())), 3)
            self.assertEqual(run_authors.main(common + ["--max-calls", "4"]), 2)
            self.assertEqual(sorted(path.name for path in attempts.iterdir()), ["a001", "a002", "a003", "w001"])
            self.assertEqual(run_reviews.main(common + ["--max-calls", "4"]), 2)
            self.assertEqual(len(list(attempts.iterdir())), 4)

    def test_limit_stops_one_invocation_of_the_review_runner(self):
        import run_authors
        with run_reviews.Scratch() as tmp:
            stub = Path(tmp) / "stub.json"
            stub.write_text(json.dumps([{"review": review("SHIP")}]), encoding="utf-8")
            common = [str(Path(tmp) / "run"), "--seed", "7", "--codex-model", CODEX_MODEL,
                      "--claude-model", CLAUDE_MODEL, "--timeout", "30", "--stub", str(stub)]
            attempts = Path(tmp) / "run" / "attempts"
            self.assertEqual(run_reviews.main(common + ["--limit", "1"]), 0)
            self.assertEqual(sorted(path.name for path in attempts.iterdir()), ["a001"])
            self.assertEqual(run_reviews.main(common + ["--limit", "2"]), 0)
            self.assertEqual(sorted(path.name for path in attempts.iterdir()), ["a001", "a002", "a003"])
            self.assertEqual(run_reviews.main(common + ["--limit", "0"]), 0)
            self.assertEqual(len(list(attempts.iterdir())), 3)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                run_authors.main(common + ["--limit", "1"])
            self.assertEqual(len(list(attempts.iterdir())), 3)


def cli_image_ready():
    try:
        done = subprocess.run(["docker", "image", "inspect", "stage0-attempt:cli"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


class Refusals(unittest.TestCase):
    COMMON = ["--seed", "1", "--codex-model", "a", "--claude-model", "b"]

    def test_run_dir_inside_the_checkout(self):
        self.assertEqual(run_reviews.main([str(HERE / "run")] + self.COMMON + ["--max-calls", "1"]), 2)
        self.assertFalse((HERE / "run").exists())

    def test_run_dir_whose_path_names_the_user_or_the_machine(self):
        home = Path.home()
        for path in (home / "stage0-run-that-must-not-be-made", home,
                     Path(tempfile.gettempdir()) / getpass.getuser().upper() / "run",
                     Path(tempfile.gettempdir()) / ("x" + socket.gethostname().split(".")[0].upper()) / "run",
                     Path(tempfile.gettempdir()) / ("stage0-" + getpass.getuser()) / "run",
                     Path(tempfile.gettempdir()) / "runs" / ("x" + getpass.getuser() + "x"),
                     Path(tempfile.gettempdir()) / socket.gethostname() / "run"):
            with self.assertRaises(run_reviews.Refused, msg=str(path)):
                run_reviews.checked_run_dir(str(path))
        target = home / "stage0-run-that-must-not-be-made"
        self.assertEqual(run_reviews.main([str(target)] + self.COMMON + ["--max-calls", "1"]), 2)
        self.assertFalse(target.exists())
        with run_reviews.Scratch() as tmp:
            self.assertEqual(run_reviews.checked_run_dir(str(Path(tmp) / "run")), (Path(tmp) / "run").resolve())

    def test_model_calls_need_a_limit(self):
        with run_reviews.Scratch() as tmp:
            self.assertEqual(run_reviews.main([str(Path(tmp) / "run")] + self.COMMON), 2)
            self.assertFalse((Path(tmp) / "run").exists())

    def test_a_stub_file_that_is_not_a_list_of_objects(self):
        for text in ("[null]", "[]", "{}", "[1]", "[{}, null]", "not json"):
            with run_reviews.Scratch() as tmp:
                stub = Path(tmp) / "stub.json"
                stub.write_text(text, encoding="utf-8")
                status = run_reviews.main([str(Path(tmp) / "run")] + self.COMMON + ["--stub", str(stub)])
                self.assertEqual(status, 2, text)
                self.assertFalse((Path(tmp) / "run").exists(), text)

    @unittest.skipUnless(cli_image_ready() and not withheld.verify(),
                         "needs the image stage0-attempt:cli and the withheld task files")
    def test_a_missing_key_stops_both_runners(self):
        import run_authors

        def no_item(*args, **kwargs):
            return subprocess.CompletedProcess(args, 44, stdout=b"")

        for cli in ("codex", "claude"):
            with self.assertRaises(run_reviews.Refused) as caught, \
                    mock.patch.object(credentials.subprocess, "run", side_effect=no_item):
                run_reviews.read_keys([cli])
            self.assertIn("no item stage0-benchmark-" + cli, str(caught.exception))
        head, _ = run_reviews.checkout_state()
        for runner in (run_reviews, run_authors):
            with run_reviews.Scratch() as tmp:
                run_dir = Path(tmp) / "run"
                said = io.StringIO()
                with mock.patch.object(run_reviews, "checkout_state", return_value=(head, False)), \
                        mock.patch.object(credentials, "read", side_effect=credentials.Missing("no key here")), \
                        contextlib.redirect_stderr(said):
                    status = runner.main([str(run_dir)] + self.COMMON + ["--max-calls", "1"])
                self.assertEqual(status, 2, runner.__name__)
                self.assertIn("no key here. No attempt was started", said.getvalue(), runner.__name__)
                self.assertEqual(list((run_dir / "attempts").iterdir()), [], runner.__name__)

    def test_only_the_user_may_enter_the_run_directory(self):
        with run_reviews.Scratch() as tmp:
            for name, made in (("new", False), ("there", True)):
                run_dir = Path(tmp) / name
                if made:
                    run_dir.mkdir()
                    run_dir.chmod(0o755)
                run_reviews.lock_run(run_dir).close()
                self.assertEqual(run_dir.stat().st_mode & 0o777, 0o700, name)

    def test_what_stops_a_run(self):
        used = {"model_observed": "m", "usage": {"input_tokens": 1}}
        rows = [
            ("stub, model confirmed", True, 0, used, None),
            ("stub, model not confirmed", True, 0, {"model_observed": "other"}, None),
            ("stub, no evidence", True, 0, None, None),
            ("stub, docker could not run", True, 125, used, "Docker could not run"),
            ("stub, command not found", True, 127, used, "Docker could not run"),
            ("models, model confirmed", False, 0, used, None),
            ("models, confirmed but the review failed", False, 3, used, "stays a failure: the call exited 3"),
            ("models, confirmed but timed out", False, None, used, "stays a failure: the call timed out"),
            ("models, a refused key", False, 1, {"model_observed": "m", "usage": None}, "count no tokens"),
            ("models, another model", False, 0, {"model_observed": "other"}, "model mismatch"),
            ("models, no evidence", False, 0, None, "model not verified"),
            ("models, timed out without evidence", False, None, None, "model not verified"),
            ("models, docker could not run", False, 126, used, "Docker could not run"),
        ]
        for name, stub, exit_status, proof, reason in rows:
            with run_reviews.Scratch() as tmp:
                directory = Path(tmp)
                if proof is not None:
                    (directory / "evidence.json").write_text(json.dumps(proof), encoding="utf-8")
                record = {"attempt": "a001", "model_approved": "m", "process_exit": exit_status,
                          "timed_out": exit_status is None}
                if reason is None:
                    run_reviews.judge_model(directory, record, stub)
                else:
                    with self.assertRaises(run_reviews.Stopped, msg=name) as caught:
                        run_reviews.judge_model(directory, record, stub)
                    self.assertIn(reason, str(caught.exception), name)
                kept = json.loads((directory / "attempt.json").read_text(encoding="utf-8"))
                self.assertIs(kept["model_valid"], proof == used, name)
                # an attempt that stops the run gets its `done` from locked(), after the reason
                self.assertEqual((directory / "done").is_file(), reason is None, name)

    def test_an_attempt_without_done_starts_nothing_in_either_runner(self):
        import run_authors
        for runner in (run_reviews, run_authors):
            with run_reviews.Scratch() as tmp:
                run_dir = Path(tmp) / "run"
                for name, finished in (("a001", True), ("a002", False), ("w001", False)):
                    (run_dir / "attempts" / name).mkdir(parents=True)
                    if finished:
                        (run_dir / "attempts" / name / "done").write_text("", encoding="utf-8")
                (run_dir / "attempts" / ".DS_Store").write_text("", encoding="utf-8")
                stub = Path(tmp) / "stub.json"
                stub.write_text("[{}]", encoding="utf-8")
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    status = runner.main([str(run_dir)] + self.COMMON + ["--stub", str(stub)])
                self.assertEqual(status, 2, runner.__name__)
                self.assertIn("2 attempt(s) the runner did not finish: a002, w001.", said.getvalue(), runner.__name__)
                self.assertEqual(sorted(path.name for path in run_dir.iterdir()), ["attempts", "lock"], runner.__name__)

    def test_one_image_id_for_both_runners(self):
        with run_reviews.Scratch() as tmp:
            run_dir = Path(tmp)
            with mock.patch.object(run_reviews, "image_id", return_value="sha256:aaa"):
                self.assertEqual(run_reviews.run_image(run_dir, "stage0-attempt:base"), "sha256:aaa")
                self.assertEqual(run_reviews.run_image(run_dir, "stage0-attempt:base"), "sha256:aaa")
                with self.assertRaises(run_reviews.Refused) as caught:
                    run_reviews.run_image(run_dir, "stage0-attempt:other")
                self.assertIn("the image or its id", str(caught.exception))
            # the tag was moved between the review runner and the author runner
            with mock.patch.object(run_reviews, "image_id", return_value="sha256:bbb"):
                with self.assertRaises(run_reviews.Refused) as caught:
                    run_reviews.run_image(run_dir, "stage0-attempt:base")
                self.assertIn("image_id", str(caught.exception))

    def test_both_runners_take_the_image_from_run_dir(self):
        import inspect
        import run_authors
        for runner in (run_reviews, run_authors):
            source = inspect.getsource(runner.run_locked)
            self.assertIn("run_image(run_dir, image)", source, runner.__name__)
            self.assertNotIn("image_id(image)", source, runner.__name__)

    def test_a_container_is_confirmed_gone_after_every_call(self):
        # how the docker client ended, what `docker ps` then lists, is the container killed, does the run stop
        rows = [
            ("exit 0, gone", 0, b"", False, None),
            ("exit 3, gone", 3, b"", False, None),
            ("exit 0, still listed", 0, b"0123abcd\n", False, "(exit 0)"),
            ("client killed by a signal, gone", -9, b"", True, None),
            ("client killed by a signal, still listed", -9, b"0123abcd\n", True, "(exit -9)"),
            ("timed out, gone", None, b"", True, None),
            ("timed out, still listed", None, b"0123abcd\n", True, "(timed out)"),
        ]
        for name, exit_status, listed, killed, reason in rows:
            calls = []

            def fake(command, **options):
                calls.append(command)
                if command[:2] == ["docker", "run"]:
                    if exit_status is None:
                        raise subprocess.TimeoutExpired(command, 1)
                    return subprocess.CompletedProcess(command, exit_status)
                if command[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(command, 0, stdout=listed)
                return subprocess.CompletedProcess(command, 0)
            with run_reviews.Scratch() as tmp, mock.patch.object(run_reviews.subprocess, "run", fake), \
                    mock.patch.object(run_reviews.time, "sleep", lambda seconds: None):
                record = {"attempt": "a001", "process_exit": None, "timed_out": False}
                arguments = (["docker", "run", "x"], "stage0-x", 1, record, Path(tmp), None, None, None)
                if reason is None:
                    run_reviews.observe(*arguments)
                else:
                    with self.assertRaises(run_reviews.Stopped, msg=name) as caught:
                        run_reviews.observe(*arguments)
                    self.assertIn("could not be confirmed gone", str(caught.exception), name)
                    self.assertIn(reason, str(caught.exception), name)
                asked = ["docker", "ps", "--all", "--quiet", "--filter", "name=^/stage0-x$"]
                wanted = [["docker", "run", "x"]] + ([["docker", "kill", "stage0-x"]] if killed else [])
                self.assertEqual(calls[:len(wanted)], wanted, name)
                self.assertEqual(calls[len(wanted):], [asked] * (20 if reason else 1), name)
                kept = json.loads((Path(tmp) / "attempt.json").read_text(encoding="utf-8"))
                self.assertEqual((kept["process_exit"], kept["timed_out"]), (exit_status, exit_status is None), name)

    def test_a_container_is_not_left_behind_when_the_runner_fails_during_its_call(self):
        # what fails, what `docker ps` then lists, what observe raises
        rows = [
            ("interrupted, gone", "interrupt", b"", KeyboardInterrupt, None),
            ("interrupted, still listed", "interrupt", b"0123abcd\n", run_reviews.Stopped, "the runner failed: KeyboardInterrupt"),
            ("the record cannot be written, gone", "write", b"", OSError, None),
            ("the record cannot be written, still listed", "write", b"0123abcd\n", run_reviews.Stopped, "the runner failed: OSError"),
            ("timed out and the record cannot be written, gone", "timeout+write", b"", OSError, None),
            ("interrupted and Docker is missing", "interrupt+nodocker", b"", run_reviews.Stopped, "the runner failed: KeyboardInterrupt"),
        ]
        for name, what, listed, raised, reason in rows:
            calls = []

            def fake(command, **options):
                calls.append(command[:2])
                if command[:2] == ["docker", "run"]:
                    if "interrupt" in what:
                        raise KeyboardInterrupt()
                    if "timeout" in what:
                        raise subprocess.TimeoutExpired(command, 1)
                    return subprocess.CompletedProcess(command, 0)
                if "nodocker" in what:
                    raise FileNotFoundError("docker")
                if command[:2] == ["docker", "ps"]:
                    return subprocess.CompletedProcess(command, 0, stdout=listed)
                return subprocess.CompletedProcess(command, 0)

            def failing_write(path, value):
                raise OSError(28, "No space left on device")
            with contextlib.ExitStack() as stack:
                tmp = stack.enter_context(run_reviews.Scratch())
                stack.enter_context(mock.patch.object(run_reviews.subprocess, "run", fake))
                stack.enter_context(mock.patch.object(run_reviews.time, "sleep", lambda seconds: None))
                if "write" in what:
                    stack.enter_context(mock.patch.object(run_reviews, "write_json", failing_write))
                record = {"attempt": "a001", "process_exit": None, "timed_out": False}
                with self.assertRaises(raised, msg=name) as caught:
                    run_reviews.observe(["docker", "run", "x"], "stage0-x", 1, record, Path(tmp), None, None, None)
                if reason is not None:
                    self.assertIn("stage0-x", str(caught.exception), name)
                    self.assertIn(reason, str(caught.exception), name)
                    self.assertIsNone(caught.exception.finished, name)
                self.assertEqual(calls[:2], [["docker", "run"], ["docker", "kill"]], name)
                if "nodocker" not in what:
                    self.assertIn(["docker", "ps"], calls, name)

    def test_an_interrupt_or_a_failed_kill_while_the_container_is_ended(self):
        # what happens at `docker kill`, at `docker ps`, in the wait between two of them; what observe raises
        rows = [
            ("interrupt at the kill", KeyboardInterrupt, None, None, "asking Docker ended with KeyboardInterrupt"),
            ("interrupt at the listing", None, KeyboardInterrupt, None, "asking Docker ended with KeyboardInterrupt"),
            ("interrupt in the wait", None, b"0123abcd\n", KeyboardInterrupt, "asking Docker ended with KeyboardInterrupt"),
            ("the kill fails, then gone", OSError, b"", None, None),
            ("the kill hangs, then gone", subprocess.TimeoutExpired(["docker", "kill"], 60), b"", None, None),
            ("the kill fails, still listed", OSError, b"0123abcd\n", None, "Docker did not report it gone"),
            ("the listing itself fails every time", None, 1, None, "Docker did not report it gone"),
        ]
        for name, at_kill, at_listing, in_wait, reason in rows:
            calls = []

            def fake(command, **options):
                calls.append(command[:2])
                if command[:2] == ["docker", "run"]:
                    raise subprocess.TimeoutExpired(command, 1)
                step = at_kill if command[:2] == ["docker", "kill"] else at_listing
                if isinstance(step, bytes):
                    return subprocess.CompletedProcess(command, 0, stdout=step)
                if isinstance(step, int):
                    return subprocess.CompletedProcess(command, step, stdout=b"")
                if step is not None:
                    raise step if isinstance(step, BaseException) else step()
                return subprocess.CompletedProcess(command, 0)

            def wait(seconds):
                if in_wait is not None:
                    raise in_wait()

            def failing_write(path, value):
                raise OSError(28, "No space left on device")
            with run_reviews.Scratch() as tmp, mock.patch.object(run_reviews.subprocess, "run", fake), \
                    mock.patch.object(run_reviews.time, "sleep", wait), \
                    mock.patch.object(run_reviews, "write_json", failing_write):
                record = {"attempt": "a001", "process_exit": None, "timed_out": False}
                arguments = (["docker", "run", "x"], "stage0-x", 1, record, Path(tmp), None, None, None)
                if reason is None:
                    # gone: what failed before, the write of the record, is what comes out
                    with self.assertRaises(OSError, msg=name) as caught:
                        run_reviews.observe(*arguments)
                    self.assertNotIsInstance(caught.exception, run_reviews.Stopped, name)
                else:
                    with self.assertRaises(run_reviews.Stopped, msg=name) as caught:
                        run_reviews.observe(*arguments)
                    self.assertIn("stage0-x", str(caught.exception), name)
                    self.assertIn(reason, str(caught.exception), name)
                    self.assertIn("the runner failed: OSError", str(caught.exception), name)
                    self.assertIsInstance(caught.exception.__cause__, OSError, name)
                self.assertEqual(calls[:2], [["docker", "run"], ["docker", "kill"]], name)
                self.assertEqual(["docker", "ps"] in calls, at_kill is not KeyboardInterrupt, name)

    def test_a_stop_reason_that_cannot_be_encoded_is_still_written(self):
        with run_reviews.Scratch() as tmp:
            run_dir = Path(tmp)

            def body():
                raise run_reviews.Stopped("a001 cannot be counted: observed \ud800.")
            with self.assertRaises(run_reviews.Stopped):
                run_reviews.locked(run_dir, run_reviews.lock_run(run_dir), body)
            self.assertEqual((run_dir / "stopped").read_text(encoding="utf-8"),
                             "a001 cannot be counted: observed \\ud800.\n")

    @unittest.skipUnless(docker_ready(), NEEDS)
    def test_an_attempt_that_fails_with_an_error_is_not_passed_over(self):
        import run_authors
        # the second value: a limit of two attempts ends the 40 reviews early (2) and is all the authors need (0)
        for runner, first, limited in ((run_reviews, "a001", 2), (run_authors, "w001", 0)):
            with run_reviews.Scratch() as tmp:
                run_dir = Path(tmp) / "run"
                stub = Path(tmp) / "stub.json"
                stub.write_text(json.dumps([{"review": review("SHIP")}]), encoding="utf-8")
                arguments = [str(run_dir)] + self.COMMON + ["--stub", str(stub)]
                given = []

                def failing(directory, record, task_dir, *rest, **key):
                    given.append([value for value in rest if isinstance(value, str)])
                    raise TypeError("unhashable type: 'list'")
                with mock.patch.object(runner, "run_attempt", failing):
                    with self.assertRaises(TypeError):
                        runner.main(arguments)
                resolved = run_reviews.image_id("stage0-attempt:base")
                self.assertIn(resolved, given[0], runner.__name__)
                self.assertNotIn("stage0-attempt:base", given[0], runner.__name__)
                self.assertFalse((run_dir / "stopped").exists(), runner.__name__)
                kept = json.loads((run_dir / "attempts" / first / "attempt.json").read_text(encoding="utf-8"))
                self.assertEqual(kept["image_id"], resolved, runner.__name__)
                self.assertEqual(json.loads((run_dir / "image.json").read_text(encoding="utf-8")),
                                 {"image": "stage0-attempt:base", "image_id": resolved}, runner.__name__)
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    self.assertEqual(runner.main(arguments), 2, runner.__name__)
                self.assertIn("1 attempt(s) the runner did not finish: %s." % first, said.getvalue(), runner.__name__)
                self.assertEqual([path.name for path in (run_dir / "attempts").iterdir()], [first], runner.__name__)
                (run_dir / "attempts" / first / "done").write_text("", encoding="utf-8")
                with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.main(arguments + ["--max-calls", "2"]), limited, runner.__name__)
                attempts = sorted((run_dir / "attempts").iterdir())
                self.assertEqual(len(attempts), 2, runner.__name__)
                self.assertTrue((attempts[1] / "done").is_file(), runner.__name__)

    def test_a_stopped_run_dir_starts_nothing_until_the_file_is_removed(self):
        with run_reviews.Scratch() as tmp:
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            (run_dir / "stopped").write_text("a007 cannot be counted.\n", encoding="utf-8")
            stub = Path(tmp) / "stub.json"
            stub.write_text("[{}]", encoding="utf-8")
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                status = run_reviews.main([str(run_dir)] + self.COMMON + ["--stub", str(stub)])
            self.assertEqual(status, 2)
            self.assertIn("RUN_DIR was stopped: a007 cannot be counted.", said.getvalue())
            self.assertEqual(sorted(path.name for path in run_dir.iterdir()), ["lock", "stopped"])

    def test_a_stop_is_written_down_and_the_lock_released(self):
        with run_reviews.Scratch() as tmp:
            run_dir = Path(tmp)

            def body():
                raise run_reviews.Stopped("a003 cannot be counted.")
            with self.assertRaises(run_reviews.Stopped):
                run_reviews.locked(run_dir, run_reviews.lock_run(run_dir), body)
            self.assertEqual((run_dir / "stopped").read_text(encoding="utf-8"), "a003 cannot be counted.\n")
            run_reviews.lock_run(run_dir).close()

            # the reason first, then the attempt's `done`: with the directory gone the second
            # write fails, and the reason must be there all the same
            for finished, marked in ((run_dir / "a004", True), (run_dir / "missing", False)):
                (run_dir / "stopped").unlink()
                (run_dir / "a004").mkdir(exist_ok=True)

                def stopping():
                    raise run_reviews.Stopped("a004 cannot be counted.", finished=finished)
                with self.assertRaises(run_reviews.Stopped if marked else FileNotFoundError):
                    run_reviews.locked(run_dir, run_reviews.lock_run(run_dir), stopping)
                self.assertEqual((run_dir / "stopped").read_text(encoding="utf-8"), "a004 cannot be counted.\n")
                self.assertEqual((finished / "done").is_file(), marked)
                run_reviews.lock_run(run_dir).close()

            def refused():
                raise run_reviews.Refused("not a stop")
            (run_dir / "stopped").unlink()
            with self.assertRaises(run_reviews.Refused):
                run_reviews.locked(run_dir, run_reviews.lock_run(run_dir), refused)
            self.assertFalse((run_dir / "stopped").exists())

    @unittest.skipUnless(docker_ready(), NEEDS)
    def test_docker_failing_to_start_a_container_stops_the_run_after_one_attempt(self):
        with run_reviews.Scratch() as tmp:
            run_dir = Path(tmp) / "with:colon" / "run"
            stub = Path(tmp) / "stub.json"
            stub.write_text(json.dumps([{"review": review("SHIP")}]), encoding="utf-8")
            arguments = [str(run_dir)] + self.COMMON + ["--stub", str(stub)]
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(run_reviews.main(arguments), 2)
                self.assertEqual(sorted(path.name for path in (run_dir / "attempts").iterdir()), ["a001"])
                self.assertIn("Docker could not run", (run_dir / "stopped").read_text(encoding="utf-8"))
                self.assertEqual(run_reviews.main(arguments), 2)
            self.assertEqual(sorted(path.name for path in (run_dir / "attempts").iterdir()), ["a001"])

    def test_withheld_files_that_do_not_check_stop_a_run(self):
        import shutil
        for change in ("changed", "extra", "missing", "absent"):
            with run_reviews.Scratch() as tmp:
                held = Path(tmp) / "withheld"
                if change != "absent":
                    if withheld.verify():
                        self.skipTest("needs the withheld task files")
                    shutil.copytree(str(withheld.DEFAULT), str(held))
                    one = sorted(held.rglob("meta.json"))[0]
                    if change == "changed":
                        one.write_text(one.read_text(encoding="utf-8") + " ", encoding="utf-8")
                    elif change == "extra":
                        (one.parent / "hidden_tests" / "extra.py").write_text("x = 1\n", encoding="utf-8")
                    else:
                        one.unlink()
                stub = Path(tmp) / "stub.json"
                stub.write_text("[{}]", encoding="utf-8")
                said = io.StringIO()
                with contextlib.redirect_stderr(said):
                    status = run_reviews.main([str(Path(tmp) / "run")] + self.COMMON
                                              + ["--stub", str(stub), "--withheld", str(held)])
                self.assertEqual(status, 2, change)
                self.assertIn("the withheld task files do not check", said.getvalue(), change)
                self.assertFalse((Path(tmp) / "run" / "snapshot").exists(), change)

    def test_uncommitted_changes_stop_a_run_that_calls_models(self):
        head, _ = run_reviews.checkout_state()
        with run_reviews.Scratch() as tmp:
            said = io.StringIO()
            with mock.patch.object(run_reviews, "checkout_state", return_value=(head, True)), \
                    contextlib.redirect_stderr(said):
                status = run_reviews.main([str(Path(tmp) / "run")] + self.COMMON + ["--max-calls", "1"])
            self.assertEqual(status, 2)
            self.assertIn("uncommitted changes", said.getvalue())
            self.assertFalse((Path(tmp) / "run").exists())


if __name__ == "__main__":
    unittest.main()
