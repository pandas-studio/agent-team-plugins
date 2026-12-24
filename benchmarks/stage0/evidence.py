"""What a CLI's own records say about an attempt: the model it ran and its usage.

The wrapper's run.json names the registry id and is written on a best-effort
basis, so it is not evidence of the model. Each CLI leaves records of its own
under its home directory; a collector reads them from the attempt's home,
which the runner creates empty for that attempt and keeps beside its other
files. One attempt is one session: when the home holds no session record or
more than one, the records cannot be tied to the attempt and no model counts
as observed.

A collector returns
    model_observed  the one model the records name, or None when they name
                    none or more than one
    models          every model the records name
    usage           token counts, or None when the records hold none
    details         other settings the records state (sandbox, CLI version)
    source          where this was read, or why nothing was

The shapes read here were taken from records written by codex-cli 0.179.0 and
Claude Code 2.1.354. A record of another shape yields None, never a guess.

The home directory was written by the container, so nothing in it is trusted:
only regular files are read, a link is never followed, a directory that is a
link is not entered, and a file above 64 MiB is not read. A record that
cannot be read this way counts as a session without a model.
"""

import fnmatch
import json
import os
import stat
from pathlib import Path

LARGEST = 64 * 1024 * 1024


def read_regular(path, largest=LARGEST):
    """The bytes of a regular file that is not a link and not above largest, else None."""
    try:
        descriptor = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode) or status.st_size > largest:
            return None
        with os.fdopen(os.dup(descriptor), "rb") as handle:
            return handle.read(largest + 1)[:largest]
    except OSError:
        return None
    finally:
        os.close(descriptor)


def find_files(root, pattern, unreadable=None):
    """Paths under root whose parts match pattern part by part; no link is followed on the way.

    unreadable: a list that gets the path of every directory that could not be listed. A
    caller that must know it saw everything passes one.
    """
    wanted = pattern.split("/")
    found = []

    def failed(error):
        if unreadable is not None:
            unreadable.append(str(getattr(error, "filename", None) or root))
    for directory, names, files in os.walk(str(root), onerror=failed, followlinks=False):
        names[:] = [name for name in names if not os.path.islink(os.path.join(directory, name))]
        relative = Path(directory).relative_to(root).parts
        if len(relative) >= len(wanted):
            names[:] = []
            continue
        if len(relative) == len(wanted) - 1:
            for name in files:
                parts = relative + (name,)
                if all(fnmatch.fnmatchcase(part, want) for part, want in zip(parts, wanted)):
                    found.append(Path(directory) / name)
    return sorted(found)


def _lines(path):
    data = read_regular(path)
    if data is None:
        return
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def _hidden(unreadable):
    return "%d directories under the home could not be read" % len(unreadable)


def _result(models, usage, details, source, sessions=1, complete=True):
    """The model counts as observed only when one session names exactly one, in every record of it."""
    models = sorted(models)
    observed = models[0] if len(models) == 1 and sessions == 1 and complete else None
    return {"model_observed": observed, "models": models,
            "usage": usage if sessions == 1 else None, "details": details, "source": source}


def collect_codex(home):
    """Codex writes one rollout file per session under .codex/sessions."""
    unreadable = []
    files = find_files(home, ".codex/sessions/*/*/*/rollout-*.jsonl", unreadable)
    if unreadable:
        return _result([], None, {}, _hidden(unreadable), complete=False)
    if not files:
        return _result([], None, {}, "no rollout file under .codex/sessions")
    models, details, usage = set(), {"sessions": len(files)}, None
    for path in files:
        for record in _lines(path):
            payload = record.get("payload")
            if not isinstance(payload, dict):
                continue
            if record.get("type") == "turn_context":
                if isinstance(payload.get("model"), str) and payload["model"].strip():
                    models.add(payload["model"])
                for key in ("sandbox_policy", "approval_policy", "effort"):
                    if key in payload:
                        details[key] = payload[key]
            elif record.get("type") == "session_meta" and "cli_version" in payload:
                details["cli_version"] = payload["cli_version"]
            elif record.get("type") == "event_msg" and payload.get("type") == "token_count":
                info = payload.get("info")
                if isinstance(info, dict) and isinstance(info.get("total_token_usage"), dict):
                    usage = info["total_token_usage"]
    if len(files) != 1:
        return _result(models, None, details, "%d rollout files, expected one" % len(files), len(files))
    return _result(models, usage, details, ".codex/sessions rollout")


def collect_claude(home):
    """Claude Code writes one transcript per session under .claude/projects, and one per subagent beside it.

    A subagent may run another model than the session, so its transcript counts: an attempt
    whose subagent ran a second model has no single observed model. Each transcript has to
    name its model itself: one that cannot be read, or names no model, may hide another
    model, so the attempt then has no observed model either. The value "<synthetic>" marks
    a message the CLI made up itself and is not a model.
    """
    unreadable = []
    files = find_files(home, ".claude/projects/*/*.jsonl", unreadable)
    subagents = find_files(home, ".claude/projects/*/*/subagents/*.jsonl", unreadable)
    if unreadable:
        # A directory that cannot be listed may hold a transcript of another model.
        return _result([], None, {}, _hidden(unreadable), complete=False)
    if not files:
        return _result([], None, {}, "no transcript under .claude/projects")
    models, details, per_message = set(), {"sessions": len(files), "subagent_transcripts": len(subagents)}, {}
    unnamed = 0
    for path in files + subagents:
        named = set()
        for record in _lines(path):
            message = record.get("message")
            if record.get("type") != "assistant" or not isinstance(message, dict):
                continue
            if isinstance(message.get("model"), str) and message["model"].strip() \
                    and message["model"] != "<synthetic>":
                named.add(message["model"])
            if "version" in record:
                details["cli_version"] = record["version"]
            if isinstance(message.get("usage"), dict):
                key = message.get("id")
                per_message[key if isinstance(key, str) else len(per_message)] = message["usage"]
        models |= named
        unnamed += not named
    details["transcripts_without_a_model"] = unnamed
    usage = None
    if per_message:
        usage = {}
        for counts in per_message.values():
            for key, value in counts.items():
                if isinstance(value, int) and not isinstance(value, bool):
                    usage[key] = usage.get(key, 0) + value
    if len(files) != 1:
        return _result(models, None, details, "%d transcripts, expected one" % len(files), len(files))
    if unnamed:
        return _result(models, usage, details, "%d of %d transcripts name no model" % (unnamed, len(files + subagents)),
                       complete=False)
    return _result(models, usage, details, ".claude/projects transcript")


def collect_stub(home):
    files = find_files(home, ".stage0-stub/session.json")
    try:
        record = json.loads(read_regular(files[0]).decode("utf-8"))
    except (IndexError, AttributeError, ValueError):
        return _result([], None, {}, "no record at .stage0-stub/session.json")
    if not isinstance(record, dict):
        return _result([], None, {}, "the record at .stage0-stub/session.json is not an object")
    model = record.get("model")
    return _result([model] if isinstance(model, str) else [], record.get("usage"), {},
                   ".stage0-stub/session.json")


COLLECTORS = {"stub": collect_stub, "codex": collect_codex, "claude": collect_claude}


def collect(kind, home):
    if kind not in COLLECTORS:
        return _result([], None, {}, "no collector for %r" % kind)
    return COLLECTORS[kind](home)
