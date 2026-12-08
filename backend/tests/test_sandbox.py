import os
from pathlib import Path

import pytest

from core.errors import SandboxViolation
from security.sandbox import Sandbox


@pytest.fixture
def sb(workspace):
    (workspace / "sub").mkdir()
    (workspace / "sub" / "a.txt").write_text("x")
    return Sandbox([str(workspace)])


def test_inside_paths_allowed(sb, workspace):
    assert sb.resolve(str(workspace / "sub" / "a.txt")) == (workspace / "sub" / "a.txt").resolve()
    assert sb.resolve("sub/a.txt") == (workspace / "sub" / "a.txt").resolve()  # relative to first root
    assert sb.resolve(str(workspace)) == workspace.resolve()
    assert sb.resolve("sub/new/file.txt", for_write=True).name == "file.txt"


@pytest.mark.parametrize("bad", ["../outside.txt", "sub/../../outside.txt", "/etc/passwd", "~/secret.txt"])
def test_escape_blocked(sb, bad):
    with pytest.raises(SandboxViolation):
        sb.resolve(bad)


def test_prefix_sibling_not_allowed(tmp_path, workspace):
    sibling = tmp_path / (workspace.name + "-evil")
    sibling.mkdir()
    with pytest.raises(SandboxViolation):
        Sandbox([str(workspace)]).resolve(str(sibling / "x.txt"))


def test_symlink_escape_blocked(sb, workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s")
    link = workspace / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted")
    with pytest.raises(SandboxViolation):
        sb.resolve("link/secret.txt")


def test_symlinked_root_still_works(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "rootlink"
    try:
        os.symlink(real, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted")
    sb = Sandbox([str(link)])
    assert sb.resolve(str(link / "f.txt")) == real.resolve() / "f.txt"


@pytest.mark.parametrize("bad", ["", "a\x00b", "\\\\?\\C:\\x", "file.txt:stream", "sub/CON", "nul.txt", "COM1"])
def test_malformed_paths(sb, bad):
    with pytest.raises(SandboxViolation):
        sb.resolve(bad)


def test_history_dir_protected(sb, workspace):
    with pytest.raises(SandboxViolation):
        sb.resolve(".cowork_history/x.txt")
    assert sb.resolve(".cowork_history/x.txt", allow_history=True).name == "x.txt"


def test_must_exist(sb):
    with pytest.raises(SandboxViolation):
        sb.resolve("missing.txt", must_exist=True)


def test_no_roots():
    with pytest.raises(SandboxViolation):
        Sandbox([]).resolve("x.txt")


def test_workspace_for_picks_deepest(tmp_path):
    a = tmp_path / "a"
    b = a / "b"
    b.mkdir(parents=True)
    sb = Sandbox([str(a), str(b)])
    assert sb.workspace_for((b / "f").resolve()) == b.resolve()
    assert sb.workspace_for((a / "f").resolve()) == a.resolve()


def test_roots_are_dynamic(tmp_path):
    roots = []
    sb = Sandbox(lambda: roots)
    assert not sb.is_allowed(str(tmp_path / "x"))
    roots.append(str(tmp_path))
    assert sb.is_allowed(str(tmp_path / "x"))
    assert isinstance(sb.roots()[0], Path)
