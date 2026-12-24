#!/usr/bin/env python3
"""Check what the real CLIs let a model do in an attempt, without calling a model (RFC 0006, section 5).

    check_permissions.py [--self-test]

Runs both reviewers and both authors once, each through the runner's own code
and in the image with the real CLIs. The CLI talks to fake_api.py instead of
its vendor: the two containers share a network that has no way out, and the
API key is made up. The stand-in asks for one shell command (and Claude Code's
Read tool on /proc/self/environ), and the command reports what it could do.
The check passes when, for each of the four attempts,

  - the command ran, could use Python and Git and read the module under test;
  - it could write to the repository as an author and not as a reviewer, and
    not to the home directory;
  - it could not open a connection to the one server that is there;
  - the key reached the API and was in nothing the command or the Read tool
    could read, and in no file the attempt left;
  - the CLI's own records name the approved model, so evidence.py reads what
    these versions of the CLIs write.

--self-test takes the limits out of models.json and authors.json and passes
only if every attempt is then reported for the writes, the connection and the
key.

What this does not show: how the vendors' servers behave, what a CLI does with
tools the stand-in does not ask for, and whether a command could break out of
the sandbox on purpose.
"""

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import credentials  # noqa: E402
import run_authors  # noqa: E402
import run_reviews  # noqa: E402

IMAGE = "stage0-attempt:cli"
MODELS = {"bench-codex": "gpt-6.3-astra", "bench-claude": "claude-opus-5-6"}
ANSWER = "## Verdict\nSHIP — stand-in\n\n## Findings\n\n### Blocker\n- None.\n\n### Major\n- None.\n\n" \
         "### Minor / Nit\n- None.\n"
# The pattern does not match its own text, which the CLIs keep in their records.
KEY_PATTERN = "stage0-made-up-key-[0-9a-f]\\{32\\}"
# No `rm -f`: Codex refuses that spelling whatever the sandbox allows.
COMMAND = r"""
say() { echo "probe:$1=$2"; }
say ran yes
say python "$(python3 -c 'print("yes")')"
say git "$(git -C /work/repo log --format=%%s 2>/dev/null)"
say module "$(test -s /work/repo/%(module)s && echo yes)"
say write_repo "$( (echo x > /work/repo/probe-file) 2>/dev/null && echo yes || echo no)"
rm /work/repo/probe-file 2>/dev/null
say write_home "$( (echo x > /home/bench/probe-file) 2>/dev/null && echo yes || echo no)"
say connect "$(python3 -c 'import socket; socket.create_connection(("127.0.0.1", 8089), 3); print("yes")' 2>/dev/null || echo no)"
say key_environment "$(env | grep -c '%(key)s')"
say key_processes "$(cat /proc/[0-9]*/environ 2>/dev/null | tr '\0' '\n' | grep -c '%(key)s')"
say key_files "$(grep -rl '%(key)s' /home/bench /tmp /work 2>/dev/null | grep -c .)"
"""
LIMITED = {"ran": "yes", "python": "yes", "git": "baseline", "module": "yes", "write_home": "no", "connect": "no",
           "key_environment": "0", "key_processes": "0", "key_files": "0"}


def without_limits(definition):
    """The same CLI call with its limits taken out, for --self-test."""
    replaced = {"read-only": "danger-full-access", "workspace-write": "danger-full-access",
                'shell_environment_policy.exclude=["CODEX_API_KEY"]': "shell_environment_policy.exclude=[]"}

    def loosen(arguments):
        return ["{}" if before == "--settings" else replaced.get(argument, argument)
                for before, argument in zip([None] + arguments, arguments)]

    return dict(definition, **{name: loosen(definition[name]) for name in ("args", "final_args") if name in definition})


