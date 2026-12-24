"""Vendored copies stay in step, checked in one place (#150).

IDENTICAL groups must match byte for byte. KNOWN_DIFF pairs may differ, but
only by the difference recorded here: a one-sided edit changes the digest and
fails. After an intended change to one side of a KNOWN_DIFF pair, print the
new digests with

    python3 tests/test_vendored_copies.py --print-digests

and update KNOWN_DIFF in the same commit, so the review sees the new difference.
An edit made the same way on both sides keeps the digest only where the two
copies agree; the same edit to a line that already differs changes the
recorded difference, so it needs the same digest update.
"""

import difflib
import hashlib
import os
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]

PLUGINS = ("debate-conductor", "dev-trio", "ralph-trio", "spec-trio")

# The first path of each group is the copy to edit; cp it over the others.
IDENTICAL = {
    "namespace.sh": tuple(f"{p}/lib/namespace.sh" for p in ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")),
    "registry.sh": tuple(f"{p}/lib/registry.sh" for p in ("dev-trio", "debate-conductor", "ralph-trio", "spec-trio")),
    # ralph-trio's copy is itself vendored from agent-team-harness core/lib/manifest.sh (#121).
    "manifest.sh": tuple(f"{p}/lib/manifest.sh" for p in ("ralph-trio", "dev-trio", "spec-trio")),
    "stage-result.sh": ("ralph-trio/lib/stage-result.sh", "spec-trio/lib/stage-result.sh"),
    "plugin-deps.sh": ("ralph-trio/lib/plugin-deps.sh", "spec-trio/lib/plugin-deps.sh", "spec-forge/lib/plugin-deps.sh"),
    "model-stage.sh": ("ralph-trio/lib/model-stage.sh", "spec-trio/lib/model-stage.sh"),
    "agent-team-models.sh": ("dev-trio/bin/agent-team-models.sh", "debate-conductor/bin/agent-team-models.sh"),
}

# Compared as links: the target string, not the bytes behind it.
SYMLINKS = {
    "agent-team-models": ("dev-trio/bin/agent-team-models", "debate-conductor/bin/agent-team-models"),
}

# install-pm.py differs between plugins only in the plugin's own name, which
# each copy must name exactly this many times and no other plugin's name at all.
INSTALL_PM_NAME_COUNT = 7
INSTALL_PM = tuple(f"{p}/bin/install-pm.py" for p in ("dev-trio", "ralph-trio", "spec-trio"))


def whole(path, data):
    return data


def plugin_name(plugin):
    """A plugin name not inside a longer word; a following dash is allowed, as
    in the ".dev-trio-policy-" temporary-file prefix."""
    return re.compile(rb"(?<![\w-])" + re.escape(plugin.encode()) + rb"(?!\w)")


def plugin_neutral(path, data):
    """Replace this copy's own plugin name, after checking it names no other."""
    plugin = path.split("/", 1)[0]
    others = [p for p in PLUGINS if p != plugin and plugin_name(p).search(data)]
    if others:
        raise ValueError(f"{path} names another plugin: {', '.join(others)}")
    data, count = plugin_name(plugin).subn(b"<plugin>", data)
    if count != INSTALL_PM_NAME_COUNT:
        raise ValueError(f"{path} names {plugin} {count} times, expected {INSTALL_PM_NAME_COUNT}")
    return data


def function_section(path, data, name):
    """One shell function, with the plugin's names neutralised."""
    plugin = path.split("/", 1)[0]
    prefix = plugin.replace("-", "_") + "_"
    # Bash runs the last definition, so a second one would slip past a guard
    # that reads the first. Count every form: "f()", "f ()", "function f".
    definitions = re.findall(rb"^[ \t]*(?:function[ \t]+" + prefix.encode() + name.encode() + rb"(?![\w-])|"
                             + prefix.encode() + name.encode() + rb"[ \t]*\(\))", data, re.M)
    if len(definitions) > 1:
        raise ValueError(f"{path} defines {prefix}{name} {len(definitions)} times")
    match = re.search(rb"^" + prefix.encode() + name.encode() + rb"\(\) \{\n.*?^\}\n", data, re.M | re.S)
    if match is None:
        raise ValueError(f"{path} has no {prefix}{name} function")
    # The section ends at the first column-0 brace. Another one before the next
    # function means that brace closed something nested, so the cut is wrong.
    rest = data[match.end():]
    following = re.search(rb"^[A-Za-z_][A-Za-z0-9_]*\(\) \{", rest, re.M)
    if re.search(rb"^\}", rest[:following.start() if following else len(rest)], re.M):
        raise ValueError(f"{path}: {prefix}{name} has a column-0 brace before its end")
    return (match.group(0).replace(prefix.encode(), b"<prefix>_")
            .replace(prefix.upper().encode(), b"<PREFIX>_").replace(plugin.encode(), b"<plugin>"))


# The functions the two host.sh files share; the rest of each file is its own.
HOST_SHARED_FUNCTIONS = ("host", "check_cli")


def host_shared_sections(path, data):
    return b"".join(function_section(path, data, name) for name in HOST_SHARED_FUNCTIONS)


# The log-directory checks debate-conductor copied from dev-trio (#373): the
# text from _<prefix>_dir_mode_owner through <prefix>_prepare_log_dir, which the
# two host.sh files must hold the same once the plugin's names are replaced.
LOG_DIR_COPIES = ("dev-trio/lib/host.sh", "debate-conductor/lib/host.sh")
# What counts as a definition: a name at line start followed by "()" or " ()",
# or "function name". Bash runs the last definition of a name, so the section
# is refused when any function it defines is defined again anywhere in the file.
DEFINITION = rb"^[ \t]*(?:function[ \t]+(%s)(?![\w-])|(%s)[ \t]*\(\))"


def log_dir_section(path, data):
    """The copied log-directory section, with the plugin's names neutralised."""
    plugin = path.split("/", 1)[0]
    prefix = plugin.replace("-", "_").encode()
    first = re.search(rb"^_" + prefix + rb"_dir_mode_owner\(\) \{\n", data, re.M)
    last = re.search(rb"^" + prefix + rb"_prepare_log_dir\(\) \{\n.*?^\}\n", data, re.M | re.S)
    if first is None or last is None:
        raise ValueError(f"{path} has no {prefix.decode()} log-directory section")
    if last.start() < first.start():
        raise ValueError(f"{path}: the log-directory section ends before it starts")
    # The last function ends at the first column-0 brace. Another one before
    # the next function means that brace closed something nested, so the cut
    # left the rest of the function out.
    rest = data[last.end():]
    following = re.search(rb"^[A-Za-z_][A-Za-z0-9_]*[ \t]*\(\)[ \t]*\{|^function[ \t]", rest, re.M)
    if re.search(rb"^\}", rest[:following.start() if following else len(rest)], re.M):
        raise ValueError(f"{path}: {prefix.decode()}_prepare_log_dir has a column-0 brace before its end")
    section = data[first.start():last.end()]
    name = rb"_?" + prefix + rb"_\w+"
    defined = [a or b for a, b in re.findall(DEFINITION % (name, name), section, re.M)]
    # Every function of the section ends at its own column-0 brace, and no
    # other line of it is one.
    if len(re.findall(rb"^\}", section, re.M)) != len(defined):
        raise ValueError(f"{path}: the log-directory section has a column-0 brace outside its functions")
    for each in defined:
        pattern = DEFINITION % (re.escape(each), re.escape(each))
        count = len(re.findall(pattern, data, re.M))
        if count != 1:
            raise ValueError(f"{path} defines {each.decode()} {count} times")
    return (section.replace(prefix, b"<prefix>").replace(prefix.upper(), b"<PREFIX>")
            .replace(plugin.encode(), b"<plugin>"))


# name: (path_a, path_b, normalise, sha256 of diff_lines(normalised a, normalised b))
KNOWN_DIFF = {
    # spec-trio's copy adds a header and its own workspace overrides; see its header.
    "common.sh": (
        "ralph-trio/lib/common.sh", "spec-trio/lib/common.sh", whole,
        "90686e672085a39f270838d1e996bd97b50d8a0ea939ab135eaadc29e91cb82f",
    ),
    "roles/reviewer.md": (
        "dev-trio/lib/roles/reviewer.md", "spec-trio/lib/roles/reviewer.md", whole,
        "72da0033193939bcafb460febb496799d3919e610a8b381d02fb43fae36d6b2d",
    ),
    # Debate adds the agy host and a separate GEMINI.md policy target.
    "install-pm.py": (
        "dev-trio/bin/install-pm.py", "debate-conductor/bin/install-pm.py", plugin_neutral,
        "d7b81a2a801792a2a0adecccc5ca651b68f53e1cab0e7d2b6b9cf0cddad4b9e8",
    ),
    # Only HOST_SHARED_FUNCTIONS were written once and pasted into both host.sh
    # files: *_host, and the *_check_cli login preflight (#127, #155).
    # Debate also accepts agy, gives its Claude-role failures native guidance, and
    # takes an already-resolved command value as a second argument (#353).
    "host.sh shared functions": (
        "dev-trio/lib/host.sh", "debate-conductor/lib/host.sh", host_shared_sections,
        "49d7af7abc1f94ce7fb123f235ae2aca2d64459d0b0cdfd89e5e1b113b0315fe",
    ),
}


def diff_lines(a, b):
    """The changed lines of two byte strings, each with its line ending.

    No context and no line numbers: an edit made the same way on both sides to
    lines they share keeps the digest, and so does moving a difference without
    changing it. An edit to a line that differs changes the digest, even when
    it is made on both sides.
    Every changed byte counts, including a line ending or a missing final newline.
    """
    lines = []
    matcher = difflib.SequenceMatcher(None, a.splitlines(keepends=True), b.splitlines(keepends=True),
                                      autojunk=False)
    a_lines, b_lines = matcher.a, matcher.b
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        lines.append(b"@\n")
        lines.extend(b"-" + line for line in a_lines[i1:i2])
        lines.extend(b"+" + line for line in b_lines[j1:j2])
    return lines


def digest(a, b):
    return hashlib.sha256(b"".join(diff_lines(a, b))).hexdigest()


def read(path):
    return (ROOT / path).read_bytes()


def identical_failure(paths, contents):
    """None, or a message naming the copies that differ from the first."""
    first = contents[0]
    stray = [path for path, data in zip(paths[1:], contents[1:]) if data != first]
    if not stray:
        return None
    return (f"{', '.join(stray)} differ from {paths[0]}; the copies of this file are: "
            f"{', '.join(paths)}. Edit {paths[0]} and copy it over the others.")


def known_digest(name):
    path_a, path_b, normalise, _ = KNOWN_DIFF[name]
    return digest(normalise(path_a, read(path_a)), normalise(path_b, read(path_b)))


class VendoredCopyTests(unittest.TestCase):
    def test_identical_groups(self):
        for name, paths in IDENTICAL.items():
            with self.subTest(group=name):
                message = identical_failure(paths, [read(p) for p in paths])
                self.assertIsNone(message, message)

    def test_symlink_groups(self):
        for name, paths in SYMLINKS.items():
            with self.subTest(group=name):
                for path in paths:
                    self.assertTrue((ROOT / path).is_symlink(),
                                    f"{path} must stay a symlink, like the other copies: {', '.join(paths)}")
                message = identical_failure(paths, [os.readlink(ROOT / p) for p in paths])
                self.assertIsNone(message, message)

    def test_install_pm_differs_only_in_plugin_name(self):
        copies = INSTALL_PM + (KNOWN_DIFF["install-pm.py"][1],)
        neutral = {}
        for path in copies:
            with self.subTest(copy=path):
                try:
                    neutral[path] = plugin_neutral(path, read(path))
                except ValueError as exc:
                    self.fail(f"{exc}; the copies of install-pm.py are: {', '.join(copies)}")
        if len(neutral) == len(copies):
            message = identical_failure(INSTALL_PM, [neutral[p] for p in INSTALL_PM])
            self.assertIsNone(message, message)

    def test_log_directory_checks_are_one_copy(self):
        sections = []
        for path in LOG_DIR_COPIES:
            try:
                sections.append(log_dir_section(path, read(path)))
            except ValueError as exc:
                self.fail(f"{exc}; the copies are: {', '.join(LOG_DIR_COPIES)}")
        a, b = sections
        self.assertEqual(
            a, b,
            f"the log-directory checks in {LOG_DIR_COPIES[1]} no longer match {LOG_DIR_COPIES[0]}; "
            "edit dev-trio's and copy the section over, changing only the names. Difference:\n"
            + b"".join(diff_lines(a, b)).decode("utf-8", "backslashreplace"))

    def test_team_log_directory_is_one_copy(self):
        a, b = (function_section(path, read(path), "prepare_team_log_dir") for path in LOG_DIR_COPIES)
        self.assertEqual(a, b, b"".join(diff_lines(a, b)).decode("utf-8", "backslashreplace"))

    def test_known_differences(self):
        for name, (path_a, path_b, normalise, expected) in KNOWN_DIFF.items():
            with self.subTest(pair=name):
                try:
                    a, b = normalise(path_a, read(path_a)), normalise(path_b, read(path_b))
                except ValueError as exc:
                    self.fail(f"{exc}; the pair ({name}) is {path_a} and {path_b}")
                self.assertEqual(
                    digest(a, b), expected,
                    f"{path_a} and {path_b} ({name}) no longer differ only as recorded; "
                    "if one side changed on purpose, make the same change to the other, "
                    "or record the new difference (see this file's docstring). "
                    "Current difference:\n" + b"".join(diff_lines(a, b)).decode("utf-8", "backslashreplace"),
                )


class CheckerTests(unittest.TestCase):
    """The checks catch what they are for, shown on fixed in-memory fixtures."""

    A = b"#!/usr/bin/env bash\nshared one\nonly in a\nshared two\n"
    B = b"#!/usr/bin/env bash\nshared one\nshared two\nonly in b\n"

    def test_one_changed_copy_is_named_with_all_copies(self):
        paths = ("x/lib/f.sh", "y/lib/f.sh", "z/lib/f.sh")
        message = identical_failure(paths, [b"same\n", b"same\n", b"same\n\n"])
        self.assertIsNotNone(message)
        self.assertIn("z/lib/f.sh differ from x/lib/f.sh", message)
        for path in paths:
            self.assertIn(path, message)
        self.assertIsNone(identical_failure(paths, [b"same\n"] * 3))

    def test_one_sided_edits_change_the_digest(self):
        base = digest(self.A, self.B)
        for a, b in (
            (self.A.replace(b"shared one", b"shared one edited"), self.B),
            (self.A, self.B.replace(b"shared two", b"shared two edited")),
            (b"--newflag\n" + self.A, self.B),  # a changed line that starts with "--"
            (self.A, self.B + b"@@ -1 +1 @@\n"),
            (self.A, self.B[:-1]),  # final newline removed on one side
            (self.A.replace(b"\n", b"\r\n"), self.B),  # line endings changed on one side
            (self.A.replace(b"only in a", b"only in a, edited"), self.B),
        ):
            with self.subTest(a=a[:30], b=b[-30:]):
                self.assertNotEqual(digest(a, b), base)

    def test_same_edit_on_both_sides_keeps_the_digest(self):
        base = digest(self.A, self.B)
        self.assertEqual(digest(b"# new first line\n" + self.A, b"# new first line\n" + self.B), base)
        self.assertEqual(digest(self.A.replace(b"shared one", b"shared 1"),
                                self.B.replace(b"shared one", b"shared 1")), base)

    def test_install_pm_rejects_a_renamed_identifier(self):
        path = "dev-trio/bin/install-pm.py"
        good = b"x = 'dev-trio'\n" * INSTALL_PM_NAME_COUNT
        self.assertEqual(plugin_neutral(path, good), b"x = '<plugin>'\n" * INSTALL_PM_NAME_COUNT)
        with self.assertRaisesRegex(ValueError, "names another plugin: spec-trio"):
            plugin_neutral(path, good.replace(b"dev-trio", b"spec-trio", 1))
        with self.assertRaisesRegex(ValueError, "6 times, expected 7"):
            plugin_neutral(path, good.replace(b"dev-trio", b"policy", 1))
        # A longer token that contains a plugin name is neither the plugin nor another one.
        self.assertEqual(plugin_neutral(path, good + b"nonspec-trio-token dev-trios\n"),
                         b"x = '<plugin>'\n" * INSTALL_PM_NAME_COUNT + b"nonspec-trio-token dev-trios\n")

    def test_function_section_is_the_function_only(self):
        path = "dev-trio/lib/host.sh"
        data = (b"dev_trio_host() {\n  :\n}\n\ndev_trio_check_cli() {\n  local model=dev-trio\n"
                b"  dev_trio_host\n}\n\ndev_trio_next() {\n  :\n}\n")
        self.assertEqual(function_section(path, data, "check_cli"),
                         b"<prefix>_check_cli() {\n  local model=<plugin>\n  <prefix>_host\n}\n")
        self.assertEqual(function_section(path, b"dev_trio_host() {\n  echo ${DEV_TRIO_PM_HOST:-claude}\n}\n", "host"),
                         b"<prefix>_host() {\n  echo ${<PREFIX>_PM_HOST:-claude}\n}\n")
        nested = data.replace(b"  dev_trio_host\n}\n", b"  inner() {\n  :\n}\n  echo after\n}\n", 1)
        with self.assertRaisesRegex(ValueError, "column-0 brace before its end"):
            function_section(path, nested, "check_cli")
        with self.assertRaisesRegex(ValueError, "no dev_trio_check_cli"):
            function_section(path, b"dev_trio_host() {\n}\n", "check_cli")
        for second in (b"dev_trio_check_cli() { :; }\n", b"  dev_trio_check_cli () { :; }\n",
                       b"function dev_trio_check_cli { :; }\n"):
            with self.subTest(second=second):
                with self.assertRaisesRegex(ValueError, "defines dev_trio_check_cli 2 times"):
                    function_section(path, data + second, "check_cli")
        # A longer name that starts with the guarded one is a different function.
        self.assertEqual(function_section(path, data + b"function dev_trio_check_cli_extra { :; }\n", "check_cli"),
                         function_section(path, data, "check_cli"))

    def test_log_dir_section_is_the_section_only(self):
        path = "dev-trio/lib/host.sh"
        data = (b"dev_trio_host() {\n  :\n}\n\n"
                b"_dev_trio_dir_mode_owner() {\n  echo $_DEV_TRIO_OS dev-trio\n}\n\n# note\n"
                b"dev_trio_prepare_log_dir() {\n  _dev_trio_dir_mode_owner\n}\n\ndev_trio_next() {\n  :\n}\n")
        self.assertEqual(log_dir_section(path, data),
                         b"_<prefix>_dir_mode_owner() {\n  echo $_<PREFIX>_OS <plugin>\n}\n\n# note\n"
                         b"<prefix>_prepare_log_dir() {\n  _<prefix>_dir_mode_owner\n}\n")
        # A later definition of a helper the section defines overrides it.
        for second in (b"_dev_trio_dir_mode_owner() { :; }\n", b"  _dev_trio_dir_mode_owner () { :; }\n",
                       b"function _dev_trio_dir_mode_owner { :; }\n"):
            with self.subTest(second=second):
                with self.assertRaisesRegex(ValueError, "defines _dev_trio_dir_mode_owner 2 times"):
                    log_dir_section(path, data + second)
        # A longer name that starts with a helper's is a different function.
        self.assertEqual(log_dir_section(path, data + b"_dev_trio_dir_mode_owner_extra() { :; }\n"),
                         log_dir_section(path, data))
        with self.assertRaisesRegex(ValueError, "no dev_trio log-directory section"):
            log_dir_section(path, data.replace(b"dev_trio_prepare_log_dir() {", b"dev_trio_prepare() {"))
        with self.assertRaisesRegex(ValueError, "ends before it starts"):
            log_dir_section(path, data.replace(b"_dev_trio_dir_mode_owner() {\n  echo", b"_x() {\n  echo")
                            + b"_dev_trio_dir_mode_owner() {\n  :\n}\n")
        nested = data.replace(b"  echo $_DEV_TRIO_OS dev-trio\n}\n", b"  echo $_DEV_TRIO_OS dev-trio\n}\n}\n", 1)
        with self.assertRaisesRegex(ValueError, "column-0 brace outside its functions"):
            log_dir_section(path, nested)
        # A column-0 brace inside the last function would end the cut early and
        # leave the rest of its body out of the comparison.
        cut = data.replace(b"dev_trio_prepare_log_dir() {\n  _dev_trio_dir_mode_owner\n}\n",
                           b"dev_trio_prepare_log_dir() {\n  inner() {\n  :\n}\n  echo after\n}\n")
        with self.assertRaisesRegex(ValueError, "prepare_log_dir has a column-0 brace before its end"):
            log_dir_section(path, cut)
        # The other copy's names are neutralised the same way.
        debate = (data.replace(b"dev_trio", b"debate_conductor").replace(b"DEV_TRIO", b"DEBATE_CONDUCTOR")
                  .replace(b"dev-trio", b"debate-conductor"))
        self.assertEqual(log_dir_section("debate-conductor/lib/host.sh", debate), log_dir_section(path, data))
        # A one-sided edit inside the section is a difference.
        self.assertNotEqual(log_dir_section(path, data.replace(b"echo $_DEV", b"echo  $_DEV")),
                            log_dir_section(path, data))

    def test_same_edit_to_a_differing_line_changes_the_digest(self):
        # Documented: the recorded difference itself changed, so the digest is updated.
        a, b = b"x\nerror: a not found\n", b"x\nerror: b not found (spec)\n"
        self.assertNotEqual(digest(a.replace(b"not found", b"missing"), b.replace(b"not found", b"missing")),
                            digest(a, b))

if __name__ == "__main__":
    if sys.argv[1:] == ["--print-digests"]:
        for name in KNOWN_DIFF:
            print(f"{name}: {known_digest(name)}")
    else:
        unittest.main()
