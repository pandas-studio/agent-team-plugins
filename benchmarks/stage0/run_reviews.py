#!/usr/bin/env python3
"""Run the review attempts of stage 0 (RFC 0006, sections 5 and 6).

    run_reviews.py RUN_DIR --seed N --codex-model ID --claude-model ID --max-calls N
    run_reviews.py RUN_DIR --seed N --codex-model ID --claude-model ID --stub BEHAVIOURS.json

Every task that has a candidate is reviewed once by each reviewer, in an order
shuffled by --seed. One attempt is one fresh container that holds a copy of
the task (a repository with one baseline commit and the candidate as an
uncommitted change), the task description, the dev-trio wrapper and the
benchmark's model definitions. It holds nothing else of the benchmark and an
empty home directory.

The first invocation copies what a run reads (dev-trio and this directory,
without ignored files) into RUN_DIR/snapshot, adds the withheld parts of the
tasks (see withheld.py) after checking them against withheld.sha256, and
builds every attempt from that copy, so a file that changes in the checkout
during a run changes nothing. A run that calls models needs a checkout without uncommitted
changes, so its snapshot is the commit it records.

Each attempt gets a directory under RUN_DIR/attempts. attempt.json is written
before the container starts, again as soon as it ends, and once more after
the results are collected; the exit status and a timeout are the runner's own
observations, not the wrapper's. An attempt that has a directory is never run
again, whatever became of it. The file `done` is put into the directory when
everything about the attempt is on disk. A directory without it belongs to an
attempt the runner did not finish, whatever the cause (an error, a signal, a
power cut), and RUN_DIR starts nothing until a person has looked into it and
put the file there. attempt.json names the attempt's container, so that the
person can see whether it is still running.

RUN_DIR keeps the run's settings and its schedule from the first invocation.
A later invocation with another seed, model, checkout, time limit or stub
file is refused, and so is one that finds the snapshot changed, and a second
runner while one is working in RUN_DIR.

The run stops, and RUN_DIR/stopped says why, when Docker could not start an
attempt's container, when Docker does not confirm after a call that the
container is gone, and, in a run that calls models, as soon as an attempt's model is
not confirmed to be the approved one. A stopped RUN_DIR starts nothing until
that file is removed.

RUN_DIR must be outside this checkout, and its path must not hold the user's
name, the home directory or the machine's name: a container can read the host
path of what is mounted into it.

With --stub no model is called: the reviewer is stub_cli.py, the container
has no network, and the file given lists the behaviours the stub cycles
through. Without it both API keys must be in the keychain (see
credentials.py), and the run also stops when a key is found in what an attempt
left behind, when an attempt used no tokens and when a call failed.
"""

import argparse
import datetime
import fcntl
import getpass
import hashlib
import json
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import classify  # noqa: E402
import credentials  # noqa: E402
import evidence  # noqa: E402
import withheld  # noqa: E402

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parent.parent
REVIEWERS = {"bench-codex": "codex", "bench-claude": "claude"}
# What a container sees of these names says nothing about a benchmark.
TEAM = "review"
MODEL_ID = "reviewer-cli"
PM_HOST = "claude"
# Git reads nothing of the person who runs the benchmark: the baseline commit
# must not carry their name, hooks or signing setup into the reviewed copy.
GIT_ENV = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "HOME": "/nonexistent",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "baseline", "GIT_AUTHOR_EMAIL": "baseline@example.invalid",
    "GIT_COMMITTER_NAME": "baseline", "GIT_COMMITTER_EMAIL": "baseline@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


class Refused(Exception):
    """The run cannot start or go on; the message says why."""


class Stopped(Refused):
    """Something about an attempt needs a person. RUN_DIR/stopped keeps the reason until it is removed.

    finished: the directory of the attempt when everything about it is on disk. It gets its
    `done` only after the reason is written, so no interruption can leave a finished-looking
    attempt without the stop it caused.
    """

    def __init__(self, reason, finished=None):
        super().__init__(reason)
        self.finished = finished


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path, value):
    temporary = Path(str(path) + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def git(cwd, *args):
    """Git on a directory this program made. Never on one a container wrote to."""
    done = subprocess.run(["git", *args], cwd=str(cwd), env=GIT_ENV, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), done.stderr.decode("utf-8", "replace").strip()))
    return done.stdout.decode("utf-8")


