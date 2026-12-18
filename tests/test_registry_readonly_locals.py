"""A caller's readonly variable never changes what the registry runs (#437).

A script that sources lib/registry.sh may hold a readonly variable named like a
local of a registry function. `local` then fails, and a function that went on
would work with the caller's value: another model, another prompt, another
answer path. Every such call must return 3 and start nothing, unless the name
plays no part in it. Readonly IFS is the exception: it is a common idiom, so
the call must work, with every template element passed as written. An empty
IFS, readonly or not, must work the same way (#446).

The sweep runs on dev-trio's copy; test_vendored_copies.py holds the other
three to the same bytes.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "dev-trio" / "lib" / "registry.sh"
SHELLS = tuple(dict.fromkeys(s for s in ("/bin/bash", shutil.which("bash")) if s and os.path.exists(s)))
LOCAL_LINE = re.compile(r"^\s*local\s+(?P<rest>.*)$")
# registry_run_answer assigns these in a subshell, without `local`.
ANSWER_NAMES = ("tmp", "answer_path", "statuses", "inspect")
# Another model of the fixture, so that a readonly `id` would start it.
CALLER_VALUE = "other"

CALLS = {
    "run": "REGISTRY_WORKSPACE=/ws REGISTRY_CLI_LOG=/cl registry_run plain hello",
    "stdin": "registry_run stdin-model hello",
    "answer": 'registry_run_answer plain hello "$ANSWER"',
    "native": 'registry_run_answer native-model hello "$ANSWER"',
}
BASELINE_STARTED = {
    "run": "plain<--l></cl><--w></ws><hello>",
    "stdin": "plain<>stdin=hello",
    "answer": "plain<hello>",
    "native": "native<--o><ANSWER><hello>",
}
# Names each call must refuse; the sweep alone would accept "nothing changed".
COMMON = {"id", "prompt", "final_file", "workspace", "cli_log", "bin", "field", "a", "via",
          "def", "envvar", "val", "cmd", "merged", "cfg", "f", "problem", "reason", "tmpl", "REPLY", "argv"}
MUST_REFUSE = {
    "run": COMMON | {"has_prompt", "limit", "bytes", "LC_ALL", "ws", "lg"},
    "stdin": COMMON,
    "answer": COMMON | {"has_prompt", "limit", "bytes", "LC_ALL", "has", *ANSWER_NAMES},
    "native": COMMON | {"has_prompt", "limit", "bytes", "LC_ALL", "has", *ANSWER_NAMES},
}


def local_lines():
    """(line number, text after `local`) of every local declaration."""
    return [(number, match["rest"]) for number, line in enumerate(LIB.read_text().splitlines(), 1)
            if (match := LOCAL_LINE.match(line))]


def declared_names():
    names = set()
    for _, rest in local_lines():
        declaration = re.sub(r'"[^"]*"', "", rest.split("||")[0])
        names.update(re.sub(r"=.*", "", word) for word in declaration.split())
    return names


class ReadonlyLocalTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SHELLS, "no bash found")
        temp = tempfile.TemporaryDirectory(prefix="registry-readonly-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        # `reader` prints its stdin whatever its arguments; the others only with none.
        for name in ("plain", "other", "native", "override", "reader"):
            stub = self.root / name
            stub.write_text(
                "#!/bin/sh\n"
                f"{{ printf %s {name}; printf '<%s>' \"$@\"; }} >> \"$STARTED\"\n"
                + ("" if name == "reader" else "[ \"$#\" -gt 0 ] || ")
                + "printf 'stdin=%s' \"$(cat)\" >> \"$STARTED\"\n"
                + ('echo transcript; echo answer > "$2"\n' if name == "native" else "echo answer\n"))
            stub.chmod(0o755)
        plain, reader = str(self.root / "plain"), str(self.root / "reader")
        self.odd = ["\t tab \n", " sp ", "", "a\nb\\c"]
        self.config = self.root / "models.json"
        self.config.write_text(json.dumps({"models": {
            "plain": {"command": plain, "args": ["{prompt}"],
                      "workspace_args": ["--w", "{cwd}"], "log_args": ["--l", "{cli_log}"]},
            "other": {"command": str(self.root / "other"), "args": ["{prompt}"]},
            "stdin-model": {"command": plain, "args": [], "prompt_via": "stdin"},
            "native-model": {"command": str(self.root / "native"), "args": ["{prompt}"],
                             "final_args": ["--o", "{final}", "{prompt}"]},
            "odd": {"command": plain, "args": [*self.odd, "{prompt}"],
                    "workspace_args": [" w ", "{cwd}"], "log_args": ["\tl\n", "{cli_log}"]},
            "reply": {"command": plain, "env_command": "REPLY", "args": ["{prompt}"]},
            "stdin-ws": {"command": reader, "args": [], "prompt_via": "stdin",
                         "workspace_args": ["--w", "{cwd}"]},
            "stdin-log": {"command": reader, "args": [], "prompt_via": "stdin",
                          "log_args": ["--l", "{cli_log}"]},
            "stdin-both": {"command": reader, "args": [], "prompt_via": "stdin",
                           "workspace_args": ["--w", "{cwd}"], "log_args": ["--l", "{cli_log}"]},
        }, "roles": {}}))

    def call(self, shell, body, before=":", *, timeout=60, **env):
        """Run one call in a shell of its own: (rc, stdout, what started, the answer file)."""
        work = Path(tempfile.mkdtemp(dir=self.root))
        started, answer = work / "started", work / "answer"
        script = f'. "$1" || exit 99\n{before}\nst=0; {body} || st=$?; exit "$st"'
        with subprocess.Popen(
            [shell, "-c", script, "_", str(LIB)], cwd=work, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            env={"HOME": str(self.root), "PATH": os.environ["PATH"], "LC_ALL": "C",
                 "AGENT_TEAM_MODELS_CONFIG": str(self.config), "STARTED": str(started),
                 "ANSWER": str(answer), **env}) as proc:
            try:
                stdout, _ = proc.communicate(timeout=timeout)
            except BaseException:  # a timeout, or ^C: the group no longer gets the SIGINT
                # A hung subshell of the registry traps TERM and outlives `bash -c`.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass  # gone; macOS says EPERM when only the unreaped leader is left
                # wait(), not communicate(): a descendant that left the group would
                # hold the pipes open forever.
                proc.wait()
                raise
        ran = started.read_text().replace(str(answer), "ANSWER") if started.exists() else ""
        return proc.returncode, stdout, ran, answer.read_text() if answer.exists() else None

    def test_a_timed_out_call_leaves_no_shell_behind(self):
        # A hung registry subshell outlived both `bash -c`'s death and SIGTERM, so the
        # fixture ignores TERM: only a SIGKILL of the whole group stops it. It beats
        # 150 times, about 30 s, so a failing run leaves nothing for long.
        body = ("( trap '' TERM; i=0; while [ $i -lt 150 ]; do i=$((i+1)); "
                'echo $i > "$BEAT.t" && mv "$BEAT.t" "$BEAT"; sleep 0.2; done )')
        for shell in SHELLS:
            with self.subTest(shell=shell):
                beat = Path(tempfile.mkdtemp(dir=self.root)) / "beat"
                with self.assertRaises(subprocess.TimeoutExpired):
                    self.call(shell, body, timeout=3, BEAT=str(beat))
                time.sleep(0.2)  # call() waits for `bash -c` only; let a killed mv settle
                first = beat.read_text()
                # Below 150: the call did not just wait for the fixture to finish.
                self.assertIn(int(first), range(1, 150))
                time.sleep(1)
                self.assertEqual(beat.read_text(), first, "a shell of the call is still beating")

    def test_every_local_is_guarded(self):
        lines = local_lines()
        self.assertGreater(len(lines), 20)
        for number, rest in lines:
            with self.subTest(line=number):
                self.assertIn("||", rest, "a failed local must not go on with the caller's value")
                # bash 3.2 and 4.4 crash on `local x=()` when x is readonly, before `||`.
                self.assertNotRegex(rest, r"=\(")

    def test_a_readonly_name_starts_nothing_or_changes_nothing(self):
        names = sorted(declared_names() | set(ANSWER_NAMES))
        for mode, required in MUST_REFUSE.items():
            self.assertLessEqual(required, set(names), mode)
        for shell in SHELLS:
            for mode, body in CALLS.items():
                baseline = self.call(shell, body)
                stdout = "transcript\n" if mode == "native" else "answer\n"
                answer = "answer\n" if mode in ("answer", "native") else None
                self.assertEqual(baseline, (0, stdout, BASELINE_STARTED[mode], answer))

                def readonly(name, shell=shell, body=body):
                    try:
                        return self.call(shell, body, f"readonly {name}={CALLER_VALUE}")
                    except subprocess.TimeoutExpired:
                        return "timed out"

                with ThreadPoolExecutor(8) as pool:
                    results = dict(zip(names, pool.map(readonly, names)))
                for name, got in results.items():
                    with self.subTest(shell=shell, mode=mode, name=name):
                        if name in MUST_REFUSE[mode] or got != baseline:
                            self.assertEqual(got, (3, "", "", None))

    def test_a_readonly_ifs_keeps_every_element_as_written(self):
        want = "plain" + "".join(f"<{e}>" for e in ("\tl\n", "/cl", " w ", "/ws", *self.odd, "hello"))
        for shell in SHELLS:
            for ifs in ("readonly IFS", r"readonly IFS=$'\n\t'", "IFS=", "readonly IFS="):
                with self.subTest(shell=shell, ifs=ifs):
                    body = "REGISTRY_WORKSPACE=/ws REGISTRY_CLI_LOG=/cl registry_run odd hello"
                    self.assertEqual(self.call(shell, body, ifs), (0, "answer\n", want, None))
                    self.assertEqual(self.call(shell, CALLS["stdin"], ifs),
                                     (0, "answer\n", BASELINE_STARTED["stdin"], None))

    def test_an_empty_ifs_passes_every_argument_on_every_path(self):
        # bash 3.2 expands ${a[@]+"${a[@]}"} to one word under an empty IFS (#446).
        # set -u: an empty template must still not read as unbound.
        cases = (
            ("registry_run codex hello", "reader<exec><--skip-git-repo-check><->stdin=hello", None),
            (CALLS["native"], BASELINE_STARTED["native"], "answer\n"),
            (CALLS["answer"], BASELINE_STARTED["answer"], "answer\n"),
            (CALLS["stdin"], BASELINE_STARTED["stdin"], None),
            ("REGISTRY_WORKSPACE=/ws registry_run stdin-ws hello", "reader<--w></ws>stdin=hello", None),
            ("REGISTRY_CLI_LOG=/cl registry_run stdin-log hello", "reader<--l></cl>stdin=hello", None),
            ("REGISTRY_WORKSPACE=/ws REGISTRY_CLI_LOG=/cl registry_run stdin-both hello",
             "reader<--l></cl><--w></ws>stdin=hello", None),
        )
        for shell in SHELLS:
            for before in ("set -u; IFS=", "set -u; readonly IFS="):
                for body, started, answer in cases:
                    with self.subTest(shell=shell, before=before, body=body):
                        stdout = "transcript\n" if "native" in body else "answer\n"
                        got = self.call(shell, body, before, CODEX_CLI=str(self.root / "reader"))
                        self.assertEqual(got, (0, stdout, started, answer))

    def test_an_exported_reply_still_overrides_the_command(self):
        # REPLY is a local of the run too, declared after the command is resolved.
        for shell in SHELLS:
            for before in (":", "set -a"):
                with self.subTest(shell=shell, before=before):
                    got = self.call(shell, "registry_run reply hello", before, REPLY=str(self.root / "override"))
                    self.assertEqual(got, (0, "answer\n", "override<hello>", None))

    def test_the_answer_probe_reports_three_or_its_signal(self):
        # The trap acts only in the probe, the one command that assigns all four names.
        killed = ("set -T; trap 'case $BASH_COMMAND in (tmp=*answer_path=*inspect=*) "
                  "kill -TERM \"$(exec sh -c \"echo \\$PPID\")\";; esac' DEBUG")
        for shell in SHELLS:
            with self.subTest(shell=shell, case="signal"):
                self.assertEqual(self.call(shell, CALLS["answer"], killed), (143, "", "", None))
            with self.subTest(shell=shell, case="IFS"):
                self.assertEqual(self.call(shell, CALLS["answer"], "readonly statuses=x; IFS=3")[::2], (3, ""))

    def test_a_refusal_keeps_its_status_under_a_caller_ifs(self):
        # An unquoted `return $?` would split a 3 away.
        for shell in SHELLS:
            for name in ("def", "problem", "bytes"):
                with self.subTest(shell=shell, name=name):
                    got = self.call(shell, CALLS["run"], f"readonly {name}=x; IFS=3")
                    self.assertEqual(got[::2], (3, ""))
            for mode in ("stdin", "run"):
                with self.subTest(shell=shell, case="launch gate", mode=mode):
                    got = self.call(shell, CALLS[mode], "_REGISTRY_ABORT_RC[1]=143; IFS=4")
                    self.assertEqual(got[::2], (143, ""))

    def test_the_names_of_the_config_check_do_not_wait_for_a_config(self):
        # The template loops do not see a failed read, so a name that is first
        # declared there would start the CLI without its arguments. With no
        # config file yet, every name those reads declare must already refuse;
        # `docs` is the one name that was declared only for an existing config.
        loops = "_registry_model_array _registry_model_def _registry_models_merged _registry_config_json"
        body = LIB.read_text()
        names = {"docs"}
        for function in (*loops.split(), "_registry_config_problem"):
            text = re.search(rf"^{function}\(\) {{\n(.*?)^}}", body, re.M | re.S)[1]
            names.update(*(re.findall(r"\b([a-z]+)(?==|\s)", re.sub(r'"[^"]*"', "", m)) for m in
                           re.findall(r"^\s*local (.*?)\|\|", text, re.M)))
        self.assertLessEqual({"id", "field", "def", "merged", "cfg", "f", "problem"}, names)
        late = self.root / "late.json"
        # The config appears once the command is resolved and the model checked.
        appear = ("eval \"$(declare -f registry_check_model | sed '1s/.*/checked ()/')\"; "
                  "registry_check_model() { checked \"$@\" || return; cp \"$FULL\" \"$AGENT_TEAM_MODELS_CONFIG\"; }; ")
        env = {"AGENT_TEAM_MODELS_CONFIG": str(late), "FULL": str(self.config), "CODEX_CLI": str(self.root / "plain")}
        want = None
        for shell in SHELLS:
            for name in ("unused", *sorted(names)):
                late.unlink(missing_ok=True)
                with self.subTest(shell=shell, name=name):
                    got = self.call(shell, "registry_run codex hello", f"{appear}readonly {name}=x", **env)
                    if name == "unused":
                        want = got
                        self.assertEqual(got[0], 0)
                        self.assertIn("<exec>", got[2])
                        self.assertTrue(late.exists())
                    elif name == "docs":
                        self.assertEqual(got, want)
                    else:
                        self.assertEqual(got, (3, "", "", None))

    def test_functions_outside_the_run_path_fail_too(self):
        log = self.root / "run.log"
        log.write_text("=== RESPONSE ===\nanswer\n=== END (rc=0) ===\n")
        snapshot = "_REGISTRY_ENV_NAMES=(WANTED); _REGISTRY_ENV_VALUES=(value); "
        cases = (
            ("registry_resolve_role dev-trio reviewer",
             ("plugin", "role", "cli", "key", "envname", "val", "cfg", "def"), "", "codex\n"),
            ("registry_env_value WANTED", ("i",), snapshot, "value"),
            (f"registry_extract_response {shlex.quote(str(log))}", ("log",), "", "answer\n"),
            ("registry_model_is_builtin codex", ("builtin",), "", ""),
            ("registry_config_role dev-trio.reviewer", ("cfg",), "", "\n"),
        )
        for shell in SHELLS:
            for body, names, before, want in cases:
                self.assertEqual(self.call(shell, body, before or ":")[:2], (0, want), body)
                for name in names:
                    with self.subTest(shell=shell, body=body, name=name):
                        self.assertEqual(self.call(shell, body, f"{before}readonly {name}=x")[:2], (3, ""))


if __name__ == "__main__":
    unittest.main()
