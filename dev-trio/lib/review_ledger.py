#!/usr/bin/env python3
"""review_ledger.py — keep review runs as private, immutable records.

Run through bin/review-ledger.sh. One record is what one
`ask-reviewer.sh --summary` call printed, filed under a named thread and a
round number:

    <root>/.gitignore                         one line: *
    <root>/<thread>/thread.json
    <root>/<thread>/<record_id>.record.json
    <root>/<thread>/<record_id>.void.json

The ledger opens none of the files a run leaves. `record` takes the summary
document and the exit status the caller saw, and refuses the pair when they
disagree. A published file is linked into place and never rewritten.

Exit codes: 0 done (a repeat that changed nothing included); 1 a file-system
error; 2 usage, a thread or record that is not there, or a ledger directory
that is missing or not private; 3 the summary cannot be recorded, or a read
was incomplete; 4 the destination holds something else, or something damaged.

README.md, "Review ledger", has the commands and the limits.
"""

import argparse
import datetime
import errno
import hashlib
import json
import os
import pwd
import re
import secrets
import shlex
import stat
import subprocess
import sys

EXIT_IO = 1
EXIT_USAGE = 2
EXIT_SOURCE = 3
EXIT_CONFLICT = 4

# One bound for every file a command reads, so nothing published is later
# unreadable: record() refuses to publish past it, and a title or a void
# reason is far too short to reach it.
READ_MAX = 1024 * 1024
TEXT_MAX = 1000

# Lowercase only: on a case-insensitive volume two names that differ in case
# are one directory.
THREAD_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
STEM_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RECORD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.[0-9a-f]{12}")
DECIMAL_RE = re.compile(r"[0-9]{1,3}")

RESULT_SUFFIX = ".review.json"
RECORD_SUFFIX = ".record.json"
VOID_SUFFIX = ".void.json"
THREAD_FILE = "thread.json"
IGNORE_NAME = ".gitignore"
IGNORE_BYTES = b"*\n"
SEVERITIES = (("blocker", "B"), ("major", "M"), ("minor", "m"))
STATUSES = ("ok", "parse-failed", "invocation-failed", "permission-denied")

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HELPERS = os.path.join(PLUGIN_ROOT, "lib", "ledger-helpers.sh")
HELPER_CANNOT_CREATE = 4   # ledger-helpers.sh prepare-dir: mkdir failed

REPAIR = "move it out of the ledger by hand and run the command again"

# A directory descriptor that needs search permission only, as `mkdir -p`
# does: O_SEARCH on macOS, O_PATH on Linux. Neither follows a link.
# O_SEARCH in macOS's <sys/fcntl.h> is O_EXEC (0x40000000) | O_DIRECTORY. A
# Python built without it in os (python.org's 3.12.10) runs on a kernel that
# has it, so on macOS the value is used as the kernel defines it.
DARWIN_O_SEARCH = 0x40100000


def native_search_flag(module=os):
    return getattr(module, "O_SEARCH", 0) or getattr(module, "O_PATH", 0)


def search_flag_guessed(module=os, platform=sys.platform):
    """True when the flag is Darwin's kernel value, not one os provides."""
    return platform == "darwin" and not native_search_flag(module)


def directory_flags(module=os, platform=sys.platform):
    """The flags open_directory tries first."""
    if search_flag_guessed(module, platform):
        flag = DARWIN_O_SEARCH
    else:
        flag = native_search_flag(module) or os.O_RDONLY
    return flag | os.O_DIRECTORY | os.O_NOFOLLOW


DIR_FLAGS_GUESSED = search_flag_guessed()
READ_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
DIR_FLAGS = directory_flags()
# What a lookup of a name can fail with when the name is not a usable
# directory: a refusal. Any other error is the file system's (exit 1).
REFUSED_LOOKUP = (errno.ELOOP, errno.ENOTDIR, errno.ENOENT, errno.EACCES, errno.EPERM)


class LedgerError(Exception):
    """A refusal with its exit code; the message goes to stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class Damaged(Exception):
    """A published file that cannot be used; the message is the reason."""


class NotRegular(Exception):
    """What was opened is not a regular file."""


class TooLong(Exception):
    """A file longer than its bound."""


# -- serialization and identity ---------------------------------------------

def canonical(value):
    """The one serialization every digest and every published file uses:
    sorted keys, no insignificant whitespace, every non-ASCII character
    escaped. The result is ASCII, so an unpaired surrogate cannot fail it."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def short_id(inputs_sha256):
    return inputs_sha256[:12]


def sealed(obj):
    """obj with self_sha256, the digest of the rest."""
    out = dict(obj)
    out["self_sha256"] = digest(obj)
    return out


def file_bytes(obj):
    return (canonical(obj) + "\n").encode("ascii")


def _reject_constant(name):
    raise ValueError(name)


def strict_json(data):
    """One JSON value from bytes; ValueError for anything else. NaN and the
    infinities are not JSON, and json.loads would take them."""
    return json.loads(data.decode("utf-8"), parse_constant=_reject_constant)


def is_int(value):
    """A JSON number with no fraction. True and False are not integers."""
    return type(value) is int


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# -- what is printed -----------------------------------------------------------

def shown(text):
    """text as it is printed: a backslash doubled, and every character that
    could move the cursor or end the line written as \\uXXXX. Stored values
    are never changed; this is for output only."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif (code < 0x20 or code == 0x7F or 0x80 <= code <= 0x9F
              or code in (0x2028, 0x2029) or 0xD800 <= code <= 0xDFFF):
            out.append("\\u%04x" % code)
        else:
            out.append(ch)
    return "".join(out)


def emit(*fields):
    sys.stdout.write("\t".join(fields) + "\n")


def warn(message):
    if sys.stderr is not None:
        sys.stderr.write("review-ledger: " + message + "\n")


# -- reading -------------------------------------------------------------------

def read_bounded(path, nofollow, limit=READ_MAX):
    """The bytes of a regular file, read once and never waited for. A FIFO, a
    directory or a device is NotRegular; more than limit bytes is TooLong."""
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    if nofollow:
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if nofollow and exc.errno in (errno.ELOOP, errno.EMLINK):
            raise NotRegular("a symbolic link")
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotRegular("not a regular file")
        chunks = []
        total = 0
        while total <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > limit:
            raise TooLong("longer than %d bytes" % limit)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _member(obj, name, kind):
    value = obj.get(name) if isinstance(obj, dict) else None
    good = is_int(value) if kind is int else isinstance(value, kind)
    if not good:
        raise Damaged("member %s is missing or has another type" % name)
    return value


def check_result(result):
    """What show and recall read from a stored result has the types the
    wrappers' reader gives it, or the file is damaged: never half-used."""
    status = _member(result, "status", str)
    if status not in STATUSES:
        raise Damaged("result.status is not a status the ledger knows")
    if status == "ok":
        _member(result, "verdict", str)
    findings = _member(result, "findings", dict)
    for key, _letter in SEVERITIES:
        value = findings.get(key)
        if value is not None and not (isinstance(value, list)
                                      and all(isinstance(item, str) for item in value)):
            raise Damaged("result.findings.%s is neither null nor a list of strings" % key)