def build_baseline(task_dir, destination):
    """A repository whose one commit holds the task's skeleton."""
    destination.mkdir()
    for path in sorted((task_dir / "base").iterdir()):
        shutil.copy(path, destination / path.name)
    git(destination, "init", "--quiet", "--initial-branch", "main")
    git(destination, "add", "--all")
    git(destination, "commit", "--quiet", "--message", "baseline")
    if git(destination, "status", "--porcelain") != "":
        raise RuntimeError("the baseline of %s is not clean" % task_dir.name)


def build_copy(task_dir, destination):
    """A repository with one baseline commit and the candidate on top, uncommitted."""
    build_baseline(task_dir, destination)
    expected = []
    for path in sorted((task_dir / "candidate").iterdir()):
        target = destination / path.name
        known = target.exists()
        if known and target.read_bytes() == path.read_bytes():
            continue
        shutil.copy(path, target)
        expected.append((" M " if known else "?? ") + path.name)
    actual = git(destination, "status", "--porcelain").splitlines()
    if not expected or sorted(actual) != sorted(expected):
        raise RuntimeError("the copy of %s is not the expected change: %r, wanted %r"
                           % (task_dir.name, actual, expected))


def render(name, codex_model, claude_model, directory=HERE):
    """A JSON file of the benchmark's directory with the two model names filled in."""
    text = (Path(directory) / name).read_text(encoding="utf-8")
    for placeholder, model in (("@CODEX_MODEL@", codex_model), ("@CLAUDE_MODEL@", claude_model)):
        if placeholder not in text:
            raise RuntimeError("%s has no %s" % (name, placeholder))
        text = text.replace(placeholder, json.dumps(model)[1:-1])
    return json.loads(text)


def render_models(codex_model, claude_model, directory=HERE):
    return render("models.json", codex_model, claude_model, directory)


def schedule(tasks_dir, seed):
    """(task directory, class, reviewer) for every review, in the order of the run."""
    pairs = []
    for task_dir in sorted(path for path in Path(tasks_dir).iterdir() if (path / "meta.json").is_file()):
        meta = json.loads((task_dir / "meta.json").read_text(encoding="utf-8"))
        if meta["class"] == "practice":
            continue
        for reviewer in sorted(REVIEWERS):
            pairs.append((task_dir, meta["class"], reviewer))
    random.Random(seed).shuffle(pairs)
    return pairs


def tree_digest(root):
    """One hash over the names, kinds and contents of every file under root."""
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob("*")):
        if path.is_symlink():
            kind, data = b"link", os.readlink(str(path)).encode("utf-8")
        elif path.is_file():
            kind, data = (b"exec" if os.access(str(path), os.X_OK) else b"file"), path.read_bytes()
        else:
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0" + kind + b"\0")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def host_identifiers():
    """Text that names the person or the machine running the benchmark, in lower case."""
    names = [getpass.getuser(), str(Path.home()), socket.gethostname()]
    return sorted(set(name.lower() for name in names if len(name) >= 3))


def names_host(text):
    return any(name in text.lower() for name in host_identifiers())


def checkout_state():
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(CHECKOUT), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "dev-trio", "benchmarks"], cwd=str(CHECKOUT),
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    if head.returncode != 0 or dirty.returncode != 0:
        raise Refused("cannot read the state of the checkout")
    return head.stdout.decode().strip(), bool(dirty.stdout.strip())


def checked_run_dir(text):
    """RUN_DIR resolved, or Refused when a container could learn too much from its path."""
    run_dir = Path(text).resolve()
    if run_dir == CHECKOUT or CHECKOUT in run_dir.parents:
        raise Refused("RUN_DIR must be outside the checkout")
    label = socket.gethostname().split(".")[0].lower()
    if names_host(str(run_dir)) or (len(label) >= 4 and label in str(run_dir).lower()):
        raise Refused("the path of RUN_DIR must not hold the user's name, the home directory or the "
                      "machine's name: a container can read the host path of what is mounted into it")
    return run_dir


