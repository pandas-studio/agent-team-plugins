"""The bin/ wrappers find the plugin root from their own location."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parents[1] / "bin"
STUB = """#!/bin/sh
{ printf 'cwd=%s\\0' "$PWD"; for a in "$@"; do printf '%s\\0' "$a"; done; } > "$UV_RECORD"
"""
NAMES = ["plain", "it's $(touch RAN) `touch RAN` a b", "trailing\n"]


def _plugin(tmp_path, name):
    root = tmp_path / name
    (root / "bin").mkdir(parents=True)
    for script in ("langgraph-conduct", "langgraph-conduct-setup"):
        shutil.copy2(BIN / script, root / "bin" / script)
    return root


def _env(tmp_path, **extra):
    stubbin = tmp_path / "stubbin"
    stubbin.mkdir(exist_ok=True)
    (stubbin / "uv").write_text(STUB)
    (stubbin / "uv").chmod(0o755)
    env = dict(os.environ, PATH=f"{stubbin}:/usr/bin:/bin", UV_RECORD=str(tmp_path / "uv.rec"))
    env.update(extra)
    return env


def _record(tmp_path):
    fields = (tmp_path / "uv.rec").read_bytes().decode().split("\0")[:-1]
    return fields[0].removeprefix("cwd="), fields[1:]


@pytest.mark.parametrize("name", NAMES, ids=["plain", "hostile", "trailing-newline"])
@pytest.mark.parametrize("bash", ["/bin/bash", None], ids=["bash-3.2", "shebang"])
def test_run_passes_the_physical_root_and_keeps_the_cwd(tmp_path, name, bash):
    root = _plugin(tmp_path, name)
    work = tmp_path / "work"
    work.mkdir()
    script = str(root / "bin" / "langgraph-conduct")
    argv = [bash, script] if bash else [script]
    done = subprocess.run(
        [*argv, "status", "--thread-id", "a b'c"],
        cwd=work, env=_env(tmp_path, CDPATH=str(tmp_path)), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == b"" and done.stderr == b""
    cwd, args = _record(tmp_path)
    assert cwd == str(work.resolve())
    assert args == ["run", "--project", str(root.resolve()), "agent-team-graph", "status", "--thread-id", "a b'c"]
    assert not list(tmp_path.rglob("RAN"))


def test_run_from_a_relative_path_with_cdpath(tmp_path):
    root = _plugin(tmp_path, "it's a b")
    (tmp_path / "decoy" / "bin").mkdir(parents=True)
    done = subprocess.run(
        ["/bin/bash", "bin/langgraph-conduct", "status"],
        cwd=root, env=_env(tmp_path, CDPATH=str(tmp_path / "decoy")), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _record(tmp_path) == (str(root.resolve()), ["run", "--project", str(root.resolve()), "agent-team-graph", "status"])


def test_run_through_a_symlinked_plugin_directory_uses_the_target(tmp_path):
    root = _plugin(tmp_path, "real")
    (tmp_path / "link").symlink_to(root)
    done = subprocess.run(
        [str(tmp_path / "link" / "bin" / "langgraph-conduct")],
        cwd=tmp_path, env=_env(tmp_path), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _record(tmp_path)[1][:3] == ["run", "--project", str(root.resolve())]


def test_run_from_zsh_keeps_each_argument(tmp_path):
    zsh = shutil.which("zsh")
    if zsh is None:
        pytest.skip("zsh not installed")
    root = _plugin(tmp_path, "it's $(touch RAN)")
    done = subprocess.run(
        [zsh, "-f", "-c", '"$0" status --task "$1"', str(root / "bin" / "langgraph-conduct"), "x $HOME `y`"],
        cwd=tmp_path, env=_env(tmp_path), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _record(tmp_path)[1][3:] == ["agent-team-graph", "status", "--task", "x $HOME `y`"]
    assert not list(tmp_path.rglob("RAN"))


@pytest.mark.parametrize("name", NAMES, ids=["plain", "hostile", "trailing-newline"])
def test_setup_syncs_the_root_from_its_lockfile(tmp_path, name):
    root = _plugin(tmp_path, name)
    done = subprocess.run(
        ["/bin/bash", str(root / "bin" / "langgraph-conduct-setup")],
        cwd=tmp_path, env=_env(tmp_path), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _record(tmp_path)[1] == ["sync", "--project", str(root.resolve()), "--frozen", "--python", "3.12"]


def test_setup_refuses_arguments(tmp_path):
    root = _plugin(tmp_path, "plain")
    done = subprocess.run(
        ["/bin/bash", str(root / "bin" / "langgraph-conduct-setup"), "--extra", "dev"],
        cwd=tmp_path, env=_env(tmp_path), capture_output=True, check=False,
    )
    assert done.returncode == 2
    assert done.stderr == b"usage: langgraph-conduct-setup\n"
    assert not (tmp_path / "uv.rec").exists()


@pytest.mark.parametrize("script", ["langgraph-conduct", "langgraph-conduct-setup"])
@pytest.mark.parametrize("target", ["absolute", "relative", "chain"])
def test_a_symlink_to_the_wrapper_uses_the_wrappers_own_root(tmp_path, script, target):
    root = _plugin(tmp_path, "it's a b")
    links = tmp_path / "links"
    (links / "sub").mkdir(parents=True)
    real = root / "bin" / script
    if target == "absolute":
        (links / script).symlink_to(real)
    elif target == "relative":
        (links / script).symlink_to(os.path.relpath(real, links))
    else:
        (links / "sub" / "hop").symlink_to(os.path.relpath(real, links / "sub"))
        (links / script).symlink_to("sub/hop")
    done = subprocess.run(
        ["/bin/bash", str(links / script)],
        cwd=tmp_path, env=_env(tmp_path, CDPATH=str(tmp_path)), capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _record(tmp_path)[1][1:3] == ["--project", str(root.resolve())]


@pytest.mark.parametrize("script", ["langgraph-conduct", "langgraph-conduct-setup"])
def test_without_a_source_path_the_wrapper_stops_with_one_line(tmp_path, script):
    root = _plugin(tmp_path, "plain")
    done = subprocess.run(
        ["/bin/bash", "-s"], stdin=(root / "bin" / script).open("rb"),
        cwd=tmp_path, env=_env(tmp_path), capture_output=True, check=False,
    )
    assert done.returncode == 2
    assert done.stderr == f"{script}: cannot resolve the plugin root from this script's location\n".encode()
    assert not (tmp_path / "uv.rec").exists()
