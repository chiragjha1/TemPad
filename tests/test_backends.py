import sqlite3
from pathlib import Path

from tempad.backends import (
    CoWSnapshotBackend,
    DatabaseSnapshotter,
    ShadowGitBackend,
    get_backend,
)


def test_backend_factory_and_cow_fallback(tmp_path: Path) -> None:
    git_b = get_backend(tmp_path, "git")
    assert isinstance(git_b, ShadowGitBackend)

    cow_b = get_backend(tmp_path, "cow")
    assert isinstance(cow_b, CoWSnapshotBackend)

    auto_b = get_backend(tmp_path, "auto")
    auto_b.init(tmp_path)
    (tmp_path / "f.txt").write_text("v1\n", encoding="utf-8")
    s1 = auto_b.capture("s1")
    (tmp_path / "f.txt").write_text("v2\n", encoding="utf-8")
    s2 = auto_b.capture("s2")
    assert "-v1" in auto_b.diff(s1, s2)
    auto_b.restore(s1)
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "v1\n"


def test_sqlite_database_snapshotter(tmp_path: Path) -> None:
    db_file = tmp_path / "app.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO items (name) VALUES ('before')")
    conn.commit()
    conn.close()

    snap = DatabaseSnapshotter(tmp_path)
    result = snap.capture("step1")
    assert "app.db" in result["sqlite"]

    conn = sqlite3.connect(str(db_file))
    conn.execute("UPDATE items SET name = 'after'")
    conn.commit()
    conn.close()

    snap.restore("step1")
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT name FROM items WHERE id = 1").fetchone()
    conn.close()
    assert row == ("before",)
