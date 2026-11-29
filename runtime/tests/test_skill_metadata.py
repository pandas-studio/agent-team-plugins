"""Shipped skills must be loadable by their host's YAML parser."""
import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted(
    [*ROOT.glob("*/*-skills/*/SKILL.md"), *ROOT.glob("runtime/skills/*/SKILL.md")]
)
DEBATE = ROOT / "debate-conductor"


def skill_id(skill):
    return str(skill.relative_to(ROOT))


def test_skills_are_discoverable():
    assert SKILLS, f"No shipped skills found under {ROOT}"
    plugins = {skill.relative_to(ROOT).parts[0] for skill in SKILLS}
    for plugin in ("debate-conductor", "dev-trio", "eval-trio", "ralph-trio", "spec-trio", "runtime"):
        assert plugin in plugins, plugin
    for host in ("claude", "codex", "agy"):
        assert any(
            skill.parent.parent == DEBATE / f"{host}-skills" for skill in SKILLS
        ), host


@pytest.mark.parametrize("skill", SKILLS, ids=skill_id)
def test_skill_frontmatter(skill):
    sections = re.split(r"(?m)^---$", skill.read_text(), maxsplit=2)
    assert len(sections) == 3 and not sections[0].strip(), skill
    metadata = yaml.safe_load(sections[1])
    assert isinstance(metadata, dict), skill
    assert isinstance(metadata.get("description"), str) and metadata["description"].strip()
    for field in ("argument-hint", "allowed-tools"):
        if field in metadata:
            assert isinstance(metadata[field], str), (skill, field)
    if skill.parent.parent.name in ("codex-skills", "agy-skills"):
        assert metadata["name"] == skill.parent.name


RUNTIME = ROOT / "runtime"
ROOT_PARAGRAPH = re.compile(
    r"The runtime is this plugin's own `uv` project\..*?(?= The runtime never calls)", re.DOTALL
)
CONDUCT_EXECUTABLES = {
    "claude": ("langgraph-conduct-setup", "langgraph-conduct "),
    "agy": (
        "'<plugin-root>/bin/langgraph-conduct-setup'",
        "'<plugin-root>/bin/langgraph-conduct' ",
    ),
}
# The only frontmatter keys allowed to differ between the two copies.
# Both copies are user-invoked only; interactive Antigravity still reaches /conduct.
CONDUCT_FLAG = {"claude": True, "agy": True}
CONDUCT_HOST_FRONTMATTER = {
    "claude": {"allowed-tools": "Bash(langgraph-conduct:*) Bash(langgraph-conduct-setup) Read"},
    "agy": {},
}


def _manifest_skill(host_dir):
    manifest = json.loads((RUNTIME / host_dir / "plugin.json").read_text())
    skills = manifest.get("skills") or "./skills/"
    return (RUNTIME / skills / "conduct" / "SKILL.md").resolve()


def _split(skill):
    _, front, body = re.split(r"(?m)^---$", skill.read_text(), maxsplit=2)
    return yaml.safe_load(front), body


FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
SHELL_OPERATORS = set("();<>|&")


def _commands(body):
    """The logical command lines of a skill body's fenced blocks.

    Only the two fence spellings the skills use are accepted, so a block written
    any other way (``~~~``, a longer fence, an indented or trailing-space opener)
    fails here instead of being skipped. Each command is split with shlex, so
    quoted argument text is data and an unquoted operator is its own token.
    """
    commands, block, pending = [], None, ""
    for line in body.splitlines():
        if FENCE.match(line):
            if block is None:
                assert line == "```bash", f"unsupported fence opener: {line!r}"
                block = []
            else:
                assert line == "```", f"unsupported fence closer: {line!r}"
                assert not pending, f"continuation left open: {pending!r}"
                commands.extend(block)
                block = None
            continue
        if block is None:
            continue
        pending += line
        if pending.endswith("\\"):
            pending = pending[:-1]
            continue
        block.append(pending)
        pending = ""
    assert block is None, "unclosed fence"
    return commands


def _tokens(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def test_conduct_manifests_load_one_copy_each():
    claude = _manifest_skill(".claude-plugin")
    agy = _manifest_skill(".antigravity-plugin")
    assert claude == (RUNTIME / "skills/conduct/SKILL.md").resolve()
    assert agy == (RUNTIME / "agy-skills/conduct/SKILL.md").resolve()
    assert claude != agy and claude.is_file() and agy.is_file()


@pytest.mark.parametrize("host", ["claude", "agy"])
def test_conduct_commands_use_the_wrappers(host):
    skill = _manifest_skill(".claude-plugin" if host == "claude" else ".antigravity-plugin")
    text = skill.read_text()
    assert "CLAUDE_PLUGIN_ROOT" not in text
    commands = _commands(_split(skill)[1])
    assert len(commands) == 6, (host, commands)
    for command in commands:
        _assert_wrapper_call(host, command)


def _assert_wrapper_call(host, command):
    setup, run = (shlex.split(form)[0] for form in CONDUCT_EXECUTABLES[host])
    tokens = _tokens(command)
    assert tokens and tokens[0] in (setup, run), (host, command)
    assert tokens[0] != setup or len(tokens) == 1, (host, command)
    assert not any(set(token) <= SHELL_OPERATORS for token in tokens), (host, command)


@pytest.mark.parametrize(
    "body",
    [
        "~~~bash\nuv sync\n~~~\n",
        "```bash \nuv sync\n```\n",
        "  ```bash\nuv sync\n```\n",
        "````bash\nuv sync\n````\n",
        "```bash\nlanggraph-conduct run \\\n```\n",
    ],
    ids=["tilde", "trailing-space", "indented", "long-fence", "open-continuation"],
)
def test_conduct_command_scan_refuses_fences_it_cannot_read(body):
    with pytest.raises(AssertionError):
        _commands(body)


@pytest.mark.parametrize(
    "command",
    [
        "langgraph-conduct status --thread-id x; 'uv' run x",
        "langgraph-conduct status --thread-id x && uv run x",
        "langgraph-conduct status --thread-id x | uv run x",
        "uv run --project . agent-team-graph status",
        "langgraph-conduct-setup --extra dev",
    ],
)
def test_conduct_command_check_refuses_anything_but_one_wrapper_call(command):
    with pytest.raises(AssertionError):
        _assert_wrapper_call("claude", command)


def test_conduct_command_check_keeps_quoted_text_as_data():
    _assert_wrapper_call("claude", "langgraph-conduct run --task 'install uv first; then | test'")
    _assert_wrapper_call("agy", "'<plugin-root>/bin/langgraph-conduct' status --thread-id 'a b'")


def test_conduct_copies_differ_only_where_the_host_does():
    parsed = {}
    for host, manifest in (("claude", ".claude-plugin"), ("agy", ".antigravity-plugin")):
        front, body = _split(_manifest_skill(manifest))
        assert front.get("disable-model-invocation") is CONDUCT_FLAG[host], host
        for key, value in CONDUCT_HOST_FRONTMATTER[host].items():
            assert front.pop(key) == value, (host, key)
        assert len(ROOT_PARAGRAPH.findall(body)) == 1, host
        body = ROOT_PARAGRAPH.sub("<root paragraph>", body)
        setup, run = CONDUCT_EXECUTABLES[host]
        body = re.sub(rf"(?m)^{re.escape(setup)}$", "<setup>", body)
        body = re.sub(rf"(?m)^{re.escape(run)}", "<run> ", body)
        parsed[host] = (front, body)
    assert parsed["claude"] == parsed["agy"]