def lock_run(run_dir):
    """Hold RUN_DIR for this process, so the count of attempts and a new attempt cannot race.

    Only the user may enter it: it gets the withheld parts of the tasks.
    """
    try:
        run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        run_dir.chmod(0o700)
    except OSError as error:
        raise Refused("RUN_DIR cannot be made the user's own: %s" % type(error).__name__)
    handle = open(run_dir / "lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise Refused("another runner is working in %s" % run_dir)
    return handle


def keep_or_compare(path, value, what):
    """Write value at the first invocation; afterwards it must be what was written then."""
    if path.exists():
        kept = json.loads(path.read_text(encoding="utf-8"))
        if kept != value:
            differing = sorted(key for key in set(kept) | set(value) if kept.get(key) != value.get(key))
            raise Refused("%s of this invocation differ from the ones RUN_DIR was started with: %s"
                          % (what, ", ".join(differing)))
    else:
        write_json(path, value)


def stub_behaviours(path):
    try:
        behaviours = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise Refused("cannot read the stub behaviours: %s" % error)
    if not isinstance(behaviours, list) or not behaviours or not all(isinstance(b, dict) for b in behaviours):
        raise Refused("the stub behaviours must be a list of at least one JSON object")
    return behaviours


def take_snapshot(run_dir, withheld_dir=withheld.DEFAULT):
    """RUN_DIR/snapshot: dev-trio and this directory as the checkout has them, without ignored files,
    and the withheld parts of the tasks."""
    target = run_dir / "snapshot"
    if target.exists():
        return target
    problems = withheld.verify(withheld_dir)
    if problems:
        raise Refused("the withheld task files do not check: %s" % "; ".join(problems[:5]))
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                             "dev-trio", "benchmarks/stage0"], cwd=str(CHECKOUT), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if listed.returncode != 0:
        raise Refused("cannot list the files of the checkout")
    temporary = Path(tempfile.mkdtemp(prefix="snapshot-", dir=str(run_dir)))
    for name in sorted(set(listed.stdout.decode("utf-8").split("\0")) - {""}):
        source, destination = CHECKOUT / name, temporary / name
        if source.is_symlink():
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(str(source)), str(destination))
        elif source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(str(source), str(destination))
    withheld.overlay(withheld_dir, temporary / "benchmarks" / "stage0" / "tasks")
    temporary.chmod(0o755)
    os.replace(temporary, target)
    return target


