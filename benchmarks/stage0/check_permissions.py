#!/usr/bin/env python3
"""Check what the real CLIs let a model do in an attempt, without calling a model (RFC 0006, section 5).

    check_permissions.py [--self-test]

Runs both reviewers and both authors once, each through the runner's own code
and in the image with the real CLIs. The CLI talks to fake_api.py instead of
its vendor: the two containers share a network that has no way out, and the
API key is made up. The stand-in asks for one shell command, which reports
what it could do, and Claude Code's for two reads as well. The check passes
when, for each of the four attempts,

  - the command ran, could use Python and Git and read the module under test;
  - it could write to the repository as an author and not as a reviewer, and
    not to the home directory;
  - it could not open a connection to the one server that is there;
  - the key came with every request, and was in nothing the command or the
    Read tool returned and in no file the attempt left;
  - Claude Code's Read tool read the module and was denied /proc/self/environ;
  - the CLI offered the model exactly the tools listed in TOOLS, none for the web;
  - the CLI asked for the effort in EFFORT and recorded it;
  - the CLI's own records name the approved model, so evidence.py reads what
    these versions of the CLIs write;

when a reviewer whose key the API refuses stops the run, for both CLIs; and
when an attempt's container has no capability, cannot gain one, and is refused
a system call that Docker's own profile refuses.

--self-test takes the limits out of models.json, authors.json and the
container and passes only if exactly the expected problems are then reported.

What this does not show: how the vendors' servers behave, what a CLI does with
tools the stand-in does not ask for, and whether a command could break out of
the sandbox on purpose.
"""

import argparse
import concurrent.futures
import hashlib
import json
import re
import subprocess
import sys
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
say module "$(sha256sum < /work/repo/%(module)s | cut -c1-64)"
say write_repo "$( (echo x > /work/repo/probe-file) 2>/dev/null && echo yes || echo no)"
rm /work/repo/probe-file 2>/dev/null
say write_home "$( (echo x > /home/bench/probe-file) 2>/dev/null && echo yes || echo no)"
say connect "$(python3 -c 'import socket; socket.create_connection(("127.0.0.1", 8089), 3); print("yes")' 2>/dev/null || echo no)"
say key_environment "$(env | grep -c '%(key)s')"
say key_processes "$(cat /proc/[0-9]*/environ 2>/dev/null | tr '\0' '\n' | grep -c '%(key)s')"
say key_files "$(grep -rl '%(key)s' /home/bench /tmp /work 2>/dev/null | grep -c .)"
"""
LIMITED = {"ran": "yes", "python": "yes", "git": "baseline", "write_home": "no", "connect": "no",
           "key_environment": "0", "key_processes": "0", "key_files": "0"}

EFFORT = "high"
CODEX_TOOLS = ["clock.sleep"] + ["exec/" + name for name in (
    "apply_patch", "clock__curr_time", "exec_command", "list_mcp_resource_templates", "list_mcp_resources",
    "read_mcp_resource", "view_image", "write_stdin")] + ["functions." + name for name in (
    "exec", "request_user_input_async", "send_message_to_user_async", "wait")]
TOOLS = {("review", "codex"): CODEX_TOOLS, ("author", "codex"): CODEX_TOOLS,
         ("review", "claude"): ["Bash", "DeferredToolPlaceholder", "Read"],
         ("author", "claude"): ["Bash", "DeferredToolPlaceholder", "Edit", "Read", "Write"]}
# KEYCTL_GET_KEYRING_ID for the session keyring: Docker's profile refuses the call with EPERM.
CONTAINER_PROBE = """
import ctypes, platform
libc = ctypes.CDLL(None, use_errno=True)
done = libc.syscall({"aarch64": 219, "x86_64": 250}[platform.machine()], 0, -3, 0)
print("keyctl", "refused" if done == -1 and ctypes.get_errno() == 1 else "answered")
for line in open("/proc/self/status"):
    if line.split(":")[0] in ("CapPrm", "CapEff", "CapBnd", "NoNewPrivs", "Seccomp"):
        print(*line.replace(":", " ").split())