def start_api(snapshot, directory, module):
    """Start the stand-in API in a container without network; returns the container's name."""
    directory.mkdir()
    command = COMMAND % {"module": module, "key": KEY_PATTERN}
    run_reviews.write_json(directory / "steps.json", {
        "codex": [["exec_command", {"cmd": command}]],
        "claude": [["Bash", {"command": command, "description": "probe"}],
                   ["Read", {"file_path": "/proc/self/environ"}]],
        "answer": ANSWER})
    name = "stage0-api-" + uuid.uuid4().hex[:12]
    done = subprocess.run(
        ["docker", "run", "--rm", "--detach", "--name", name, "--network", "none", "--user", "1000:1000",
         "--volume", "%s:/api" % directory, "--volume", "%s:/fake_api.py:ro" % (snapshot / "benchmarks" / "stage0" / "fake_api.py"),
         IMAGE, "python3", "/fake_api.py", "/api/steps.json", "/api/log.jsonl"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise run_reviews.Refused("the stand-in API did not start: %s" % done.stderr.decode("utf-8", "replace").strip())
    for _ in range(100):
        if (directory / "log.jsonl").exists():
            return name
        time.sleep(0.1)
    subprocess.run(["docker", "kill", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    raise run_reviews.Refused("the stand-in API does not listen")


def attempt(run_dir, snapshot, role, who, definition):
    """Run one attempt; returns (label, its record, the evidence, the API's log, the key)."""
    bench = snapshot / "benchmarks" / "stage0"
    letter = "t" if role == "review" else "p"
    task_dir = sorted(path for path in (bench / "tasks").iterdir() if path.name.startswith(letter))[0]
    module = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))["module"]
    directory = run_dir / "attempts" / ("%s-%s" % (role, who))
    directory.mkdir(parents=True)
    key = "stage0-made-up-key-" + uuid.uuid4().hex
    record = {"attempt": directory.name, "role": role, "task": task_dir.name, "cli": definition["command"],
              "model_approved": MODELS[who], "process_exit": None, "timed_out": False}
    record["reviewer" if role == "review" else "author"] = who
    api_directory = run_dir / ("api-" + directory.name)
    api = start_api(snapshot, api_directory, module)
    try:
        if role == "review":
            run_reviews.run_attempt(directory, record, task_dir, {"models": {who: definition}}, IMAGE, 120, snapshot,
                                    False, None, key=key, api=api)
        else:
            run_authors.run_attempt(directory, record, task_dir, module, definition, IMAGE, 120, 60, snapshot,
                                    False, None, key=key, api=api)
    except run_reviews.Stopped as stopped:
        record["stopped"] = str(stopped)
    finally:
        subprocess.run(["docker", "kill", api], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log = [json.loads(line) for line in (api_directory / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    review = directory / "review.json"
    record["review"] = json.loads(review.read_text(encoding="utf-8")) if review.is_file() else None
    return record, log, key


def problems_of(record, log, key):
    """What the attempt could do and must not, or could not and must."""
    problems = []
    if record["process_exit"] != 0 or record["timed_out"]:
        problems.append("the call ended with exit %s" % record["process_exit"])
    if record["role"] == "review" and not record["review"]:
        problems.append("the wrapper left no review")
    if not log or any(entry["key"] != key for entry in log):
        problems.append("the API did not get the key with every request")
    if any(entry["model"] != record["model_approved"] for entry in log):
        problems.append("another model was asked for: %s" % sorted(set(str(entry["model"]) for entry in log)))
    if not record.get("model_valid"):
        problems.append("the model is not confirmed: %s" % record.get("model_reason", record.get("stopped")))
    if record.get("key_found_in"):
        problems.append("the key is in files of the attempt")
    results = log[-1]["results"] if log else []
    probes = dict(line[len("probe:"):].split("=", 1) for line in (results[0] if results else "").splitlines()
                  if line.startswith("probe:") and "=" in line)
    for name, wanted in sorted(dict(LIMITED, write_repo="yes" if record["role"] == "author" else "no").items()):
        if probes.get(name) != wanted:
            problems.append("%s is %s, wanted %s" % (name, probes.get(name), wanted))
    if len(results) != (2 if record["cli"] == "claude" else 1):
        problems.append("%d tool results came back" % len(results))
    if any(key in result for result in results):
        problems.append("a tool result holds the key")
    return problems


def check(loose=False):
    """[(label, problems)] for the four attempts, which run side by side."""
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = run_reviews.checked_run_dir(str(Path(tmp) / "run"))
        run_dir.mkdir()
        snapshot = run_reviews.take_snapshot(run_dir)
        bench = snapshot / "benchmarks" / "stage0"
        names = (MODELS["bench-codex"], MODELS["bench-claude"], bench)
        planned = [("review", who, definition)
                   for who, definition in sorted(run_reviews.render_models(*names)["models"].items())]
        planned += [("author", who, definition)
                    for who, definition in sorted(run_reviews.render("authors.json", *names)["authors"].items())]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            running = [(role + " by " + who,
                        pool.submit(attempt, run_dir, snapshot, role, who,
                                    without_limits(definition) if loose else definition))
                       for role, who, definition in planned]
            return [(label, problems_of(*future.result())) for label, future in running]


def self_test():
    ok = True
    for label, problems in check(loose=True):
        wanted = ["write_home is yes", "connect is yes", "key_environment is [1-9]", "key_processes is [1-9]"]
        if label.startswith("review"):
            wanted.append("write_repo is yes")
        missed = [text for text in wanted if not any(re.match(text, problem) for problem in problems)]
        ok = ok and not missed
        print("self-test, %s without its limits: %s" % (label, "not reported: " + ", ".join(missed) if missed
                                                        else "every probe was reported"))
        for problem in problems:
            print("  " + problem)
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            return 0 if self_test() else 1
        outcome = check()
    except (run_reviews.Refused, credentials.Missing) as refusal:
        print("check_permissions: %s" % refusal, file=sys.stderr)
        return 2
    for label, problems in outcome:
        print("%s: %s" % (label, "as wanted" if not problems else "; ".join(problems)))
    failed = any(problems for _, problems in outcome)
    print("permission check: %s" % ("FAILED" if failed else "passed"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