def load_published(path, kind, thread):
    """The object of a published file that is sound, else Damaged. A file
    that is not there is FileNotFoundError, which is not damage."""
    file_name = os.path.basename(path)
    try:
        data = read_bounded(path, nofollow=True)
    except FileNotFoundError:
        raise
    except NotRegular as exc:
        raise Damaged(str(exc))
    except TooLong:
        raise Damaged("larger than 1 MiB")
    except OSError as exc:
        raise Damaged("cannot be read (%s)" % exc.strerror)
    try:
        obj = strict_json(data)
    except (ValueError, RecursionError):
        raise Damaged("not valid JSON")
    if not isinstance(obj, dict):
        raise Damaged("not a JSON object")
    if not is_int(obj.get("schema_version")) or obj["schema_version"] != 1:
        raise Damaged("schema_version is not 1")
    stated = _member(obj, "self_sha256", str)
    if kind == "thread":
        _member(obj, "title", str)
        _member(obj, "opened_at", str)
        location = _member(obj, "thread", str)
        expected_name = THREAD_FILE
    elif kind == "void":
        _member(obj, "reason", str)
        _member(obj, "voided_at", str)
        location = _member(obj, "thread", str)
        marker_id = _member(obj, "record_id", str)
        if not RECORD_ID_RE.fullmatch(marker_id):
            raise Damaged("record_id does not have the form of a record id")
        expected_name = marker_id + VOID_SUFFIX
    else:
        inputs = _member(obj, "inputs", dict)
        location = _member(inputs, "thread", str)
        _member(inputs, "round", int)
        source = _member(inputs, "source", dict)
        run_stem = _member(source, "run_stem", str)
        if not STEM_RE.fullmatch(run_stem):
            raise Damaged("run_stem does not have the form of a run stem")
        _member(source, "result_path", str)
        _member(source, "result_sha256", str)
        inputs_sha256 = _member(obj, "inputs_sha256", str)
        record_id = _member(obj, "record_id", str)
        if not RECORD_ID_RE.fullmatch(record_id):
            raise Damaged("record_id does not have the form of a record id")
        _member(obj, "exit_status", int)
        _member(obj, "model", str)
        paths = _member(obj, "paths", dict)
        for name in ("log", "final", "result"):
            _member(paths, name, str)
        check_result(_member(obj, "result", dict))
        _member(obj, "recorded_at", str)
        expected_name = record_id + RECORD_SUFFIX
    rest = {key: value for key, value in obj.items() if key != "self_sha256"}
    if digest(rest) != stated:
        raise Damaged("self_sha256 is not the digest of the file")
    if kind == "record":
        if digest(inputs) != inputs_sha256:
            raise Damaged("inputs_sha256 is not the digest of inputs")
        if record_id != run_stem + "." + short_id(inputs_sha256):
            raise Damaged("record_id does not follow from inputs")
    if location != thread:
        raise Damaged("it belongs to thread %s" % shown(location))
    if file_name != expected_name:
        raise Damaged("its name is not the id it states")
    return obj


# -- helpers that run the wrappers' own shell functions -------------------------

def run_helper(verb, *arguments, data=None):
    command = ["bash", HELPERS, verb, *arguments]
    try:
        return subprocess.run(command, input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE)
    except OSError as exc:
        raise LedgerError(EXIT_USAGE, "cannot run %s: %s" % (HELPERS, exc.strerror))


def prepare_dir(path):
    """The wrappers' checks for a private directory, which also create what is
    missing. Returns the physical path the helper printed."""
    proc = run_helper("prepare-dir", path)
    if proc.returncode != 0 or not proc.stdout.endswith(b"\n"):
        detail = proc.stderr.decode("utf-8", "replace").strip()
        detail = ": " + shown(detail) if detail else ""
        # The helper's exit 4 is mkdir failing; anything else is a refusal.
        if proc.returncode == HELPER_CANNOT_CREATE:
            raise LedgerError(EXIT_IO, "cannot create the directory %s%s" % (shown(path), detail))
        raise LedgerError(EXIT_USAGE, "the directory %s was refused%s" % (shown(path), detail))
    return os.fsdecode(proc.stdout[:-1])


def check_paths(paths, team=None):
    """The wrappers' checks on each path and every ancestor, creating
    nothing; team is also checked as the directory the files go in."""
    arguments = (["--team", team] if team is not None else []) + list(paths)
    proc = run_helper("check-paths", *arguments)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise LedgerError(EXIT_USAGE, "the ledger directory was refused%s"
                          % (": " + shown(detail) if detail else ""))


def read_result(result):
    """result as the wrappers' validating reader prints it."""
    proc = run_helper("read-result", data=canonical(result).encode("ascii"))
    if proc.returncode == 3:
        raise LedgerError(EXIT_SOURCE, "the summary's result is not a review result "
                          "the wrapper's reader accepts")
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise LedgerError(EXIT_USAGE, "cannot validate the result%s"
                          % (": " + shown(detail) if detail else ""))
    try:
        value = strict_json(proc.stdout)
    except ValueError:
        raise LedgerError(EXIT_USAGE, "the result reader printed something that is not JSON")
    if not isinstance(value, dict):
        raise LedgerError(EXIT_USAGE, "the result reader printed something that is not an object")
    return value


# -- where the ledger is ----------------------------------------------------

