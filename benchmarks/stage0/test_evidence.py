"""Checks of evidence.py against records shaped like the two CLIs' own.

Run: python3 -m unittest benchmarks/stage0/test_evidence.py
"""

import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evidence  # noqa: E402


def write_lines(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


def codex_session(model="model-a", total=120):
    return [
        {"type": "session_meta", "payload": {"cli_version": "0.179.0", "cwd": "/work/repo"}},
        {"type": "turn_context", "payload": {"model": model, "sandbox_policy": {"type": "read-only"},
                                             "approval_policy": "never", "effort": "high"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60}}}},
        {"type": "response_item", "payload": {"type": "message"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": total}}}},
    ]


def claude_line(message_id, model="model-b", **usage):
    return {"type": "assistant", "version": "2.1.354",
            "message": {"id": message_id, "model": model, "usage": usage}}


class Home(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)


class Codex(Home):
    def rollout(self, name="rollout-1.jsonl"):
        return self.home / ".codex" / "sessions" / "2026" / "12" / "23" / name

    def test_one_session(self):
        write_lines(self.rollout(), codex_session())
        got = evidence.collect("codex", self.home)
        self.assertEqual(got["model_observed"], "model-a")
        self.assertEqual(got["models"], ["model-a"])
        self.assertEqual(got["usage"], {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})
        self.assertEqual(got["details"]["sandbox_policy"], {"type": "read-only"})
        self.assertEqual(got["details"]["approval_policy"], "never")
        self.assertEqual(got["details"]["cli_version"], "0.179.0")

    def test_no_record(self):
        got = evidence.collect("codex", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIsNone(got["usage"])
        self.assertEqual(got["models"], [])

    def test_two_models_in_one_session(self):
        write_lines(self.rollout(), codex_session() + [{"type": "turn_context", "payload": {"model": "model-z"}}])
        got = evidence.collect("codex", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], ["model-a", "model-z"])

    def test_two_sessions(self):
        write_lines(self.rollout("rollout-1.jsonl"), codex_session())
        write_lines(self.rollout("rollout-2.jsonl"), codex_session())
        got = evidence.collect("codex", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], ["model-a"])
        self.assertIsNone(got["usage"])
        self.assertEqual(got["details"]["sessions"], 2)

    def test_record_without_a_model_or_usage(self):
        write_lines(self.rollout(), [{"type": "session_meta", "payload": {}},
                                     {"type": "turn_context", "payload": {"model": 7}}])
        got = evidence.collect("codex", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIsNone(got["usage"])

    @unittest.skipIf(os.geteuid() == 0, "root can list any directory")
    def test_a_directory_that_cannot_be_listed(self):
        day = self.home / ".codex" / "sessions" / "2026" / "12" / "24"
        write_lines(day / "rollout-a.jsonl", codex_session())
        other = self.home / ".codex" / "sessions" / "2026" / "12" / "25"
        write_lines(other / "rollout-b.jsonl", codex_session(model="model-small"))
        other.chmod(0)
        self.addCleanup(other.chmod, 0o755)
        got = evidence.collect("codex", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIn("could not be read", got["source"])

    def test_broken_lines_are_skipped(self):
        path = self.rollout()
        write_lines(path, codex_session())
        path.write_text("not json\n[1, 2]\n" + path.read_text(encoding="utf-8") + "{\"type\": \n", encoding="utf-8")
        self.assertEqual(evidence.collect("codex", self.home)["model_observed"], "model-a")


class Claude(Home):
    def transcript(self, name="one.jsonl"):
        return self.home / ".claude" / "projects" / "-work-repo" / name

    def test_one_session(self):
        write_lines(self.transcript(), [
            {"type": "user", "message": {"role": "user"}},
            claude_line("m1", input_tokens=10, output_tokens=1, cache_read_input_tokens=5),
            claude_line("m1", input_tokens=10, output_tokens=4, cache_read_input_tokens=5),
            claude_line("m2", input_tokens=20, output_tokens=6, service_tier="standard"),
        ])
        got = evidence.collect("claude", self.home)
        self.assertEqual(got["model_observed"], "model-b")
        self.assertEqual(got["usage"], {"input_tokens": 30, "output_tokens": 10, "cache_read_input_tokens": 5})
        self.assertEqual(got["details"]["cli_version"], "2.1.354")

    def test_no_record(self):
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIsNone(got["usage"])

    def test_two_models(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1), claude_line("m2", model="model-small", input_tokens=1)])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], ["model-b", "model-small"])

    def test_two_sessions(self):
        write_lines(self.transcript("one.jsonl"), [claude_line("m1", input_tokens=1)])
        write_lines(self.transcript("two.jsonl"), [claude_line("m2", input_tokens=1)])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], ["model-b"])
        self.assertIsNone(got["usage"])

    def test_transcript_without_an_assistant_line(self):
        write_lines(self.transcript(), [{"type": "user", "message": {"role": "user"}}])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIsNone(got["usage"])


    def test_a_subagent_on_another_model(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1)])
        write_lines(self.home / ".claude" / "projects" / "-work-repo" / "one" / "subagents" / "agent-1.jsonl",
                    [claude_line("s1", model="model-small", input_tokens=5)])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], ["model-b", "model-small"])
        self.assertEqual(got["details"]["subagent_transcripts"], 1)

    def test_a_subagent_on_the_same_model_adds_its_usage(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1, output_tokens=2)])
        write_lines(self.home / ".claude" / "projects" / "-work-repo" / "one" / "subagents" / "agent-1.jsonl",
                    [claude_line("s1", input_tokens=5, output_tokens=7)])
        got = evidence.collect("claude", self.home)
        self.assertEqual(got["model_observed"], "model-b")
        self.assertEqual(got["usage"], {"input_tokens": 6, "output_tokens": 9})

    def subagent(self, name="agent-1.jsonl"):
        return self.home / ".claude" / "projects" / "-work-repo" / "one" / "subagents" / name

    def test_every_transcript_has_to_name_the_model_itself(self):
        rows = [
            ("subagent with broken lines", [claude_line("m1", input_tokens=1)], "{not json\n"),
            ("subagent without an assistant line", [claude_line("m1", input_tokens=1)],
             json.dumps({"type": "user", "message": {"role": "user"}}) + "\n"),
            ("empty subagent", [claude_line("m1", input_tokens=1)], ""),
            ("empty session, subagent names the model", [], json.dumps(claude_line("s1", input_tokens=1)) + "\n"),
        ]
        for name, session, subagent in rows:
            with self.subTest(name):
                write_lines(self.transcript(), session)
                self.subagent().parent.mkdir(parents=True, exist_ok=True)
                self.subagent().write_text(subagent, encoding="utf-8")
                got = evidence.collect("claude", self.home)
                self.assertIsNone(got["model_observed"])
                self.assertEqual(got["models"], ["model-b"])
                self.assertEqual(got["details"]["transcripts_without_a_model"], 1)

    def test_a_subagent_transcript_that_cannot_be_read(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1)])
        write_lines(self.home / "elsewhere.jsonl", [claude_line("s1", input_tokens=1)])
        self.subagent().parent.mkdir(parents=True)
        os.symlink(str(self.home / "elsewhere.jsonl"), str(self.subagent()))
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["details"]["transcripts_without_a_model"], 1)

    @unittest.skipIf(os.geteuid() == 0, "root can list any directory")
    def test_a_directory_that_cannot_be_listed(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1)])
        hidden = self.subagent().parent
        hidden.mkdir(parents=True)
        write_lines(self.subagent(), [claude_line("s1", model="model-small", input_tokens=1)])
        hidden.chmod(0)
        self.addCleanup(hidden.chmod, 0o755)
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIn("could not be read", got["source"])

    def test_an_empty_model_name_is_not_a_model(self):
        write_lines(self.transcript(), [claude_line("m1", model="", input_tokens=1), claude_line("m2", model="  ")])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], [])
        self.assertEqual(got["details"]["transcripts_without_a_model"], 1)

    def test_a_message_id_that_is_not_text(self):
        write_lines(self.transcript(), [claude_line(["x"], input_tokens=1), claude_line({"a": 1}, input_tokens=2),
                                        claude_line("m1", input_tokens=4), claude_line("m1", input_tokens=4)])
        got = evidence.collect("claude", self.home)
        self.assertEqual(got["model_observed"], "model-b")
        self.assertEqual(got["usage"], {"input_tokens": 7})

    def test_a_synthetic_message_is_not_a_model(self):
        write_lines(self.transcript(), [claude_line("m1", input_tokens=1), claude_line("m2", model="<synthetic>")])
        self.assertEqual(evidence.collect("claude", self.home)["model_observed"], "model-b")


