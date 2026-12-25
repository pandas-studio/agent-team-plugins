"""Checks of evidence.py against records shaped like the two CLIs' own.

Run: python3 -m unittest benchmarks/stage0/test_evidence.py
"""

import json
import os
import shutil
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

    def test_a_line_that_is_no_record_leaves_no_model(self):
        path = self.rollout()
        write_lines(path, codex_session())
        whole = path.read_text(encoding="utf-8")
        path.write_text(whole + "\n  \n", encoding="utf-8")
        self.assertEqual(evidence.collect("codex", self.home)["model_observed"], "model-a")
        hidden = json.dumps({"type": "turn_context", "payload": {"model": "model-small"}})
        for name, extra in (("not JSON", "not json\n"), ("a list", "[1, 2]\n"), ("cut short", hidden[:-4] + "\n"),
                            ("nested too deep", "[" * 100000 + "\n")):
            path.write_text(whole + extra, encoding="utf-8")
            got = evidence.collect("codex", self.home)
            self.assertIsNone(got["model_observed"], name)
            self.assertEqual(got["models"], ["model-a"], name)
            self.assertEqual(got["details"]["records_with_a_broken_line"], 1, name)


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

    def test_a_line_that_is_no_record_leaves_no_model(self):
        path = self.transcript()
        hidden = json.dumps(claude_line("m2", model="model-small", input_tokens=1))
        for name, extra in (("cut short", hidden[:-4] + "\n"), ("nested too deep", "[" * 100000 + "\n")):
            write_lines(path, [claude_line("m1", input_tokens=1)])
            self.assertEqual(evidence.collect("claude", self.home)["model_observed"], "model-b", name)
            path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")
            got = evidence.collect("claude", self.home)
            self.assertIsNone(got["model_observed"], name)
            self.assertEqual(got["details"]["records_with_a_broken_line"], 1, name)

    def test_a_model_name_that_cannot_be_written_is_not_a_model(self):
        write_lines(self.transcript(), [claude_line("m1", model="\ud800", input_tokens=1)])
        got = evidence.collect("claude", self.home)
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["models"], [])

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

    def test_an_effort_of_null_is_not_an_effort(self):
        path = self.home / ".claude" / "projects" / "effort" / "s1.jsonl"
        for recorded, expected in (([], None), ([None], None), (["high"], "high"), (["high", "high"], "high"),
                                   (["high", None], "high, null"), (["low", "high"], "high, low"),
                                   (["null"], "null"), ([""], None), (["", None], None)):
            with self.subTest(recorded=recorded):
                lines = [dict(claude_line("m%d" % at), effort=effort) for at, effort in enumerate(recorded)]
                write_lines(path, lines or [claude_line("m0")])
                got = evidence.collect("claude", self.home)
                self.assertEqual(got["model_observed"], "model-b")
                self.assertEqual(got["details"]["effort"], expected)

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
        got = evidence.collect("codex", self.home)
        self.assertEqual(got["models"], ["model-a"])
        self.assertIsNone(got["model_observed"])
        self.assertEqual(got["details"]["unexpected_entries"],
                         [".codex/sessions/a/b/c/d/rollout-1.jsonl", ".codex/sessions/a/b/c/other.jsonl",
                          ".codex/sessions/rollout-1.jsonl"])

    def test_an_entry_that_could_hold_another_record_leaves_no_model(self):
        other = [claude_line("x1", model="model-small", input_tokens=1)]
        projects = self.home / ".claude" / "projects"
        elsewhere = self.home / "elsewhere"
        write_lines(elsewhere / "two.jsonl", other)
        rows = [
            ("a transcript below subagents/", lambda: write_lines(projects / "-work-repo" / "one" / "subagents" / "deep" / "x.jsonl", other)),
            ("a transcript beside subagents/", lambda: write_lines(projects / "-work-repo" / "one" / "other" / "x.jsonl", other)),
            ("a transcript at the top", lambda: write_lines(projects / "x.jsonl", other)),
            ("a project that is a link", lambda: os.symlink(str(elsewhere), str(projects / "q"))),
            ("a link to a file, under another name", lambda: os.symlink(str(elsewhere / "two.jsonl"), str(projects / "-work-repo" / "notes"))),
        ]
        for name, make in rows:
            with self.subTest(name):
                shutil.rmtree(str(projects), ignore_errors=True)
                write_lines(projects / "-work-repo" / "one.jsonl", [claude_line("m1", input_tokens=1)])
                self.assertEqual(evidence.collect("claude", self.home)["model_observed"], "model-b")
                make()
                got = evidence.collect("claude", self.home)
                self.assertIsNone(got["model_observed"])
                self.assertEqual(len(got["details"]["unexpected_entries"]), 1)
                self.assertIn("could hold another", got["source"])

    def test_other_files_beside_the_records_change_nothing(self):
        projects = self.home / ".claude" / "projects"
        write_lines(projects / "-work-repo" / "one.jsonl", [claude_line("m1", input_tokens=1)])
        write_lines(projects / "-work-repo" / "one" / "subagents" / "agent-1.jsonl", [claude_line("s1", input_tokens=1)])
        (projects / "-work-repo" / "one" / "tool-results").mkdir()
        (projects / "-work-repo" / "one" / "tool-results" / "out.txt").write_text("x", encoding="utf-8")
        (self.home / ".claude" / "debug").mkdir()
        os.symlink("nowhere", str(self.home / ".claude" / "debug" / "latest"))
        got = evidence.collect("claude", self.home)
        self.assertEqual(got["model_observed"], "model-b")
        self.assertEqual(got["details"]["unexpected_entries"], [])