def locator(args):
    if args.ledger_dir is not None:
        if not args.ledger_dir:
            raise LedgerError(EXIT_USAGE, "--ledger-dir needs a path")
        # Not os.path.abspath, which drops "x/.." before a link at x is
        # resolved: the same spelling in DEV_TRIO_LEDGER_DIR would then name
        # another directory.
        return os.path.join(os.getcwd(), args.ledger_dir)
    from_env = os.environ.get("DEV_TRIO_LEDGER_DIR", "")
    if from_env:
        if not os.path.isabs(from_env):
            raise LedgerError(EXIT_USAGE, "DEV_TRIO_LEDGER_DIR must be an absolute path")
        return from_env
    proc = run_helper("main-worktree")
    fields = proc.stdout.split(b"\0\0", 1)[0].split(b"\0")
    if (proc.returncode != 0 or not fields[0].startswith(b"worktree ")
            or b"bare" in fields[1:]):
        raise LedgerError(
            EXIT_USAGE,
            "cannot find this repository's main worktree (not a repository, a bare one, "
            "git missing or timed out, or too many worktrees); "
            "pass --ledger-dir PATH or set DEV_TRIO_LEDGER_DIR")
    return os.path.join(os.fsdecode(fields[0][len(b"worktree "):]), ".dev-trio", "ledger")