class Untrusted(Home):
    """The home directory was written by the container."""

    def elsewhere(self, kind):
        other = Path(self.tmp.name + "-elsewhere")
        self.addCleanup(lambda: __import__("shutil").rmtree(str(other), ignore_errors=True))
        if kind == "codex":
            path = other / ".codex" / "sessions" / "2026" / "12" / "23" / "rollout-1.jsonl"
            write_lines(path, codex_session())
        else:
            path = other / ".claude" / "projects" / "-work-repo" / "one.jsonl"
            write_lines(path, [claude_line("m1", input_tokens=1)])
        self.assertIsNotNone(evidence.collect(kind, other)["model_observed"])
        return other, path

    def test_a_record_that_is_a_link(self):
        for kind in ("codex", "claude"):
            other, record = self.elsewhere(kind)
            target = self.home / kind / record.relative_to(other)
            target.parent.mkdir(parents=True)
            os.symlink(str(record), str(target))
            got = evidence.collect(kind, self.home / kind)
            self.assertIsNone(got["model_observed"], kind)
            self.assertEqual(got["models"], [], kind)

    def test_a_directory_that_is_a_link(self):
        for kind, top in (("codex", ".codex"), ("claude", ".claude")):
            other, _ = self.elsewhere(kind)
            for depth in (1, 2):
                home = self.home / ("%s-%d" % (kind, depth))
                link = home.joinpath(*[top, "sessions" if kind == "codex" else "projects"][:depth])
                link.parent.mkdir(parents=True)
                os.symlink(str(other.joinpath(*link.relative_to(home).parts)), str(link))
                got = evidence.collect(kind, home)
                self.assertIsNone(got["model_observed"], (kind, depth))
                self.assertEqual(got["models"], [], (kind, depth))

    def test_a_record_that_is_a_fifo_does_not_block(self):
        path = self.home / ".codex" / "sessions" / "2026" / "12" / "23" / "rollout-1.jsonl"
        path.parent.mkdir(parents=True)
        os.mkfifo(str(path))
        signal.signal(signal.SIGALRM, lambda *_: os._exit(97))
        signal.alarm(20)
        try:
            got = evidence.collect("codex", self.home)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
        self.assertIsNone(got["model_observed"])

    def test_a_record_that_is_too_large(self):
        path = self.home / "big"
        path.write_bytes(b"x" * 100)
        self.assertEqual(evidence.read_regular(path, 100), b"x" * 100)
        self.assertIsNone(evidence.read_regular(path, 99))
        self.assertIsNone(evidence.read_regular(self.home, 99))
        self.assertIsNone(evidence.read_regular(self.home / "absent", 99))

    def test_only_paths_of_the_right_shape_are_read(self):
        write_lines(self.home / ".codex" / "sessions" / "rollout-1.jsonl", codex_session())
        write_lines(self.home / ".codex" / "sessions" / "a" / "b" / "c" / "d" / "rollout-1.jsonl", codex_session())
        write_lines(self.home / ".codex" / "sessions" / "a" / "b" / "c" / "other.jsonl", codex_session())
        self.assertEqual(evidence.collect("codex", self.home)["models"], [])
        write_lines(self.home / ".codex" / "sessions" / "a" / "b" / "c" / "rollout-1.jsonl", codex_session())
        self.assertEqual(evidence.collect("codex", self.home)["model_observed"], "model-a")


class Other(Home):
    def test_stub(self):
        write_lines(self.home / ".stage0-stub" / "session.json", [{"model": "m", "usage": {"input_characters": 3}}])
        got = evidence.collect("stub", self.home)
        self.assertEqual(got["model_observed"], "m")
        self.assertEqual(got["usage"], {"input_characters": 3})

    def test_unknown_cli(self):
        got = evidence.collect("agy", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertIn("no collector", got["source"])


if __name__ == "__main__":
    unittest.main()