class Strict(Home):
    """One reader for both CLIs: bytes cut at LF, each line valid UTF-8 and one JSON object."""

    def records(self, kind):
        if kind == "codex":
            return self.home / ".codex" / "sessions" / "2026" / "12" / "24" / "rollout-a.jsonl", "model-a"
        return self.home / ".claude" / "projects" / "-work-repo" / "one.jsonl", "model-b"

    def good(self, kind, text="plain"):
        if kind == "codex":
            return [json.dumps(record, ensure_ascii=False) for record in codex_session()
                    + [{"type": "response_item", "payload": {"type": "message", "text": text}}]]
        record = claude_line("m1", input_tokens=1)
        record["message"]["content"] = text
        return [json.dumps(record, ensure_ascii=False)]

    def other(self, kind, model="model-small"):
        if kind == "codex":
            return json.dumps({"type": "turn_context", "payload": {"model": model}})
        return json.dumps(claude_line("m2", model=model, input_tokens=1))

    def collect(self, kind, data):
        path, _ = self.records(kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return evidence.collect(kind, self.home)

    def test_what_a_json_text_may_hold_is_not_a_line_end(self):
        for kind in ("codex", "claude"):
            approved = self.records(kind)[1]
            for name, text, end in (("U+2028", "a\u2028b", "\n"), ("U+2029", "a\u2029b", "\n"), ("U+0085", "a\x85b", "\n"),
                                    ("form feed and vertical tab", "a\x0c\x0bb", "\n"), ("CR LF line ends", "plain", "\r\n"),
                                    ("no final line end", "plain", "")):
                lines = self.good(kind, text)
                data = "\n".join(lines).replace("\n", end or "\n") + end
                got = self.collect(kind, data.encode("utf-8"))
                self.assertEqual(got["model_observed"], approved, (kind, name))
                self.assertEqual(got["details"]["records_with_a_broken_line"], 0, (kind, name))

    def test_a_record_that_is_damaged_leaves_no_model(self):
        for kind in ("codex", "claude"):
            approved = self.records(kind)[1]
            whole = ("\n".join(self.good(kind)) + "\n").encode("utf-8")
            self.assertEqual(self.collect(kind, whole)["model_observed"], approved, kind)
            hidden = self.other(kind).encode("utf-8")
            marker = b'"turn_context"' if kind == "codex" else b'"assistant"'
            rows = [
                ("a byte that is not UTF-8 in the record's type", hidden.replace(marker, marker[:5] + b"\xff" + marker[5:])),
                ("a byte that is not UTF-8 in a text", hidden.replace(b"model-small", b"model-\xffsmall")),
                ("cut short", hidden[:-4]),
                ("two objects on one line", hidden + b" " + hidden),
                ("NaN", b'{"value": NaN}'),
                ("an infinity", b'{"value": -Infinity}'),
            ]
            for name, line in rows:
                got = self.collect(kind, whole + line + b"\n")
                self.assertIsNone(got["model_observed"], (kind, name))
                self.assertEqual(got["details"]["records_with_a_broken_line"], 1, (kind, name))

    def test_a_key_given_twice_leaves_no_model(self):
        # json.loads keeps the last of two equal keys: the approved model would replace the other unseen
        rows = {
            "codex": [("model", '{"type":"turn_context","payload":{"model":"model-small","model":"model-a"}}'),
                      ("payload", '{"type":"turn_context","payload":{"model":"model-small"},"payload":{}}'),
                      ("type", '{"type":"turn_context","type":"other","payload":{"model":"model-small"}}')],
            "claude": [("model", '{"type":"assistant","message":{"model":"model-small","model":"model-b"}}'),
                       ("model, the first null", '{"type":"assistant","message":{"model":null,"model":"model-b"}}'),
                       ("message", '{"type":"assistant","message":{"model":"model-small"},"message":{}}'),
                       ("type", '{"type":"assistant","type":"user","message":{"model":"model-small"}}')],
        }
        for kind in ("codex", "claude"):
            approved = self.records(kind)[1]
            whole = "\n".join(self.good(kind)) + "\n"
            for name, line in rows[kind]:
                got = self.collect(kind, (whole + line + "\n").encode("utf-8"))
                self.assertIsNone(got["model_observed"], (kind, name))
                self.assertEqual(got["models"], [approved], (kind, name))
                self.assertEqual(got["details"]["records_with_a_broken_line"], 1, (kind, name))

    def test_the_records_of_a_file_are_read_one_at_a_time(self):
        path, _ = self.records("claude")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(claude_line("m1", input_tokens=1)) + "\nnot json\n", encoding="utf-8")
        broken = set()
        records = evidence._records(path, broken)
        self.assertEqual(next(records)["message"]["id"], "m1")
        self.assertEqual(broken, set())
        self.assertEqual(list(records), [])
        self.assertEqual(broken, {str(path)})

    def test_a_model_entry_that_names_no_model_leaves_no_model(self):
        for kind in ("codex", "claude"):
            approved = self.records(kind)[1]
            whole = "\n".join(self.good(kind)) + "\n"
            for name, value in (("cannot be written as UTF-8", "\ud800"), ("blank", "  "), ("empty", ""),
                                ("a number", 7), ("null", None), ("a list", [approved])):
                got = self.collect(kind, (whole + self.other(kind, value) + "\n").encode("utf-8"))
                self.assertIsNone(got["model_observed"], (kind, name))
                self.assertEqual(got["models"], [approved], (kind, name))
                self.assertEqual(got["details"]["records_with_a_broken_line"], 1, (kind, name))


class Other(Home):
    def test_a_stub_record_that_is_not_strict_json(self):
        path = self.home / ".stage0-stub" / "session.json"
        path.parent.mkdir()
        for name, text in (("nested too deep", "[" * 100000), ("a key twice", '{"model": "other", "model": "m"}'),
                           ("NaN", '{"model": "m", "usage": NaN}'), ("not UTF-8", '{"model": "m\udcff"}')):
            path.write_bytes(text.encode("utf-8", "surrogateescape"))
            self.assertIsNone(evidence.collect("stub", self.home)["model_observed"], name)
        path.write_text('{"model": "m"}', encoding="utf-8")
        self.assertEqual(evidence.collect("stub", self.home)["model_observed"], "m")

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