def private_problem(path):
    """None when path is a real directory owned by the caller with mode
    700; else what is wrong with it. The owner's own bits are required too: a
    directory its owner cannot list would stop a scan half way."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "it is not there"
    return stat_problem(info, path)


def stat_problem(info, path):
    """private_problem for a stat result already taken."""
    if stat.S_ISLNK(info.st_mode):
        return "it is a symbolic link"
    if not stat.S_ISDIR(info.st_mode):
        return "it is not a directory"
    mode = stat.S_IMODE(info.st_mode)
    # The permission bits only. A setgid bit is not looked at: on Linux a
    # directory inherits it from its parent, and chmod 700 does not clear it.
    if info.st_uid != os.getuid() or mode & 0o777 != 0o700:
        quoted = shlex.quote(path)
        # Escaping would change a quoted path that holds a backslash or a
        # control character, and the command would then name another path.
        repair = ("run: chmod 700 %s" % quoted if shown(quoted) == quoted
                  else "run chmod 700 on that directory")
        return ("it is not a directory of yours with permission bits 700 (mode %03o); %s"
                % (mode, repair))
    return None


def require_private(path, what):
    problem = private_problem(path)
    if problem:
        raise LedgerError(EXIT_USAGE, "%s %s: %s" % (what, shown(path), problem))


class Unresolved(Exception):
    """A locator that does not lead to a directory; the message is why."""


MAX_LINKS = 40   # Linux's bound before ELOOP; located() also asks the kernel (macOS: 32)


def resolve_existing(place):
    """Follow the absolute path place one component at a time, as the kernel
    would, over what exists; create nothing.

    Returns (physical, tail, paths): the physical directory the existing part
    leads to, the components after the first missing one, and every link and
    directory the walk went through, for check_paths. A directory that a later
    ".." leaves is among them: it was traversed. os.path.realpath does the
    same walk but does not say what it followed.

    A link or a directory someone else owns is refused on the lstat the walk
    used, before the link is read or the directory entered: once each one is
    the caller's or root's, in a directory check_paths then finds safe, nobody
    else can replace it, so what was followed is what gets checked."""
    uid = os.getuid()
    end_of_link = object()   # pushed under a link's components
    pending = [part for part in reversed(place.split("/")) if part not in ("", ".")]
    current = "/"
    paths = []
    links = 0
    open_links = 0
    while pending:
        part = pending.pop()
        if part is end_of_link:
            open_links -= 1
            continue
        try:
            if part == "..":
                # The kernel needs search permission on current to leave it.
                os.lstat(os.path.join(current, ".."))
                current = os.path.dirname(current)
                continue
            path = os.path.join(current, part)
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                if open_links:
                    raise Unresolved("a link on the way leads to nothing at %s" % shown(path))
                tail = [part] + [item for item in reversed(pending) if item is not end_of_link]
                return current, tail, prune(paths)
            if stat.S_ISLNK(info.st_mode):
                if info.st_uid not in (0, uid):
                    raise LedgerError(EXIT_USAGE, "the ledger directory was refused: unsafe "
                                      "log symlink: %s (must be owned by root or the caller)"
                                      % shown(path))
                links += 1
                if links > MAX_LINKS:
                    raise Unresolved("more than %d links" % MAX_LINKS)
                target = os.readlink(path)
                paths.append(path)
                pending.append(end_of_link)
                open_links += 1
                pending.extend(part for part in reversed(target.split("/"))
                               if part not in ("", "."))
                if target.startswith("/"):
                    current = "/"
            elif stat.S_ISDIR(info.st_mode):
                if info.st_uid not in (0, uid):
                    raise LedgerError(EXIT_USAGE, "the ledger directory was refused: unsafe "
                                      "log ancestor: %s (must be owned by root or the caller)"
                                      % shown(path))
                current = path
                paths.append(path)
            else:
                raise Unresolved("%s is not a directory" % shown(path))
        except OSError as exc:
            raise Unresolved("%s: %s" % (shown(exc.filename or current), exc.strerror or exc))
    return current, [], prune(paths)


def prune(paths):
    """paths without those another one lies under: check_paths walks each
    path up to / anyway."""
    kept = []
    for path in paths:
        if path in kept:
            continue
        if any(other.startswith(path.rstrip("/") + "/") for other in paths):
            continue
        kept.append(path)
    return kept


def located(args, create):
    """(place, physical, tail, paths) for the root, or the refusal for a
    locator that does not lead to one."""
    place = locator(args)
    hint = "" if create is None else "; `open` a thread first"
    try:
        physical, tail, paths = resolve_existing(place)
        # The kernel's own lookup of the spelling must agree with the walk: it
        # has limits the walk does not repeat (macOS stops at 32 links, and a
        # spelling can be too long to look up). It reaches the same directory,
        # or, where part of the path is not there yet, fails for that reason.
        try:
            found = os.stat(place)
            same = os.path.samestat(found, os.stat(physical))
        except FileNotFoundError:
            found = same = None
        except OSError as exc:
            raise Unresolved(exc.strerror or str(exc))
        if (found is None) != bool(tail) or same is False:
            raise Unresolved("the system resolves it to another directory")
    except Unresolved as exc:
        if create:
            raise LedgerError(EXIT_USAGE, "cannot use %s as a ledger: %s"
                              % (shown(place), exc))
        raise LedgerError(EXIT_USAGE, "there is no ledger at %s (%s)%s"
                          % (shown(place), exc, hint))
    if tail and not create:
        raise LedgerError(EXIT_USAGE, "there is no ledger at %s%s" % (shown(place), hint))
    if ".." in tail:
        # What ".." would name depends on a directory that is not there yet.
        raise LedgerError(EXIT_USAGE, "cannot use %s as a ledger: \"..\" follows %s, "
                          "which is not there" % (shown(place), shown(tail[0])))
    return place, physical, tail, paths


def root_for_read(args):
    _place, root, _tail, paths = located(args, create=None)
    require_private(root, "ledger directory")
    check_paths(paths, team=root)
    return root


def root_for_write(args, create):
    """The physical root, checked as a log directory is. Only `open` creates
    one; for the other commands a ledger that is not there is a refusal."""
    place, physical, tail, paths = located(args, create)
    if not create:
        require_private(physical, "ledger directory")
        check_paths(paths, team=physical)
        check_ignore(physical, create)
        return physical
    if tail:
        return create_root(place, physical, tail, paths)
    check_paths(paths, team=physical)
    # Its existing part is physical now, so the helper's own walk over the
    # spelling meets no link and no "..".
    wanted = physical
    root = prepare_dir(wanted)
    if root != wanted:
        raise LedgerError(EXIT_USAGE, "ledger directory %s is not the directory %s leads to"
                          % (shown(root), shown(place)))
    require_private(root, "ledger directory")
    check_ignore(root, create)
    return root


def create_root(place, physical, tail, paths):
    """`open` of a ledger whose last part, tail, is not there: each missing
    directory is created and opened relative to the descriptor of the one
    before it, so a name someone else puts there after the checks is never
    followed or entered."""
    wanted = os.path.join(physical, *tail)
    # Both are refused before anything is made, as the wrappers' helper
    # refuses them. Only the macOS ACL check needs the caller's name.
    if tail[-1].endswith("\n"):
        raise LedgerError(EXIT_USAGE, "cannot use %s as a ledger: its name ends in a newline"
                          % shown(place))
    try:
        if sys.platform == "darwin":
            pwd.getpwuid(os.getuid())
    except KeyError:
        raise LedgerError(EXIT_USAGE, "the ledger directory was refused: "
                          "dev-trio: cannot identify caller for log ACL validation")
    parent = open_directory(physical, None, physical)
    try:
        # physical by name as well: under "/" the walk lists no directory.
        check_paths(paths + [physical])
        # Once the checks pass nobody else can replace physical, so the
        # descriptor taken before them is the directory they checked.
        same_directory(physical, parent)
    except BaseException:
        os.close(parent)
        raise
    last = create_tail(parent, physical, tail, wanted)
    try:
        # Read-only: a helper that creates could make a tail moved aside in
        # the meantime again, under the same name.
        check_paths([wanted], team=wanted)
        found = same_directory(wanted, last)
    finally:
        os.close(last)
    # The stat the identity check took: a second lookup could fail in ways
    # that check maps and this would not.
    problem = stat_problem(found, wanted)
    if problem:
        raise LedgerError(EXIT_USAGE, "ledger directory %s: %s" % (shown(wanted), problem))
    check_ignore(wanted, True)
    return wanted


def create_tail(parent, physical, tail, wanted):
    """Create each name of tail under the descriptor parent, which this call
    closes; return a descriptor of the last one."""
    path = physical
    try:
        for name in tail:
            path = os.path.join(path, name)
            try:
                os.mkdir(name, 0o700, dir_fd=parent)
            except FileExistsError:
                # Not entered, whatever it is: a rerun walks it and checks it
                # as it checks any directory that is already there.
                raise LedgerError(EXIT_IO, "%s appeared while open was creating it; "
                                  "run the command again" % shown(path))
            except OSError as exc:
                raise LedgerError(EXIT_IO, "cannot create the directory %s: %s: %s"
                                  % (shown(wanted), shown(path), exc.strerror))
            child = open_directory(name, parent, path)
            # The child is the one to close from here on, even if this fails.
            parent, previous = child, parent
            os.close(previous)
            try:
                info = os.fstat(parent)
            except OSError as exc:
                raise lookup_error(path, exc)
            problem = stat_problem(info, path)
            if problem:
                raise LedgerError(EXIT_USAGE, "ledger directory %s: %s" % (shown(path), problem))
        return parent
    except BaseException:
        os.close(parent)
        raise


def lookup_error(path, exc):
    if exc.errno in REFUSED_LOOKUP:
        return LedgerError(EXIT_USAGE, "the ledger directory was refused: %s: %s"
                           % (shown(path), exc.strerror))
    return LedgerError(EXIT_IO, "cannot open the directory %s: %s" % (shown(path), exc.strerror))


def open_directory(name, dir_fd, path):
    try:
        try:
            return os.open(name, DIR_FLAGS, dir_fd=dir_fd)
        except OSError as exc:
            # A kernel that does not know the guessed value: open as a Python
            # without it did before, with read permission.
            if not (DIR_FLAGS_GUESSED and exc.errno == errno.EINVAL):
                raise
        return os.open(name, READ_DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise lookup_error(path, exc)


def same_directory(path, fd):
    """The stat of path, which must be the directory fd holds. lstat: path is
    physical, and a link put there would lead somewhere the checks did not
    walk."""
    try:
        found = os.lstat(path)
        held = os.fstat(fd)
    except OSError as exc:
        raise lookup_error(path, exc)
    if not os.path.samestat(found, held):
        raise LedgerError(EXIT_USAGE, "the ledger directory was refused: %s is not the "
                          "directory that was checked" % shown(path))
    return found


def check_ignore(root, create):
    """<root>/.gitignore must be a regular file holding exactly one line: *"""
    path = os.path.join(root, IGNORE_NAME)
    for _attempt in (1, 2):
        try:
            data = read_bounded(path, nofollow=True, limit=len(IGNORE_BYTES))
        except FileNotFoundError:
            if not create:
                raise LedgerError(EXIT_USAGE, "the ledger at %s has no .gitignore; "
                                  "`open` a thread to put it back" % shown(root))
            publish(root, IGNORE_NAME, IGNORE_BYTES)
            continue
        except (NotRegular, TooLong):
            data = None
        except OSError as exc:
            raise LedgerError(EXIT_USAGE, "%s cannot be read (%s); it must be a regular "
                              "file holding one line: *" % (shown(path), exc.strerror))
        if data != IGNORE_BYTES:
            raise LedgerError(EXIT_USAGE, "%s must be a regular file holding one line: *"
                              % shown(path))
        return
    raise LedgerError(EXIT_IO, "cannot create %s" % shown(path))


# -- publication ------------------------------------------------------------------

def publish(directory, name, data):
    """Link data to directory/name. True when this call created the name;
    False when the name was already there, in which case nothing is written
    and the caller reads what exists. Nothing is ever renamed over a file."""
    final = os.path.join(directory, name)
    if os.path.lexists(final):
        # A repeat must not need room on the disk to find its file.
        return False
    temporary = os.path.join(
        directory, ".%s.%d.%s.tmp" % (name, os.getpid(), secrets.token_hex(4)))
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as exc:
        raise LedgerError(EXIT_IO, "cannot create %s: %s" % (shown(temporary), exc.strerror))
    try:
        try:
            # The mode asked for is not always the mode given: a Linux default
            # ACL on the directory can take the owner's own bits away. Changed
            # only when it differs, so a file system that refuses chmod still
            # takes a file that came out right.
            try:
                if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
                    os.fchmod(fd, 0o600)
            except OSError as exc:
                raise LedgerError(EXIT_IO, "cannot set mode 600 on %s: %s"
                                  % (shown(temporary), exc.strerror))
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
            except OSError as exc:
                raise LedgerError(EXIT_IO, "cannot write %s: %s"
                                  % (shown(temporary), exc.strerror))
        finally:
            os.close(fd)
        try:
            os.link(temporary, final)
        except FileExistsError:
            return False
        except OSError as exc:
            raise LedgerError(EXIT_IO, "cannot link %s: %s" % (shown(final), exc.strerror))
        return True
    finally:
        try:
            os.unlink(temporary)
        except OSError as exc:
            warn("could not remove %s (%s); delete it by hand, no command reads it"
                 % (shown(temporary), exc.strerror))


def existing(path, kind, thread):
    """What a failed link found at path, for the repeat path."""
    try:
        return load_published(path, kind, thread)
    except FileNotFoundError:
        raise LedgerError(EXIT_IO, "%s disappeared while it was being read" % shown(path))
    except Damaged as exc:
        raise LedgerError(EXIT_CONFLICT, "%s is damaged (%s); %s" % (shown(path), exc, REPAIR))


# -- threads ---------------------------------------------------------------------

def thread_name(text):
    if not THREAD_RE.fullmatch(text):
        raise LedgerError(EXIT_USAGE, "a thread name is 1 to 64 characters of a-z, 0-9, "
                          "dot, underscore and dash, and starts with a letter or a digit")
    return text


def thread_state(root, name):
    """('open', thread.json's object), or ('missing' | 'unread', the reason)."""
    path = os.path.join(root, name)
    problem = private_problem(path)
    if problem == "it is not there":
        return "missing", "there is no such thread"
    if problem:
        return "unread", problem
    try:
        return "open", load_published(os.path.join(path, THREAD_FILE), "thread", name)
    except FileNotFoundError:
        return "unread", "it has no thread.json; `open` it again to finish it"
    except Damaged as exc:
        return "unread", "its thread.json is damaged (%s)" % exc


def list_root(root):
    """(open threads as (name, object), unread entries as (name, reason),
    leftover regular files). .gitignore is not listed."""
    opened, unread, leftovers = [], [], []
    for entry in sorted(os.listdir(root)):
        if entry == IGNORE_NAME:
            continue
        try:
            info = os.lstat(os.path.join(root, entry))
        except OSError as exc:
            unread.append((entry, "it could not be looked at (%s)" % exc.strerror))
            continue
        if stat.S_ISREG(info.st_mode):
            leftovers.append(entry)
        elif stat.S_ISLNK(info.st_mode):
            unread.append((entry, "it is a symbolic link"))
        elif not stat.S_ISDIR(info.st_mode):
            unread.append((entry, "it is not a directory"))
        elif not THREAD_RE.fullmatch(entry):
            unread.append((entry, "its name is not a thread name"))
        else:
            state, detail = thread_state(root, entry)
            if state == "open":
                opened.append((entry, detail))
            else:
                unread.append((entry, detail))
    return opened, unread, leftovers


def open_thread_path(root, name):
    """The directory of an open thread, or a refusal that lists the open ones."""
    state, detail = thread_state(root, name)
    if state != "open":
        names = [entry for entry, _ in list_root(root)[0]]
        raise LedgerError(EXIT_USAGE, "thread %s is not open: %s. Open threads: %s"
                          % (shown(name), detail, ", ".join(names) or "(none)"))
    return os.path.join(root, name)


def checked_thread_for_write(root, name):
    """An open thread's directory, after the directory written into got the
    same checks as the root: the helper is what sees an ACL."""
    path = open_thread_path(root, name)
    if prepare_dir(path) != path:
        raise LedgerError(EXIT_USAGE, "thread directory %s is not the directory its name says"
                          % shown(path))
    require_private(path, "thread directory")
    # The helper creates what is missing, so a directory that was moved away
    # after the first look is back, empty. Look again before writing into it.
    open_thread_path(root, name)
    return path


class ThreadFiles(object):
    """What one thread directory holds, each file read once."""

    def __init__(self, path, name, record_id=None):
        self.records = {}      # record id -> object, sound and with a sound marker if any
        self.voids = {}        # record id -> marker, for a record in self.records
        self.damaged = []      # (file name, reason)
        self.leftovers = []    # names that are not published files of this ledger
        markers = {}
        broken_markers = set()
        entries = os.listdir(path)
        if record_id is not None:
            wanted = {record_id.casefold() + suffix for suffix in (RECORD_SUFFIX, VOID_SUFFIX)}
            entries = [entry for entry in entries if entry.casefold() in wanted]
        for entry in sorted(entries):
            if entry == THREAD_FILE:
                continue
            # Suffixes are matched without case: a file renamed in case only
            # is then read, found misnamed and reported, not passed over.
            folded = entry.casefold()
            if folded.endswith(RECORD_SUFFIX):
                kind, target = "record", self.records
            elif folded.endswith(VOID_SUFFIX):
                kind, target = "void", markers
            else:
                self.leftovers.append(entry)
                continue
            try:
                obj = load_published(os.path.join(path, entry), kind, name)
            except FileNotFoundError:
                # Listed and then gone: what it said is not known, so the read
                # is incomplete, not clean.
                obj = Damaged("it disappeared while the thread was being read")
            except Damaged as exc:
                obj = exc
            if isinstance(obj, Damaged):
                self.damaged.append((entry, str(obj)))
                if kind == "void":
                    broken_markers.add(entry[:-len(VOID_SUFFIX)].casefold())
                continue
            target[obj["record_id"]] = obj
        # Nobody can say whether a record is void when its marker cannot be
        # read. Names are compared without case: on a case-insensitive volume a
        # marker renamed in case only is still the file its record's name opens.
        for record_id in sorted(self.records):
            if record_id.casefold() in broken_markers:
                del self.records[record_id]
                self.damaged.append((record_id + RECORD_SUFFIX, "its void marker is damaged"))
        for record_id, marker in sorted(markers.items()):
            if record_id in self.records:
                self.voids[record_id] = marker
            elif not self.damage_for(record_id):
                self.leftovers.append(record_id + VOID_SUFFIX)
        self.leftovers.sort()
        self.damaged.sort()

    def damage_for(self, record_id):
        """The damaged files that are this record's, or would be opened as its
        own on a case-insensitive volume."""
        wanted = record_id.casefold()
        found = []
        for file_name, reason in self.damaged:
            for suffix in (RECORD_SUFFIX, VOID_SUFFIX):
                if (file_name.casefold().endswith(suffix)
                        and file_name[:-len(suffix)].casefold() == wanted):
                    found.append((file_name, reason))
        return found

    def damaged_ids(self):
        """One id per record that damage touches, however its files are spelled."""
        ids = set()
        for file_name, _reason in self.damaged:
            for suffix in (RECORD_SUFFIX, VOID_SUFFIX):
                if file_name.casefold().endswith(suffix):
                    ids.add(file_name[:-len(suffix)].casefold())
        return sorted(ids)

    def ordered(self):
        return sorted(self.records.items(),
                      key=lambda item: (item[1]["inputs"]["round"], item[0]))

    def duplicates(self):
        """Ids of records that are not void and share their source with another."""
        by_source = {}
        for record_id, record in self.records.items():
            if record_id in self.voids:
                continue
            source = record["inputs"]["source"]
            by_source.setdefault((source["result_path"], source["result_sha256"]),
                                 []).append(record_id)
        return set(rid for ids in by_source.values() if len(ids) > 1 for rid in ids)


def severity_lists(result):
    """(letter, list or None) per severity. A severity the result does not
    have is None, like one that is null: unknown, not zero."""
    findings = result.get("findings")
    if not isinstance(findings, dict):
        findings = {}
    out = []
    for key, letter in SEVERITIES:
        value = findings.get(key)
        out.append((letter, value if isinstance(value, list) else None))
    return out


def report_damage(thread, files):
    for file_name, reason in files.damaged:
        warn("damaged, not used: %s/%s: %s" % (shown(thread), shown(file_name), reason))


def report_unread(unread):
    for entry, reason in unread:
        warn("not read: %s: %s" % (shown(entry), reason))


# -- commands ------------------------------------------------------------------

def bounded_text(text, what):
    if len(text) > TEXT_MAX:
        raise LedgerError(EXIT_USAGE, "%s is at most %d characters" % (what, TEXT_MAX))
    return text


def cmd_open(args):
    name = thread_name(args.thread)
    title = bounded_text(args.title, "a title")
    root = root_for_write(args, create=True)
    path = os.path.join(root, name)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise LedgerError(EXIT_IO, "cannot create %s: %s" % (shown(path), exc.strerror))
    require_private(path, "thread directory")
    if prepare_dir(path) != path:
        raise LedgerError(EXIT_USAGE, "thread directory %s is not the directory its name says"
                          % shown(path))
    require_private(path, "thread directory")
    obj = sealed({"schema_version": 1, "thread": name, "title": title, "opened_at": now()})
    if publish(path, THREAD_FILE, file_bytes(obj)):
        emit("opened thread %s" % name)
    else:
        old = existing(os.path.join(path, THREAD_FILE), "thread", name)
        emit("thread %s is already open (since %s); nothing changed"
             % (name, shown(old["opened_at"])))
    return 0


def read_summary(path):
    try:
        data = read_bounded(path, nofollow=False)
    except NotRegular:
        raise LedgerError(EXIT_SOURCE, "%s is not a regular file" % shown(path))
    except TooLong:
        raise LedgerError(EXIT_SOURCE, "%s is larger than 1 MiB" % shown(path))
    except OSError as exc:
        raise LedgerError(EXIT_SOURCE, "cannot read %s: %s" % (shown(path), exc.strerror))
    try:
        doc = strict_json(data)
    except (ValueError, RecursionError):
        raise LedgerError(EXIT_SOURCE, "%s does not hold exactly one JSON document; it must "
                          "be the stdout of one `ask-reviewer.sh --summary` call and "
                          "nothing else" % shown(path))
    if not isinstance(doc, dict):
        raise LedgerError(EXIT_SOURCE, "the summary is not a JSON object")
    return doc


def checked_summary(doc):
    """(stem, model, paths, result as given, exit_code) of a summary that
    carries a result, else a refusal that says which rule it broke."""
    def refuse(reason):
        raise LedgerError(EXIT_SOURCE, "the summary cannot be recorded: " + reason)

    if not is_int(doc.get("summary_version")) or doc["summary_version"] != 1:
        refuse("summary_version is not 1")
    if doc.get("result") is None:
        refuse("it carries no result (error: %s)" % shown(json.dumps(doc.get("error"))))
    if "error" not in doc:
        refuse("it has no error member")
    if doc["error"] is not None:
        refuse("its error is set (%s)" % shown(json.dumps(doc["error"])))
    if not isinstance(doc["result"], dict):
        refuse("result is not an object")
    if not is_int(doc.get("exit_code")):
        refuse("exit_code is not an integer")
    model = doc.get("model")
    if not isinstance(model, str) or not model:
        refuse("model is missing or empty")
    paths = doc.get("paths")
    if not isinstance(paths, dict) or not all(
            isinstance(paths.get(key), str) for key in ("log", "final", "result")):
        refuse("paths.log, paths.final and paths.result must be strings")
    base = os.path.basename(paths["result"])
    stem = base[:-len(RESULT_SUFFIX)] if base.endswith(RESULT_SUFFIX) else ""
    if not os.path.isabs(paths["result"]) or not STEM_RE.fullmatch(stem):
        refuse("paths.result is not an absolute path named <stem>.review.json")
    kept = {key: paths[key] for key in ("log", "final", "result")}
    return stem, model, kept, doc["result"], doc["exit_code"]


def files_without_damage(path, name, record_id):
    """The thread's files, or exit 4 when a file of this record, the record
    itself or its void marker, is damaged: a record whose marker cannot be
    read is not a sound record, and nothing is written beside it."""
    files = ThreadFiles(path, name, record_id)
    damage = files.damage_for(record_id)
    if damage:
        raise LedgerError(EXIT_CONFLICT, "%s; %s" % ("; ".join(
            "%s is damaged (%s)" % (shown(os.path.join(path, file_name)), reason)
            for file_name, reason in damage), REPAIR))
    return files


def cmd_record(args):
    name = thread_name(args.thread)
    root = root_for_write(args, create=False)
    path = checked_thread_for_write(root, name)
    stem, model, paths, given, exit_code = checked_summary(read_summary(args.summary))
    result = read_result(given)
    if not is_int(result.get("exit_code")) or result["exit_code"] != exit_code:
        raise LedgerError(EXIT_SOURCE, "the summary cannot be recorded: its exit_code is %s "
                          "and its result's is %s"
                          % (exit_code, shown(json.dumps(result.get("exit_code")))))
    if args.exit_status != exit_code:
        raise LedgerError(
            EXIT_SOURCE,
            "not recorded: the call exited %d and its summary says %d, so the call did "
            "not end the way its summary says" % (args.exit_status, exit_code))
    inputs = {"thread": name, "round": args.round,
              "source": {"run_stem": stem, "result_path": paths["result"],
                         "result_sha256": digest(result)}}
    inputs_sha256 = digest(inputs)
    record_id = stem + "." + short_id(inputs_sha256)
    record = sealed({
        "schema_version": 1, "record_id": record_id, "inputs": inputs,
        "inputs_sha256": inputs_sha256, "exit_status": args.exit_status, "model": model,
        "paths": paths, "result": result, "recorded_at": now()})
    data = file_bytes(record)
    if len(data) > READ_MAX:
        raise LedgerError(EXIT_SOURCE, "not recorded: the record would be %d bytes, over "
                          "the 1 MiB the ledger reads back" % len(data))
    file_path = os.path.join(path, record_id + RECORD_SUFFIX)
    files_without_damage(path, name, record_id)
    created = publish(path, record_id + RECORD_SUFFIX, data)
    if not created:
        old = existing(file_path, "record", name)
        if old["inputs_sha256"] != inputs_sha256:
            raise LedgerError(EXIT_CONFLICT, "%s holds another record whose id is the same; "
                              "nothing was written" % shown(file_path))
    emit(record_id)
    if not created:
        emit("note: this record already existed; nothing changed")
    return 0


def record_id_arg(text):
    if not RECORD_ID_RE.fullmatch(text):
        raise LedgerError(EXIT_USAGE, "a record id is <run stem>.<12 hex digits>")
    return text


def cmd_void(args):
    name = thread_name(args.thread)
    record_id = record_id_arg(args.record)
    reason = bounded_text(args.reason, "a reason")
    if not reason:
        raise LedgerError(EXIT_USAGE, "--reason needs some text")
    root = root_for_write(args, create=False)
    path = checked_thread_for_write(root, name)
    if record_id not in files_without_damage(path, name, record_id).records:
        raise LedgerError(EXIT_USAGE, "thread %s has no record %s" % (name, record_id))
    marker = sealed({"schema_version": 1, "thread": name, "record_id": record_id,
                     "reason": reason, "voided_at": now()})
    if publish(path, record_id + VOID_SUFFIX, file_bytes(marker)):
        emit("voided %s" % record_id)
    else:
        old = existing(os.path.join(path, record_id + VOID_SUFFIX), "void", name)
        emit("%s was already void; the first reason is kept: %s"
             % (record_id, shown(old["reason"])))
    return 0


RECORD_HEADER = ("round", "record", "model", "verdict", "blocker", "major", "minor", "flags")


def cmd_show(args):
    root = root_for_read(args)
    if args.thread is None:
        if args.record is not None:
            raise LedgerError(EXIT_USAGE, "--record needs --thread")
        opened, unread, leftovers = list_root(root)
        emit("thread", "opened", "records", "title")
        for name, obj in opened:
            try:
                count = str(sum(1 for entry in os.listdir(os.path.join(root, name))
                                if entry.casefold().endswith(RECORD_SUFFIX)))
            except OSError as exc:
                count = "?"
                unread.append((name, "it could not be listed (%s)" % exc.strerror))
            emit(name, shown(obj["opened_at"]), count, shown(obj["title"]))
        for entry, reason in unread:
            emit("unread", shown(entry), reason)
        for entry in leftovers:
            emit("leftover", shown(entry))
        report_unread(unread)
        return EXIT_SOURCE if unread else 0
    name = thread_name(args.thread)
    path = open_thread_path(root, name)
    record_id = None if args.record is None else record_id_arg(args.record)
    try:
        files = ThreadFiles(path, name)
    except OSError as exc:
        # An incomplete read, like an unread thread in the scan of them all.
        if record_id is None:
            emit(*RECORD_HEADER)
        report_unread([(name, "it could not be listed (%s)" % exc.strerror)])
        return EXIT_SOURCE
    if record_id is not None:
        damage = files.damage_for(record_id)
        for file_name, reason in damage:
            warn("damaged, not used: %s/%s: %s" % (name, shown(file_name), reason))
        if damage:
            return EXIT_SOURCE
        if record_id not in files.records:
            raise LedgerError(EXIT_USAGE, "thread %s has no record %s" % (name, record_id))
        sys.stdout.write(json.dumps({"record": files.records[record_id],
                                     "void": files.voids.get(record_id)},
                                    indent=2, sort_keys=True) + "\n")
        return 0
    duplicates = files.duplicates()
    emit(*RECORD_HEADER)
    for record_id, record in files.ordered():
        result = record["result"]
        if result.get("status") == "ok":
            verdict = result.get("verdict")
            verdict = verdict if isinstance(verdict, str) else "?"
            counts = ["?" if items is None else str(len(items))
                      for _letter, items in severity_lists(result)]
        else:
            verdict = result["status"]
            counts = ["-", "-", "-"]
        flags = [flag for flag, on in (("void", record_id in files.voids),
                                       ("duplicate-source", record_id in duplicates)) if on]
        emit(str(record["inputs"]["round"]), record_id, shown(record["model"]),
             shown(verdict), counts[0], counts[1], counts[2], ",".join(flags) or "-")
    for file_name, reason in files.damaged:
        emit("damaged", shown(file_name), reason)
    for entry in files.leftovers:
        emit("leftover", shown(entry))
    report_damage(name, files)
    return EXIT_SOURCE if files.damaged else 0


def cmd_recall(args):
    root = root_for_read(args)
    needle = args.text
    unread = []
    if args.thread is not None:
        name = thread_name(args.thread)
        open_thread_path(root, name)
        names = [name]
    else:
        opened, unread, _leftovers = list_root(root)
        names = [name for name, _obj in opened]
    matched = searched = threads = skipped_void = skipped_failed = skipped_damaged = 0
    for name in names:
        try:
            files = ThreadFiles(os.path.join(root, name), name)
        except OSError as exc:
            unread.append((name, "it could not be listed (%s)" % exc.strerror))
            continue
        threads += 1
        duplicates = files.duplicates()
        skipped_damaged += len(files.damaged_ids())
        report_damage(name, files)
        for record_id, record in files.ordered():
            is_void = record_id in files.voids
            if is_void and not args.include_void:
                skipped_void += 1
                continue
            result = record["result"]
            if result.get("status") != "ok":
                skipped_failed += 1
                continue
            searched += 1
            flags = [flag for flag, on in (("void", is_void),
                                           ("duplicate-source", record_id in duplicates)) if on]
            for letter, items in severity_lists(result):
                for position, text in enumerate(items or (), 1):
                    if isinstance(text, str) and needle in text:
                        matched += 1
                        emit(name, str(record["inputs"]["round"]), record_id,
                             shown(record["model"]), "%s%d" % (letter, position),
                             ",".join(flags) or "-", shown(text))
    report_unread(unread)
    emit("searched: findings matched %d, records searched %d, threads searched %d, "
         "skipped void %d, skipped failed attempts %d, skipped damaged %d, "
         "root entries not read %d"
         % (matched, searched, threads, skipped_void, skipped_failed,
            skipped_damaged, len(unread)))
    return EXIT_SOURCE if skipped_damaged or unread else 0


# -- command line -------------------------------------------------------------------

def bounded_int(low, high):
    def parse(text):
        # int() would take "1_0" and " 5 ".
        if not DECIMAL_RE.fullmatch(text) or not low <= int(text) <= high:
            raise argparse.ArgumentTypeError("must be a whole number from %d to %d" % (low, high))
        return int(text)
    return parse


class Parser(argparse.ArgumentParser):
    """argparse echoes what it could not parse, and that is caller text too."""

    def error(self, message):
        # One escaped line, like every other refusal: the message can hold an
        # argument, its newlines included.
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, "%s: error: %s\n" % (self.prog, shown(message)))

    def _print_message(self, message, file=None):
        stream = file or sys.stderr
        if message and stream is not None:
            stream.write(message)


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ledger-dir", metavar="PATH",
                        help="the ledger directory (default: DEV_TRIO_LEDGER_DIR, then "
                             ".dev-trio/ledger in this repository's main worktree)")
    parser = Parser(
        prog="review-ledger.sh",
        description="Keep review runs as private, immutable records, by thread and round.")
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.required = True

    sub = commands.add_parser("open", parents=[common], help="open a thread")
    sub.add_argument("thread")
    sub.add_argument("--title", default="", metavar="TEXT")
    sub.set_defaults(run=cmd_open)

    sub = commands.add_parser(
        "record", parents=[common],
        help="record the stdout of one `ask-reviewer.sh --summary` call")
    sub.add_argument("--thread", required=True, metavar="T")
    sub.add_argument("--round", required=True, type=bounded_int(1, 999), metavar="N")
    sub.add_argument("--summary", required=True, metavar="PATH",
                     help="a file holding that call's stdout and nothing else")
    sub.add_argument("--exit-status", required=True, type=bounded_int(0, 255), metavar="S",
                     help="the exit status of that call, as you saw it")
    sub.set_defaults(run=cmd_record)

    sub = commands.add_parser("void", parents=[common],
                              help="take a record out of recall; show still lists it, "
                                   "flagged void")
    sub.add_argument("--thread", required=True, metavar="T")
    sub.add_argument("--record", required=True, metavar="ID")
    sub.add_argument("--reason", required=True, metavar="TEXT")
    sub.set_defaults(run=cmd_void)

    sub = commands.add_parser("show", parents=[common],
                              help="list threads, one thread's records, or one record")
    sub.add_argument("--thread", metavar="T")
    sub.add_argument("--record", metavar="ID")
    sub.set_defaults(run=cmd_show)

    sub = commands.add_parser(
        "recall", parents=[common],
        help="print every stored finding that contains TEXT (literal, case-sensitive)")
    sub.add_argument("--thread", metavar="T")
    sub.add_argument("--include-void", action="store_true")
    sub.add_argument("text", metavar="TEXT")
    sub.set_defaults(run=cmd_recall)
    return parser


