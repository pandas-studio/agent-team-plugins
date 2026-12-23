"""Shipped skills must be loadable by their host's YAML parser."""
import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SKILLS = sorted(ROOT.glob("*/*-skills/*/SKILL.md"))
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
    "claude": (
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct-setup'",
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' ",
    ),
    "agy": (
        "'<plugin-root>/bin/langgraph-conduct-setup'",
        "'<plugin-root>/bin/langgraph-conduct' ",
    ),
}
# The only frontmatter keys allowed to differ between the two copies.
# Both copies are user-invoked only; interactive Antigravity still reaches /conduct.
CONDUCT_FLAG = {"claude": True, "agy": True}
CONDUCT_HOST_FRONTMATTER = {
    "claude": {
        "allowed-tools": "Bash('${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct':*) "
        "Bash('${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct-setup') Read"
    },
    "agy": {},
}


def _manifest_skill(host_dir):
    # Named by every manifest: both hosts also read a default skills/ directory.
    manifest = json.loads((RUNTIME / host_dir / "plugin.json").read_text())
    return (RUNTIME / manifest["skills"] / "conduct" / "SKILL.md").resolve()


def _split(skill):
    _, front, body = re.split(r"(?m)^---$", skill.read_text(), maxsplit=2)
    return yaml.safe_load(front), body


# Every fenced block in the Claude copy, verbatim; the Antigravity copy is the
# same text with its executable prefix. Changing a documented command means
# changing this list on purpose. No shell parsing: any extra fence, in any
# spelling or container, changes the fence lines and fails.
CONDUCT_CLAUDE_BLOCKS = [
    "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct-setup'",
    (
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' run \\\n"
        "  --project-id='demo' --workspace='.' --spec='SPEC.md' \\\n"
        "  --task='implement the first vertical slice' \\\n"
        "  --test-command='pytest -q' \\\n"
        "  --allow-path='src' --allow-path='tests' \\\n"
        "  --exclude-path='.reviewer-cache'"
    ),
    (
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' status  --thread-id='<id>'\n"
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' resume  --thread-id='<id>'   # continue after a crash\n"
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' approve --thread-id='<id>' --decision=approve \\\n"
        "  --reviewed-digest='<reviewed_change_sha256 from status>'\n"
        "'${CLAUDE_PLUGIN_ROOT}/bin/langgraph-conduct' approve --thread-id='<id>' --decision=reject"
    ),
]


def _expected_blocks(host):
    if host == "claude":
        return CONDUCT_CLAUDE_BLOCKS
    (setup, run), (agy_setup, agy_run) = CONDUCT_EXECUTABLES["claude"], CONDUCT_EXECUTABLES["agy"]
    blocks = []
    for block in CONDUCT_CLAUDE_BLOCKS:
        block = re.sub(rf"(?m)^{re.escape(setup)}$", agy_setup, block)
        blocks.append(re.sub(rf"(?m)^{re.escape(run)}", agy_run, block))
    return blocks


def _fenced_blocks(text):
    """Return the text between fence lines, refusing any fence-like line that is
    not a bare ```bash opener or ``` closer at the start of a line."""
    lines = text.splitlines()
    marks = [i for i, line in enumerate(lines) if "```" in line or "~~~" in line]
    assert [lines[i] for i in marks] == ["```bash", "```"] * (len(marks) // 2), [lines[i] for i in marks]
    assert len(marks) % 2 == 0, marks
    return ["\n".join(lines[a + 1 : b]) for a, b in zip(marks[::2], marks[1::2])]


def test_conduct_manifests_load_one_copy_each():
    claude = _manifest_skill(".claude-plugin")
    agy = _manifest_skill(".antigravity-plugin")
    assert claude == (RUNTIME / "claude-skills/conduct/SKILL.md").resolve()
    assert agy == (RUNTIME / "agy-skills/conduct/SKILL.md").resolve()
    assert claude != agy and claude.is_file() and agy.is_file()
    assert not (RUNTIME / "skills").exists()  # agy would load it beside agy-skills/


def _documented_argv():
    """The arguments of every runtime command in the skills' code blocks."""
    for block in CONDUCT_CLAUDE_BLOCKS[1:]:
        for command in block.replace("\\\n", " ").splitlines():
            yield shlex.split(command, comments=True)[1:]


# Every other option takes text or a path the user chooses.
CONSTRAINED = {"--decision"}


def test_documented_values_reach_the_parser_when_they_start_with_a_dash():
    from agent_team_graph.cli import build_parser

    commands = list(_documented_argv())
    assert [argv[0] for argv in commands] == ["run", "status", "resume", "approve", "approve"]
    for argv in commands:
        build_parser().parse_args(argv)
        options = [arg.partition("=") for arg in argv[1:]]
        assert all(name.startswith("--") and equals for name, equals, _ in options), argv
        free = [index for index, (name, _, _) in enumerate(options) if name not in CONSTRAINED]
        for index in free:
            name = options[index][0]
            for value in ("-x", "--help", "- a b"):
                changed = [*argv[1:]]
                changed[index] = f"{name}={value}"
                got = getattr(build_parser().parse_args([argv[0], *changed]),
                              name[2:].replace("-", "_"))
                assert value in [str(item) for item in (got if isinstance(got, list) else [got])]


@pytest.mark.parametrize("host", ["claude", "agy"])
def test_conduct_commands_are_exactly_the_documented_wrapper_calls(host):
    skill = _manifest_skill(".claude-plugin" if host == "claude" else ".antigravity-plugin")
    text = skill.read_text()
    # Claude Code replaces the braced token at load; Antigravity does not.
    assert ("CLAUDE_PLUGIN_ROOT" in text) is (host == "claude")
    assert _fenced_blocks(text) == _expected_blocks(host)
    # Approval is the user's: the skill must show what is approved, then wait.
    stop = text[text.index("**Stop before `approve` and ask the user.**"):].split("\n\n")[0]
    for part in ("reviewed_change_sha256", "excluded_paths_not_attested", "is not an approval"):
        assert part in stop, part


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