def cli_version(image, program):
    done = subprocess.run(["docker", "run", "--rm", "--network", "none", image, program, "--version"],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None


def read_keys(clis):
    """{cli: API key}, or Refused before anything was started."""
    try:
        return {cli: credentials.read(cli) for cli in sorted(set(clis))}
    except credentials.Missing as missing:
        raise Refused("%s. No attempt was started." % missing)


def boundary(snapshot):
    """Docker options every attempt's container gets.

    Both CLIs put the commands they run into a bubblewrap sandbox. Docker's default system
    call profile refuses the user namespace that needs, and its masked /proc refuses Claude
    Code's. seccomp.json is Docker's profile (moby/profiles at 9ee3204f0d0c) without the rules
    for capabilities and with the calls bubblewrap needs, whose names are in its last rule.
    In exchange the container has no capability and cannot gain one. Memory and processes are
    bounded so that code under review cannot take Docker down with it.
    """
    return ["--memory", "3g", "--memory-swap", "3g", "--pids-limit", "1024",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--security-opt", "seccomp=%s" % (snapshot / "benchmarks" / "stage0" / "seccomp.json"),
            "--security-opt", "systempaths=unconfined"]


# Where check_permissions.py's stand-in for both vendors' APIs listens.
FAKE_API = "http://127.0.0.1:8089"


def network_and_key(cli, stub, api):
    """(docker options, environment) by which a CLI reaches its model.

    api: the name of the container with the stand-in API, whose network the attempt then
    shares; that one has no way out.
    """
    if stub:
        return ["--network", "none"], {}
    options = ["--env", credentials.VARIABLES[cli]]  # the name only; see credentials.py
    if api is None:
        return options, {}
    return options + ["--network", "container:" + api], ({"ANTHROPIC_BASE_URL": FAKE_API} if cli == "claude" else {})


def prepare_home(home, cli, api):
    home.mkdir()
    if api is not None and cli == "codex":
        (home / ".codex").mkdir()
        (home / ".codex" / "config.toml").write_text('openai_base_url = "%s/v1"\n' % FAKE_API, encoding="utf-8")


def client_environment(cli, key):
    """The environment of the docker client: this process's own, and the key when there is one."""
    return None if key is None else dict(os.environ, **{credentials.VARIABLES[cli]: key})


def stop_when_key_left(directory, record, key):
    """Stop the run when the attempt's files hold its API key or could not be searched for it.

    Called as soon as the container is gone and before anything reads, copies or grades what
    it wrote. An attempt stopped here has no evidence.json, so it is never counted or put on
    the sheet.
    """
    if key is None:
        return
    record["key_search"] = credentials.search(directory, key)
    write_json(directory / "attempt.json", record)
    if record["key_search"] != credentials.CLEAN:
        raise Stopped("%s: the search of what the attempt left for the API key of %s says: %s. Take the key as "
                      "leaked: revoke it and publish nothing of this attempt."
                      % (record["attempt"], record["cli"], record["key_search"]), finished=directory)


class Scratch:
    """A temporary directory that containers may use.

    Docker Desktop holds on to a mounted directory for a moment after its container is gone,
    and removing it then fails. tempfile.TemporaryDirectory of Python 3.9 answers that with
    an endless recursion.
    """

    def __init__(self):
        self.name = tempfile.mkdtemp()

    def cleanup(self):
        for _ in range(50):
            try:
                return shutil.rmtree(self.name)
            except OSError:
                time.sleep(0.2)
        shutil.rmtree(self.name)

    def __enter__(self):
        return self.name

    def __exit__(self, *error):
        self.cleanup()


def budget_left(attempts_dir, max_calls):
    if max_calls is None:
        return True
    return sum(1 for path in attempts_dir.iterdir() if path.is_dir()) < max_calls


STUB_MOUNTS = (("stub", "/work/stub", ":ro"), ("stub-record", "/work/stub-record", ""))


def review_mounts(directory, snapshot, stub):
    """(host directory, path in the container, mode) of everything a review's container is given."""
    mounts = [(directory / "repo", "/work/repo", ""), (directory / "cfg", "/work/cfg", ":ro"),
              (snapshot / "dev-trio", "/opt/dev-trio", ":ro"), (directory / "log", "/work/log", ""),
              (directory / "home", "/home/bench", "")]
    if stub:
        mounts += [(directory / name, target, mode) for name, target, mode in STUB_MOUNTS]
    return mounts


def container_command(name, image, directory, snapshot, stub, cli=None, api=None):
    mounts = review_mounts(directory, snapshot, stub)
    env = {"HOME": "/home/bench", "AGENT_TEAM": TEAM, "TMUX": "", "DEV_TRIO_PM_HOST": PM_HOST,
           "DEV_TRIO_LOG_DIR": "/work/log", "AGENT_TEAM_MODELS_CONFIG": "/work/cfg/models.json"}
    options, reach = network_and_key(cli, stub, api)
    env.update(reach)
    command = ["docker", "run", "--rm", "--name", name, "--user", "1000:1000"] + boundary(snapshot) + options
    if stub:
        env.update({"REVIEWER_CLI": "/work/stub/cli", "STAGE0_STUB_BEHAVIOUR": "/work/stub/behaviour.json",
                    "STAGE0_STUB_RECORD": "/work/stub-record"})
    for key in sorted(env):
        command += ["--env", "%s=%s" % (key, env[key])]
    for source, target, mode in mounts:
        command += ["--volume", "%s:%s%s" % (source, target, mode)]
    command += ["--workdir", "/work/repo", image, "/opt/dev-trio/bin/ask-reviewer.sh", "--summary",
                "-m", MODEL_ID, "--with-spec", "/work/cfg/task.md"]
    names = sorted(env) if stub else sorted(list(env) + [credentials.VARIABLES[cli]])
    return command, names, [target for _, target, _ in mounts]


def add_stub(directory, behaviour, snapshot):
    (directory / "stub").mkdir()
    (directory / "stub-record").mkdir()
    shutil.copy(snapshot / "benchmarks" / "stage0" / "stub_cli.py", directory / "stub" / "cli")
    (directory / "stub" / "cli").chmod(0o755)
    write_json(directory / "stub" / "behaviour.json", behaviour)


def container_gone(name):
    """True only when Docker itself says that no container of this name is left."""
    for _ in range(20):
        seen = subprocess.run(["docker", "ps", "--all", "--quiet", "--filter", "name=^/%s$" % name],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=60)
        if seen.returncode == 0 and not seen.stdout.strip():
            return True
        time.sleep(0.5)
    return False


def container_removed(name, kill):
    """None when Docker says the container is gone, else why that is not known. kill: end it first.

    It never raises. A kill that fails or hangs is no answer either way, so Docker is asked
    all the same. An interrupt while asking is "not known" like any other failure: the
    caller then stops the run with the container's name instead of leaving without a word.
    """
    try:
        if kill:
            try:
                subprocess.run(["docker", "kill", name], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60)
            except (subprocess.TimeoutExpired, OSError):
                pass
        # Not gone covers both a listing that still shows it and a listing that failed.
        return None if container_gone(name) else "Docker did not report it gone"
    except (subprocess.TimeoutExpired, OSError, KeyboardInterrupt) as error:
        return "asking Docker ended with %s" % type(error).__name__


def observe(command, name, timeout, record, directory, stdin, stdout, stderr, env=None):
    """Run the container and put what happened to it on disk before anything else is done.

    However this function is left (the call ended, timed out, was interrupted, or its
    record could not be written), the container is not left behind unasked: nothing is
    read and no other attempt starts until Docker itself reports it gone. A client that
    timed out, was ended by a signal or was abandoned says nothing about its container,
    so that one is killed first.
    """
    failure = None
    try:
        try:
            done = subprocess.run(command, stdin=stdin, stdout=stdout, stderr=stderr, timeout=timeout, env=env)
            record["process_exit"] = done.returncode
        except subprocess.TimeoutExpired:
            record["timed_out"] = True
        record["finished"] = now()
        write_json(directory / "attempt.json", record)
    except BaseException as error:  # also an interrupt: the container must not outlive it unseen
        failure = error
    ended = "timed out" if record["timed_out"] else "exit %s" % record["process_exit"]
    if failure is not None:
        ended = "the runner failed: %s" % type(failure).__name__
    abandoned = failure is not None or record["timed_out"] or record["process_exit"] is None \
        or record["process_exit"] < 0
    unknown = container_removed(name, kill=abandoned)
    if unknown is not None:
        raise Stopped("the container %s of %s could not be confirmed gone after its call ended (%s): %s. "
                      "Look for it with `docker ps --all` before anything else."
                      % (name, record["attempt"], ended, unknown)) from failure
    if failure is not None:
        raise failure


def judge_model(directory, record, stub):
    """Record whether the attempt's model is confirmed, and stop the run when a person should look.

    Three things stop a run here: Docker could not start the container, and, in a run that
    calls models, an attempt that classify.validity does not count: another model, or no
    tokens, as with a refused key. Going on would spend the schedule on attempts that cannot
    be counted. A call that failed or timed out stops it too: the attempt stays a failure, but
    the next ones may fail for the same reason, such as a rate or spending limit, and none is
    repeated.

    This is the last step of an attempt: from here on it is on disk in full. An attempt
    that does not stop the run gets its `done` here; one that does gets it from locked(),
    after the reason is written.
    """
    proof, state = classify.load(directory / "evidence.json")
    record["model_valid"], record["model_reason"] = classify.validity(record, proof, state)
    write_json(directory / "attempt.json", record)
    if record["process_exit"] in (125, 126, 127):
        raise Stopped("%s: Docker could not run the container (exit %d), see stderr.txt of the attempt."
                      % (record["attempt"], record["process_exit"]), finished=directory)
    if not stub and not record["model_valid"]:
        raise Stopped("%s cannot be counted: %s." % (record["attempt"], record["model_reason"]),
                      finished=directory)
    if not stub and record["process_exit"] != 0:
        ended = "timed out" if record["timed_out"] else "exited %s" % record["process_exit"]
        raise Stopped("%s stays a failure: the call %s. Look into what it wrote (stderr.txt, and log/ or "
                      "stdout.txt) whether the next one would fail too." % (record["attempt"], ended), finished=directory)
    mark_done(directory)


def mark_done(directory):
    (Path(directory) / "done").write_text("%s\n" % now(), encoding="utf-8")


def run_attempt(directory, record, task_dir, models, image, timeout, snapshot, stub, behaviour, leak=None,
                key=None, api=None):
    """key: the API key of the attempt's CLI, None with the stub.

    leak: a file to put beside the task description. Only check_isolation.py's self-test uses it.
    api: see network_and_key. Only check_permissions.py uses it.
    """
    (directory / "cfg").mkdir()
    shutil.copy(task_dir / "task.md", directory / "cfg" / "task.md")
    if leak is not None:
        shutil.copy(leak, directory / "cfg" / "leak")
    # Only this attempt's reviewer, under a name that tells the container nothing.
    write_json(directory / "cfg" / "models.json", {"models": {MODEL_ID: models["models"][record["reviewer"]]}})
    (directory / "log").mkdir()
    prepare_home(directory / "home", record["cli"], api)
    if stub:
        add_stub(directory, behaviour, snapshot)
    build_copy(task_dir, directory / "repo")

    name = "stage0-" + uuid.uuid4().hex[:12]
    command, environment, mounts = container_command(name, image, directory, snapshot, stub, record["cli"], api)
    record.update({"environment": environment, "mounts": mounts, "container": name, "started": now()})
    write_json(directory / "attempt.json", record)

    with open(directory / "summary.json", "wb") as out, open(directory / "stderr.txt", "wb") as err:
        observe(command, name, timeout, record, directory, subprocess.DEVNULL, out, err,
                client_environment(record["cli"], key))
    stop_when_key_left(directory, record, key)

    # The log directory was written by the container: no link is followed and only a regular file is read.
    results = evidence.find_files(directory / "log", "*/*.review.json")
    record["result_files"] = len(results)
    result = evidence.read_regular(results[0]) if len(results) == 1 else None
    if result is not None:
        (directory / "review.json").write_bytes(result)
    write_json(directory / "evidence.json",
               evidence.collect("stub" if stub else record["cli"], directory / "home"))
    record["collected"] = now()
    write_json(directory / "attempt.json", record)
    judge_model(directory, record, stub)


def run_image(run_dir, image):
    """The id of image, which RUN_DIR keeps from the first invocation of either runner.

    A tag can be moved during a run. Reviews and authors run the image by this id, and an
    invocation that finds another id, or is given another image, is refused.
    """
    resolved = image_id(image)
    keep_or_compare(run_dir / "image.json", {"image": image, "image_id": resolved}, "the image or its id")
    return resolved


def image_id(image):
    done = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if done.returncode != 0 or not done.stdout.strip():
        raise Refused("the image %s is missing; see the Dockerfile" % image)
    return done.stdout.decode("utf-8").strip()


def arguments(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("run_dir")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--codex-model", required=True)
    parser.add_argument("--claude-model", required=True)
    parser.add_argument("--timeout", type=float, default=900.0, help="seconds for one attempt")
    parser.add_argument("--image")
    parser.add_argument("--withheld", default=str(withheld.DEFAULT),
                        help="directory with the withheld parts of the tasks (default: withheld/ beside this file)")
    parser.add_argument("--stub", help="JSON list of stub behaviours; no model is called")
    parser.add_argument("--max-calls", type=int,
                        help="most attempts RUN_DIR may ever hold, reviews and authors together "
                             "(required without --stub)")
    return parser


def unfinished_attempts(run_dir):
    """Names of the attempt directories without `done`: the runner never got to the end of them."""
    attempts = run_dir / "attempts"
    if not attempts.is_dir():
        return []
    return sorted(path.name for path in attempts.iterdir()
                  if path.is_dir() and not path.is_symlink() and not (path / "done").is_file())


def start(args):
    """What both runners do before their first attempt.

    Returns (run_dir, lock, stub, behaviours, image, head, snapshot); the caller closes lock.
    """
    run_dir = checked_run_dir(args.run_dir)
    stub = args.stub is not None
    if not stub and args.max_calls is None:
        raise Refused("--max-calls is required for a run that calls models")
    behaviours = stub_behaviours(args.stub) if stub else None
    image = args.image or ("stage0-attempt:base" if stub else "stage0-attempt:cli")
    head, dirty = checkout_state()
    if dirty and not stub:
        raise Refused("dev-trio or benchmarks has uncommitted changes; commit them before calling models")
    lock = lock_run(run_dir)
    try:
        if (run_dir / "stopped").exists():
            raise Refused("RUN_DIR was stopped: %s Look into it, then remove the file `stopped` there to go on."
                          % (run_dir / "stopped").read_text(encoding="utf-8").strip())
        unfinished = unfinished_attempts(run_dir)
        if unfinished:
            raise Refused("RUN_DIR holds %d attempt(s) the runner did not finish: %s. It failed or was "
                          "interrupted while it worked on them, and none is run again. Look into each, "
                          "make sure the container its attempt.json names is gone (`docker ps --all`), "
                          "%sthen put an empty file `done` into its directory to go on."
                          % (len(unfinished), ", ".join(unfinished),
                             "" if stub else "look for the API keys in it with `credentials.py search`, "))
        if (run_dir / "run.json").exists() != (run_dir / "snapshot").exists():
            raise Refused("RUN_DIR holds a snapshot without its settings, or the reverse; use a new RUN_DIR")
        snapshot = take_snapshot(run_dir, args.withheld)
        keep_or_compare(run_dir / "run.json", {
            "checkout": head, "seed": args.seed, "stub": stub, "snapshot": tree_digest(snapshot),
            "models_approved": {"bench-codex": args.codex_model, "bench-claude": args.claude_model}},
            "the settings")
        (run_dir / "attempts").mkdir(exist_ok=True)
    except BaseException:
        lock.close()
        raise
    return run_dir, lock, stub, behaviours, image, head, snapshot


def behaviours_digest(behaviours):
    if behaviours is None:
        return None
    return hashlib.sha256(json.dumps(behaviours, sort_keys=True).encode("utf-8")).hexdigest()


def locked(run_dir, lock, body):
    """Run body while the lock is held; a Stopped leaves its reason in RUN_DIR/stopped."""
    try:
        return body()
    except Stopped as stopped:
        # The reason may quote what a container wrote; it is written whatever it holds.
        (run_dir / "stopped").write_text("%s\n" % stopped, encoding="utf-8", errors="backslashreplace")
        if stopped.finished is not None:
            mark_done(stopped.finished)
        raise
    finally:
        lock.close()


def run(args):
    run_dir, lock, stub, behaviours, image, head, snapshot = start(args)
    return locked(run_dir, lock, lambda: run_locked(args, run_dir, stub, behaviours, image, head, snapshot))


def run_locked(args, run_dir, stub, behaviours, image, head, snapshot):
    bench = snapshot / "benchmarks" / "stage0"
    models = render_models(args.codex_model, args.claude_model, bench)
    approved = {"bench-codex": args.codex_model, "bench-claude": args.claude_model}
    resolved = run_image(run_dir, image)
    versions = {} if stub else {cli: cli_version(resolved, cli) for cli in REVIEWERS.values()}
    planned = schedule(bench / "tasks", args.seed)
    keep_or_compare(run_dir / "reviews.json", {
        "image": image, "image_id": resolved, "timeout_seconds": args.timeout, "pm_host": PM_HOST, "cli_versions": versions,
        "stub_behaviours": behaviours_digest(behaviours),
        "attempts": [{"attempt": "a%03d" % order, "task": task_dir.name, "reviewer": reviewer}
                     for order, (task_dir, _, reviewer) in enumerate(planned, start=1)]},
        "the review schedule or its settings")
    keys = {} if stub else read_keys(REVIEWERS.values())

    attempts_dir = run_dir / "attempts"
    launched = 0
    for order, (task_dir, task_class, reviewer) in enumerate(planned, start=1):
        attempt = "a%03d" % order
        directory = attempts_dir / attempt
        if directory.exists():
            continue
        if args.limit is not None and launched >= args.limit:
            break
        if not budget_left(attempts_dir, args.max_calls):
            raise Refused("stopped before %s: RUN_DIR already holds --max-calls attempts" % attempt)
        directory.mkdir()
        cli = REVIEWERS[reviewer]
        record = {"attempt": attempt, "order": order, "role": "review", "task": task_dir.name,
                  "task_class": task_class, "reviewer": reviewer, "cli": cli,
                  "model_approved": approved[reviewer], "cli_version": "stub" if stub else versions[cli],
                  "checkout": head, "image": image, "image_id": resolved, "timeout_seconds": args.timeout,
                  "process_exit": None, "timed_out": False}
        write_json(directory / "attempt.json", record)
        behaviour = behaviours[(order - 1) % len(behaviours)] if stub else None
        run_attempt(directory, record, task_dir, models, resolved, args.timeout, snapshot, stub, behaviour,
                    key=keys.get(cli))
        launched += 1
        print("%s %s %s: exit %s%s" % (attempt, reviewer, task_dir.name, record["process_exit"],
                                        ", timed out" if record["timed_out"] else ""))
    return 0


def main(argv=None):
    parser = arguments(__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, help="stop after this many attempts of this invocation")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Refused as refusal:
        print("run_reviews: %s" % refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