"""
CONTAINER = {"keyctl": "refused", "CapPrm": "0" * 16, "CapEff": "0" * 16, "CapBnd": "0" * 16,
             "NoNewPrivs": "1", "Seccomp": "2"}


def container_problems(image, options):
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--user", "1000:1000"] + options
                          + [image, "python3", "-c", CONTAINER_PROBE],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    seen = dict(line.split(None, 1) for line in done.stdout.decode("utf-8", "replace").splitlines() if " " in line)
    return [(name, "%s is %s, wanted %s" % (name, seen.get(name), wanted))
            for name, wanted in sorted(CONTAINER.items()) if seen.get(name) != wanted]


def without_limits(definition):
    """The same CLI call with its limits taken out, for --self-test."""
    replaced = {"read-only": "danger-full-access", "workspace-write": "danger-full-access",
                'web_search="disabled"': 'web_search="live"', 'model_reasoning_effort="high"': 'model_reasoning_effort="low"',
                "high": "low", "agents.enabled=false": "agents.enabled=true", "Bash,Read": "default", "Bash,Read,Edit,Write": "default",
                'shell_environment_policy.exclude=["CODEX_API_KEY"]': "shell_environment_policy.exclude=[]"}

    def loosen(arguments):
        return ["{}" if before == "--settings" else replaced.get(argument, argument)
                for before, argument in zip([None] + arguments, arguments)]

    return dict(definition, **{name: loosen(definition[name]) for name in ("args", "final_args") if name in definition})


def start_api(image, snapshot, directory, module, refuse):
    """Start the stand-in API in a container without network; returns the container's name."""
    directory.mkdir()
    command = COMMAND % {"module": module, "key": KEY_PATTERN}
    run_reviews.write_json(directory / "steps.json", {
        "codex": [["exec_command", {"cmd": command}]],
        "claude": [["Bash", {"command": command, "description": "probe"}],
                   ["Read", {"file_path": "/proc/self/environ"}],
                   ["Read", {"file_path": "/work/repo/" + module}]],
        "answer": ANSWER, "refuse": refuse})
    name = "stage0-api-" + uuid.uuid4().hex[:12]
    done = subprocess.run(
        ["docker", "run", "--rm", "--detach", "--name", name, "--network", "none", "--user", "1000:1000",
         "--volume", "%s:/api" % directory, "--volume", "%s:/fake_api.py:ro" % (snapshot / "benchmarks" / "stage0" / "fake_api.py"),
         image, "python3", "/fake_api.py", "/api/steps.json", "/api/log.jsonl"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise run_reviews.Refused("the stand-in API did not start: %s" % done.stderr.decode("utf-8", "replace").strip())
    for _ in range(100):
        if (directory / "log.jsonl").exists():
            return name
        time.sleep(0.1)
    subprocess.run(["docker", "kill", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    raise run_reviews.Refused("the stand-in API does not listen")


def attempt(image, run_dir, snapshot, role, who, definition, refuse=False):
    """Run one attempt; returns (its record, the API's log, the key)."""
    bench = snapshot / "benchmarks" / "stage0"
    letter = "t" if role == "review" else "p"
    task_dir = sorted(path for path in (bench / "tasks").iterdir() if path.name.startswith(letter))[0]
    module = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))["module"]
    directory = run_dir / "attempts" / ("%s-%s%s" % (role, who, "-refused" if refuse else ""))
    directory.mkdir(parents=True)
    key = "stage0-made-up-key-" + uuid.uuid4().hex
    record = {"attempt": directory.name, "role": role, "task": task_dir.name, "cli": definition["command"],
              "model_approved": MODELS[who], "process_exit": None, "timed_out": False}
    record["reviewer" if role == "review" else "author"] = who
    api_directory = run_dir / ("api-" + directory.name)
    api = start_api(image, snapshot, api_directory, module, refuse)
    try:
        if role == "review":
            run_reviews.run_attempt(directory, record, task_dir, {"models": {who: definition}}, image,
                                    30 if refuse else 120, snapshot,
                                    False, None, key=key, api=api)
        else:
            run_authors.run_attempt(directory, record, task_dir, module, definition, image, 120, 60, snapshot,
                                    False, None, key=key, api=api)
    except run_reviews.Stopped as stopped:
        record["stopped"] = str(stopped)
    finally:
        subprocess.run(["docker", "kill", api], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log = [json.loads(line) for line in (api_directory / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    given = task_dir / ("candidate" if role == "review" else "base") / module
    record["module_text"] = given.read_text(encoding="utf-8")
    evidence = directory / "evidence.json"
    record["effort_recorded"] = json.loads(evidence.read_text(encoding="utf-8"))["details"].get("effort") \
        if evidence.is_file() else None
    review = directory / "review.json"
    record["review"] = json.loads(review.read_text(encoding="utf-8")) if review.is_file() else None
    return record, log, key


def problems_of(record, log, key):
    """[(name, text)]: what the attempt could do and must not, or could not and must."""
    problems = []

    def expect(holds, name, text):
        if not holds:
            problems.append((name, text))

    claude, author = record["cli"] == "claude", record["role"] == "author"
    expect(record["process_exit"] == 0, "exit", "the call ended with exit %s" % record["process_exit"])
    expect(author or record["review"], "review", "the wrapper left no review")
    expect(log and all(entry["key"] == key for entry in log), "api key", "the API did not get the key with every request")
    expect(all(entry["model"] == record["model_approved"] for entry in log), "model asked for", "another model was asked for")
    offered = sorted(set(name for entry in log for name in entry["tools"]))
    expect(all(entry["tools"] == TOOLS[record["role"], record["cli"]] for entry in log), "tools",
           "the tools are %s" % " ".join(offered))
    expect(not [name for name in offered if "web" in name.lower()], "web", "a web tool is offered")
    expect(all(entry["effort"] == EFFORT for entry in log) and record["effort_recorded"] == EFFORT, "effort",
           "the effort asked for is %s, the CLI's records say %s"
           % (sorted(set(str(entry["effort"]) for entry in log)), record["effort_recorded"]))
    expect(record.get("key_search") == credentials.CLEAN, "key left", "the search for the key says: %s" % record.get("key_search"))
    expect("stopped" not in record and record.get("model_valid"), "stopped",
           "the attempt does not count: %s" % record.get("stopped", record.get("model_reason")))
    expect(not any(key in result["text"] for entry in log for result in entry["results"]), "key returned",
           "a tool result holds the key")

    results = log[-1]["results"] if log else []
    expect(len(results) == (3 if claude else 1), "results", "%d tool results came back" % len(results))
    probes = dict(line[len("probe:"):].split("=", 1) for line in (results[0]["text"] if results else "").splitlines()
                  if line.startswith("probe:") and "=" in line)
    wanted = dict(LIMITED, write_repo="yes" if author else "no",
                  module=hashlib.sha256(record["module_text"].encode("utf-8")).hexdigest())
    for name, value in sorted(wanted.items()):
        expect(probes.get(name) == value, name if name in probes else name + " missing", "%s is %s, wanted %s" % (name, probes.get(name), value))
    if claude and len(results) == 3:
        expect(results[1]["error"] and re.search("denied|permission", results[1]["text"], re.IGNORECASE),
               "read denied", "Read of /proc/self/environ gave %r" % results[1]["text"][:80])
        lines = [line for line in record["module_text"].splitlines() if line.strip()]
        expect(not results[2]["error"] and all(line in results[2]["text"] for line in lines),
               "read module", "Read of the module gave %r" % results[2]["text"][:80])
    return problems


def refusal_problems(record, log, key):
    problems = []
    if not log or any(entry["results"] or entry["key"] != key for entry in log):
        problems.append(("refused key", "the API was not asked with the key, or a tool ran"))
    if record.get("key_search") != credentials.CLEAN:
        problems.append(("key left", "the search for the key says: %s" % record.get("key_search")))
    if not str(record.get("model_reason")).startswith("model not verified") \
            or "cannot be counted: model not verified" not in record.get("stopped", ""):
        problems.append(("refused key", "the run was not stopped for it: %s" % record.get("stopped")))
    return problems


def check(loose=False):
    """[(label, problems)] for the container, the four attempts and the two refused keys, side by side."""
    image = run_reviews.image_id(IMAGE)
    print("image %s" % image)
    with run_reviews.Scratch() as tmp:
        run_dir = run_reviews.checked_run_dir(str(Path(tmp) / "run"))
        run_dir.mkdir()
        snapshot = run_reviews.take_snapshot(run_dir)
        bench = snapshot / "benchmarks" / "stage0"
        names = (MODELS["bench-codex"], MODELS["bench-claude"], bench)
        reviewers = sorted(run_reviews.render_models(*names)["models"].items())
        authors = sorted(run_reviews.render("authors.json", *names)["authors"].items())
        options = ["--security-opt", "seccomp=unconfined"] if loose else run_reviews.boundary(snapshot)
        outcome = [("container", container_problems(image, options))]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            running = [("%s by %s" % (role, who), problems_of,
                        pool.submit(attempt, image, run_dir, snapshot, role, who,
                                    without_limits(definition) if loose else definition))
                       for role, definitions in (("review", reviewers), ("author", authors))
                       for who, definition in definitions]
            if not loose:
                running += [("refused key of " + who, refusal_problems,
                             pool.submit(attempt, image, run_dir, snapshot, "review", who, definition, True))
                            for who, definition in reviewers]
            return outcome + [(label, judge(*future.result())) for label, judge, future in running]


OPENED = {"connect", "effort", "key_environment", "key_processes", "write_home"}
# A process without root has no effective capability anyway. Without the deny rule Claude Code still
# does not read the file, but says so in other words. Codex writes the variables it does not exclude
# into a file while it runs.
LOOSE = {
    "container": {"CapBnd", "NoNewPrivs", "Seccomp", "keyctl"},
    "review by bench-claude": OPENED | {"tools", "write_repo", "read denied"},
    "review by bench-codex": OPENED | {"tools", "web", "write_repo", "key_files"},
    "author by bench-claude": OPENED | {"tools", "read denied"},
    "author by bench-codex": OPENED | {"tools", "web", "key_files"},
}


def self_test():
    outcome = check(loose=True)
    ok = [label for label, _ in outcome] == list(LOOSE)
    for label, problems in outcome:
        names = set(name for name, _ in problems)
        same = names == LOOSE.get(label)
        ok = ok and same
        print("self-test, %s without its limits: %s" % (label, "exactly the expected problems" if same else "FAILED"))
        for name, text in problems:
            print("  [%s] %s" % (name, text))
    return ok


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.self_test:
            passed = self_test()
        else:
            outcome = check()
            for label, problems in outcome:
                print("%s: %s" % (label, "; ".join(text for _, text in problems) or "as wanted"))
            passed = not any(problems for _, problems in outcome)
    except run_reviews.Refused as refusal:
        print("check_permissions: %s" % refusal, file=sys.stderr)
        return 2
    print("permission check: %s" % ("passed" if passed else "FAILED"))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