def main(argv=None):
    # Before anything is created: the modes asked for are then the modes
    # given, whatever mask the caller had (the wrappers do the same).
    os.umask(0o077)
    for stream in (sys.stdout, sys.stderr):
        # The same bytes in every locale; a character that cannot be encoded
        # is written as an escape instead of failing the command.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    if sys.stdout is None:
        # Before the arguments are parsed: --help writes to stdout as well.
        warn("stdout is closed, so nothing was done")
        return EXIT_IO
    args = build_parser().parse_args(argv)
    for name in ("title", "reason", "text"):
        value = getattr(args, name, None)
        if isinstance(value, str):
            # The bytes the caller typed, read as UTF-8 whatever the locale.
            # Where Python decoded them as escapes, a query would be compared
            # as escapes and match nothing.
            try:
                setattr(args, name, os.fsencode(value).decode("utf-8", "surrogateescape"))
            except UnicodeError:
                pass
    try:
        code = args.run(args)
    except LedgerError as exc:
        warn(exc.message)
        code = exc.code
    except BrokenPipeError:
        code = EXIT_IO
    except OSError as exc:
        warn("file-system error: %s%s" % (
            exc.strerror or exc,
            ": " + shown(os.fsdecode(exc.filename)) if exc.filename else ""))
        code = EXIT_IO
    try:
        # Output that cannot be written is exit 1 here, not an exception the
        # interpreter reports when it exits.
        sys.stdout.flush()
    except OSError as exc:
        if not isinstance(exc, BrokenPipeError):
            warn("cannot write to stdout: %s" % (exc.strerror or exc))
        # Point stdout at nothing, so the interpreter's own flush at exit has
        # nowhere to fail.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return EXIT_IO
    return code


if __name__ == "__main__":
    sys.exit(main())
