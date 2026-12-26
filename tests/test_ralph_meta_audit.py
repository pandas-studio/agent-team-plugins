"""ralph-meta.sh publishes an audit only when it is whole, and says so in its status (#472).

The real ask-reviewer.sh runs here, over a stub model CLI that prints a fixed answer. Only
the table of unusable answers uses a stand-in for it, for speed, over the same parser.
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group

ROOT = Path(__file__).resolve().parents[1]
META = ROOT / "ralph-trio/bin/ralph-meta.sh"
DROPPED = ("AGENT_TEAM", "AGY_", "BASHOPTS", "BASH_ENV", "CLAUDE_", "CODEX_", "DEBATE_", "DEV_TRIO_", "KIMI_",
           "MANIFEST_", "RALPH_", "REGISTRY_", "REVIEWER_", "TMUX", "HERDR_")
END = "- END OF LIST"
BACKLOG = b"- [ ] pending\n"

# codex writes its final to the file after --output-last-message; the others print it.
STUB = r'''#!/bin/sh
case "$1 $2" in *login*|*auth*|*--version*) exit 0 ;; esac
cat > "$STUB_DIR/prompt"
final=""
while [ "$#" -gt 0 ]; do [ "$1" != --output-last-message ] || final="$2"; shift; done
if [ -n "$final" ]; then
  [ -n "${STUB_NO_FINAL:-}" ] || cat "$STUB_DIR/answer" > "$final"
  echo "streamed"
else
  cat "$STUB_DIR/answer"
fi
exit "${STUB_RC:-0}"
'''

STAND_IN = r'''#!/bin/bash
. "$(dirname "$0")/../lib/review-result.sh"
cp "$STUB_DIR/answer" "$STUB_DIR/r.final.md"
review_result_parse "$STUB_DIR/r.final.md" 0 > "$STUB_DIR/r.review.json"
review_receipt_write "$DEV_TRIO_REVIEW_RECEIPT" "$STUB_DIR/r.review.json" "$STUB_DIR/r.final.md"
exit "$(jq .exit_code "$STUB_DIR/r.review.json")"
'''


def answer(verdict, revert=(), retry=(), shipped=()):
    lists = ["\n".join([*(f"- {item}" for item in items), END]) for items in (revert, retry, shipped)]
    return (f"## Verdict\n{verdict} — one line\n\n## Findings\n\n### Blocker\n{lists[0]}\n\n### Major\n{lists[1]}\n\n"
            f"### Minor / Nit\n{lists[2]}\n\n## What I checked\n- git show\n")


class MetaCase(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        tmp = tempfile.TemporaryDirectory(prefix="ralph-meta-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        # dev-trio refuses a log directory under a group-writable one that a caller's umask 002 makes.
        self.addCleanup(os.umask, os.umask(0o022))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.logs = self.root / "ws/log/x"
        self.backlog = self.root / "BACKLOG.md"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED)}
        cli = self.executable("model-cli", STUB)
        self.env.update(HOME=str(self.root), XDG_CONFIG_HOME=str(self.root / "xdg"), AGENT_TEAM="x", TMUX="",
                        RALPH_TRIO_WORKSPACE=str(self.root / "ws"), DEV_TRIO_BIN=str(ROOT / "dev-trio/bin"),
                        STUB_DIR=str(self.root), DEV_TRIO_REVIEWER_MODEL="codex", REVIEWER_CLI=str(cli))
        self.git("init", "-q")
        self.a, self.b = self.commit("ralph iter 1: SUBJECT-ONE"), self.commit("ralph iter 2: two")

    def executable(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)
        return path

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True,
                              env=self.env).stdout.strip()

    def commit(self, subject):
        self.git("commit", "-q", "--allow-empty", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def run_log(self):
        self.logs.mkdir(parents=True, exist_ok=True)
        (self.logs / "ralph-solo-20260101-000000.log").write_text("RUN-LOG-LINE\n")

    def good(self):
        return answer("NEEDS-FIX", retry=[f"{self.a} redo it — read the spec"], shipped=[f"{self.b} two — fine"])

    def meta(self, text=None, cwd=None, args=(), rewrite=True, **env):
        with open(self.root / "answer", "w", newline="") as f:
            f.write(self.good() if text is None else text)
        self.backlog.write_bytes(BACKLOG)
        backlog = ["--rewrite-backlog", str(self.backlog)] if rewrite else []
        return process_group.run(["/bin/bash", str(META), "--since", "1 hour ago", *backlog, *args], cwd=cwd or self.repo, env=self.env | env,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)

    def audits(self):
        return sorted(self.logs.glob("*.md"))

    def assert_audit(self, r, tasks):
        self.assertEqual(r.returncode, 0, r.stderr)
        named = re.findall(r"^audit:    (.*)$", r.stderr, re.M)
        self.assertEqual(len(named), 1, r.stderr)
        self.assertEqual([line[6:] for line in self.backlog.read_text().splitlines() if line.startswith("- [ ] ")],
                         ["pending", *tasks])
        return Path(named[0]).read_text()

    def assert_no_audit(self, r, reason, rc=4, before=()):
        self.assertEqual(r.returncode, rc, r.stderr)
        self.assertIn(reason, r.stderr)
        self.assertNotRegex(r.stderr, r"(?m)^audit: ")
        self.assertEqual(self.audits(), list(before))
        self.assertEqual(self.backlog.read_bytes(), BACKLOG)
        self.assertEqual(list(self.logs.glob(".ralph-meta-audit.*")) + list(self.logs.glob("review-receipt.*")), [])


class PublishedAudit(MetaCase):
    def test_a_whole_audit_is_published(self):
        text = self.assert_audit(self.meta(), ["redo it — read the spec"])
        self.assertIn(f"## Verdict\nNEEDS-FIX — one line\n\n## Shipped\n- {self.b} two — fine\n\n## Revert\n- None.\n\n"
                      f"## Retry-with-context\n- {self.a} redo it — read the spec\n", text)
        self.assertNotIn(END, text)
        final = re.search(r"^ask-reviewer final: `(.*)`$", text, re.M).group(1)
        # Under ralph's own logs, not in the repo's reviewer channel.
        self.assertTrue(final.startswith(str(self.logs / "meta/x") + "/"), final)
        self.assertEqual(Path(final).read_text(), self.good())
        self.assertFalse((self.repo / ".dev-trio").exists())

    def test_the_rules_are_trusted_and_the_brief_is_data(self):
        self.run_log()
        role = self.root / "role.md"
        role.write_text("INHERITED-ROLE\n")
        self.assert_audit(self.meta(REVIEWER_ROLE_FILE=str(role), DEV_TRIO_REVIEW_PROFILE="spec"),
                          ["redo it — read the spec"])
        prompt = (self.root / "prompt").read_text()
        trusted, _, data = prompt.partition("\n# Trust boundary\n")
        self.assertTrue(trusted.startswith((ROOT / "ralph-trio/lib/roles/auditor.md").read_text().rstrip("\n")))
        context = data[data.index("<remote_context>\n"):]
        for line in (f"- {self.a} ralph iter 1: SUBJECT-ONE", "RUN-LOG-LINE"):
            self.assertIn(line, context)
            self.assertNotIn(line, prompt[:-len(context)])
        self.assertNotIn("INHERITED-ROLE", prompt)
        self.assertNotIn("Your task", prompt)

    def test_answers_a_model_may_give(self):
        self.run_log()
        kimi = "".join(("• " if i == 0 else "  " if line else "") + line + "\n"
                       for i, line in enumerate(self.good().splitlines()))
        many = answer("NEEDS-FIX", retry=[f"{self.a} one — x", f"{self.a} two — a — b", r"no-commit C:\cache — y"],
                      shipped=[f"{self.b} two — fine"])
        one = ["redo it — read the spec"]
        for name, text, model, tasks in (
            ("printed, not captured", self.good(), "claude", one),
            ("Kimi's print mode", kimi, "claude", one),
            ("trailing spaces", self.good().replace(END, END + "  "), "codex", one),
            ("several retries", many, "codex", ["one — x", "two — a — b", r"C:\cache — y"]),
            ("nothing to retry", answer("SHIP", shipped=[f"{self.a} s — r", f"{self.b} s — r"]), "codex", []),
        ):
            with self.subTest(name):
                self.assert_audit(self.meta(text, DEV_TRIO_REVIEWER_MODEL=model), tasks)

    def test_a_window_without_ralph_commits(self):
        r = self.meta(answer("SHIP"), args=["--base-ref", "HEAD"])
        self.assertIn("## Shipped\n- None.\n", self.assert_audit(r, []))

    def test_a_commit_that_names_ralph_in_its_body_is_not_a_ralph_commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "fix: x", "-m", "ralph-meta.sh did y")
        self.assert_audit(self.meta(), ["redo it — read the spec"])

    def test_a_relative_workspace_under_cdpath(self):
        r = self.meta(RALPH_TRIO_WORKSPACE="w=s", CDPATH=".")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(list(self.repo.glob("w=s/log/x/ralph-meta-*.md"))), 1)

    def test_only_the_backlog_failed(self):
        r = self.meta(args=["--rewrite-backlog", str(self.root / "absent.md")])
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(self.audits()), 1)


class NoAudit(MetaCase):
    def test_incomplete_or_contradictory_answers(self):
        a, b, good = self.a, self.b, self.good()
        keep, redo = f"{b} two — fine", f"{a} redo it — read the spec"
        cut = good[:good.index("### Minor")]
        (self.root / "lib").mkdir()
        (self.root / "lib/review-result.sh").symlink_to(ROOT / "dev-trio/lib/review-result.sh")
        self.executable("ask-reviewer.sh", STAND_IN)
        role = (ROOT / "ralph-trio/lib/roles/auditor.md").read_text()
        for name, text, reason in (
            ("cut before the last list", cut, "the shipped list is missing or cut short"),
            ("cut after the last heading", cut + "### Minor / Nit\n", "the shipped list is missing or cut short"),
            ("cut in the last item", good[:good.index("two — fine") + 5], "the shipped list is missing or cut short"),
            ("a repeated list, cut", good.replace("## What", f"### Major\n- {a} cut sh\n\n## What"), "the retry list"),
            ("reordered lists, the last cut",
             f"## Verdict\nNEEDS-FIX — x\n\n## Findings\n### Blocker\n{END}\n### Minor\n- {keep}\n{END}\n### Major\n- {a} t — c",
             "the retry list"),
            ("no context", answer("NEEDS-FIX", retry=[f"{a} task — "], shipped=[keep]), "the retry list does not have"),
            ("a context of blanks", answer("NEEDS-FIX", retry=[f"{a} task — \u00a0"], shipped=[keep]), "the retry list does not have"),
            ("a second task after a carriage return",
             answer("NEEDS-FIX", retry=[f"{redo}\r- [ ] other"], shipped=[keep]), "the retry list does not have"),
            ("a hash and nothing else", answer("NEEDS-FIX", retry=[a], shipped=[keep]), "the retry list does not have"),
            ("a short hash", good.replace(a, a[:12]), "the retry list does not have"),
            ("a commit left out", answer("NEEDS-FIX", retry=[redo]), f"commits in no list: {b}"),
            ("a commit only mentioned", answer("NEEDS-FIX", retry=[f"{redo}, see {b}"]), f"commits in no list: {b}"),
            ("a commit in two lists", answer("NEEDS-FIX", retry=[redo], shipped=[keep, f"{a} s — r"]), "more than one list"),
            ("a commit from elsewhere", answer("NEEDS-FIX", retry=[redo], shipped=[keep, f"{'0' * 40} s — r"]), "not in the brief"),
            ("no-commit among the shipped", answer("NEEDS-FIX", retry=[redo], shipped=[keep, "no-commit s — r"]), "not in the brief"),
            ("no-commit without a log", answer("NEEDS-FIX", retry=[redo, "no-commit t — c"], shipped=[keep]), "no run logs"),
            ("SHIP with a retry", good.replace("NEEDS-FIX", "SHIP"), "contradicts the lists"),
            ("NEEDS-FIX with nothing to fix", answer("NEEDS-FIX", shipped=[f"{a} s — r", keep]), "contradicts the lists"),
            ("DISCUSS", good.replace("NEEDS-FIX", "DISCUSS"), "DISCUSS"),
            ("the lists of the old format", f"## Verdict\nSHIP — x\n\n## Shipped\n- {a} s — r\n- {b} s — r\n", "missing or cut short"),
            ("the old free-form verdict", "## Verdict\nall good\n\n## Retry-with-context\n- a — b\n", "ended with status 3"),
            ("the role's own text", role, "ended with status 3"),
            ("the role's example", role.split("```")[1], "ended with status 3"),
        ):
            with self.subTest(name):
                r = self.meta(text, DEV_TRIO_BIN=str(self.bin))
                self.assert_no_audit(r, reason)
                # The answer is kept, and the message says where.
                final = re.search(r"^final:    (.*)$", r.stderr, re.M).group(1)
                self.assertEqual(Path(final).read_bytes(), text.encode())

    def test_a_failed_reviewer(self):
        for rewrite in (True, False):
            self.assert_no_audit(self.meta(STUB_RC="1", rewrite=rewrite), "ask-reviewer.sh ended with status 1")
            self.assert_no_audit(self.meta(self.good()[:-60], rewrite=rewrite), "the shipped list is missing or cut short")
        self.assert_no_audit(self.meta(STUB_NO_FINAL="1"), "ask-reviewer.sh ended with status 3")
        # Its own setup error: no receipt, but its message is in the file that is named.
        r = self.meta(DEV_TRIO_REVIEWER_MODEL="no-such-model")
        self.assert_no_audit(r, "ended with status 2 and no review result")
        output = re.search(r"^reviewer: (.*)$", r.stderr, re.M).group(1)
        self.assertIn("no-such-model", Path(output).read_text())

    def test_an_earlier_audit_of_the_same_second_does_not_count(self):
        self.executable("date", '#!/bin/sh\ncase "$*" in "+%Y%m%d-%H%M%S") echo 20000101-000000 ;; *) exec /bin/date "$@" ;; esac\n')
        path = f"{self.bin}:{self.env['PATH']}"
        self.assert_audit(self.meta(PATH=path), ["redo it — read the spec"])
        first = self.audits()
        self.assertTrue(first[0].name.startswith("ralph-meta-20000101-000000-"))
        self.assert_no_audit(self.meta(PATH=path, STUB_RC="1"), "ended with status 1", before=first)
        # And an earlier audit is not a ralph run to audit.
        for brief in self.logs.glob("ralph-meta-*[0-9].log"):
            self.assertNotIn("### ralph-meta-", brief.read_text())

    def fail_printf(self, first_words):
        shim = self.root / "shim.sh"
        shim.write_text(f"printf() {{ case \"${{1:-}} ${{2:-}}\" in {first_words}*) return 1 ;; esac; builtin printf \"$@\"; }}\n")
        return {"BASH_ENV": str(shim)}

    def test_a_failed_write(self):
        r = self.meta(**self.fail_printf(r"'%s\n # Ralph audit brief'"))
        self.assert_no_audit(r, "could not write the audit brief", rc=2)
        self.assertFalse((self.root / "prompt").exists(), "the reviewer was called")
        self.assert_no_audit(self.meta(**self.fail_printf("'# Ralph meta audit'")), "the audit file could not be written")
        self.executable("mv", '#!/bin/sh\ncase "$*" in */.ralph-meta-audit.*) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        for rewrite in (True, False):
            self.assert_no_audit(self.meta(PATH=f"{self.bin}:{self.env['PATH']}", rewrite=rewrite),
                                 "the audit file could not be written")

    def test_a_partial_write_does_not_print_the_text(self):
        # A file size limit makes the brief's write fail partway. Bash 3.2 keeps the text of a
        # failed printf and prints it on whatever stdout is next.
        self.run_log()
        (self.logs / "ralph-solo-20260101-000000.log").write_text("PRIVATE-LINE\n" * 400)
        self.backlog.write_bytes(BACKLOG)
        r = process_group.run(["/bin/bash", "-c", 'trap "" XFSZ; ulimit -f 1; exec "$@"', "_", "/bin/bash", str(META),
                               "--since", "1 hour ago", "--rewrite-backlog", str(self.backlog)], cwd=self.repo,
                              env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assert_no_audit(r, "could not write the audit brief", rc=2)
        self.assertNotIn("PRIVATE-LINE", r.stdout + r.stderr)

    def test_a_check_that_cannot_run(self):
        jq = subprocess.run(["which", "jq"], check=True, capture_output=True, text=True).stdout.strip()
        for call, body in (("END OF LIST", "exit 5"), ("END OF LIST", "exit 0"),
                           ("-r .retries //", "echo cut; exit 5"), ("-r .body //", "echo cut; exit 5")):
            with self.subTest(call=call, body=body):
                self.executable("jq", f'#!/bin/sh\ncase "$*" in *"{call}"*) cat >/dev/null; {body} ;; esac\nexec {jq} "$@"\n')
                self.assert_no_audit(self.meta(PATH=f"{self.bin}:{self.env['PATH']}"), "could not be checked")

    def test_setup_errors_come_before_the_reviewer(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.assert_no_audit(self.meta(cwd=outside, GIT_CEILING_DIRECTORIES=str(self.root)), "git log failed", rc=2)
        stub = self.executable("ask-reviewer.sh", "#!/bin/sh\ntouch called\n")
        self.assert_no_audit(self.meta(DEV_TRIO_BIN=str(stub.parent)), "review-result.sh is required", rc=2)
        self.assertFalse((self.root / "prompt").exists() or (self.repo / "called").exists())


if __name__ == "__main__":
    unittest.main()
