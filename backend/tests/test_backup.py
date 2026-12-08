import pytest

from core.db import Database
from core.errors import Conflict
from security.backup import BackupService, unique_path
from security.sandbox import Sandbox


@pytest.fixture
def svc(tmp_path, workspace):
    sb = Sandbox([str(workspace)])
    return BackupService(Database(tmp_path / "b.db"), sb)


def test_modify_and_undo(svc, workspace):
    f = workspace / "notes.txt"
    f.write_text("original")
    op = svc.begin("t", 2)
    bp = op.backup(f)
    assert (workspace / ".cowork_history").is_dir() and bp
    f.write_text("changed")
    op_id = op.commit("edit")
    h = svc.history()
    assert h[0]["op_id"] == op_id and h[0]["undoable"]
    res = svc.undo(op_id)
    assert f.read_text() == "original"
    assert res["restored"] == [str(f)] and not res["conflicts"]
    assert svc.get(op_id)["undone"]
    with pytest.raises(Conflict):
        svc.undo(op_id)


def test_conflict_restores_side_by_side(svc, workspace):
    f = workspace / "a.txt"
    f.write_text("v1")
    op = svc.begin("t", 2)
    op.backup(f)
    f.write_text("v2")
    op_id = op.commit("edit")
    f.write_text("v3 (user edited later)")
    res = svc.undo(op_id)
    assert f.read_text() == "v3 (user edited later)"
    restored = workspace / "a (restored).txt"
    assert restored.read_text() == "v1"
    assert res["conflicts"]


def test_created_file_undo_goes_to_trash(svc, workspace, monkeypatch):
    trashed = []
    monkeypatch.setattr("security.backup.send2trash", lambda p: (trashed.append(p), __import__("os").remove(p)))
    f = workspace / "new.txt"
    op = svc.begin("t", 2)
    f.write_text("hello")
    op.created(f)
    op_id = op.commit("create")
    svc.undo(op_id)
    assert not f.exists() and trashed == [str(f)]


def test_created_then_edited_is_kept(svc, workspace):
    f = workspace / "new.txt"
    op = svc.begin("t", 2)
    f.write_text("hello")
    op.created(f)
    op_id = op.commit("create")
    f.write_text("user work")
    res = svc.undo(op_id)
    assert f.exists() and res["conflicts"]


def test_delete_file_and_dir_restore(svc, workspace):
    f = workspace / "doc.txt"
    f.write_text("keep me")
    d = workspace / "folder"
    (d / "inner").mkdir(parents=True)
    (d / "inner" / "x.csv").write_text("1,2")
    op = svc.begin("delete_path", 3)
    op.deleted(f)
    op.deleted(d)
    f.unlink()
    import shutil

    shutil.rmtree(d)
    op_id = op.commit("deleted")
    svc.undo(op_id)
    assert f.read_text() == "keep me"
    assert (d / "inner" / "x.csv").read_text() == "1,2"


def test_move_undo(svc, workspace):
    src = workspace / "a.txt"
    src.write_text("a")
    dst = workspace / "sub" / "a.txt"
    dst.parent.mkdir()
    op = svc.begin("move", 2)
    src.rename(dst)
    op.moved(src, dst)
    op_id = op.commit("moved")
    svc.undo(op_id)
    assert src.read_text() == "a" and not dst.exists()


def test_external_handler(svc):
    called = []
    svc.register_undo_handler("outlook_draft_created", lambda row: called.append(row["path"]))
    op = svc.begin("outlook_create_draft", 2)
    op.external("outlook_draft_created", "ENTRY123")
    op_id = op.commit("draft")
    assert svc.get(op_id)["undoable"]
    svc.undo(op_id)
    assert called == ["ENTRY123"]


def test_history_filter_and_prune(svc, workspace, tmp_path):
    f = workspace / "a.txt"
    f.write_text("1")
    op = svc.begin("t", 2)
    bp = op.backup(f)
    op_id = op.commit("x")
    assert svc.history(str(workspace.resolve()))[0]["op_id"] == op_id
    assert svc.history(str(tmp_path / "other")) == []
    svc.db.execute("UPDATE operations SET created_at='2000-01-01T00:00:00+00:00'")
    assert svc.prune() == 1
    assert not __import__("os").path.exists(bp)
    assert svc.history() == []


def test_unique_path(tmp_path):
    p = tmp_path / "a.txt"
    assert unique_path(p) == p
    p.write_text("x")
    assert unique_path(p).name == "a (1).txt"
    assert unique_path(p, "restored").name == "a (restored).txt"
    (tmp_path / "a (restored).txt").write_text("x")
    assert unique_path(p, "restored").name == "a (restored 1).txt"


def test_text_diff(svc, workspace):
    f = workspace / "a.txt"
    f.write_text("line1\nline2\n")
    op = svc.begin("t", 2)
    op.backup(f)
    f.write_text("line1\nCHANGED\n")
    op_id = op.commit("edit")
    d = svc.diff(op_id)
    assert d["format"] == "unified" and "+CHANGED" in d["unified"] and "-line2" in d["unified"]
