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


def test_secret_and_bloat_exclusions_preserved(tmp_path: Path) -> None:
    snap = ShadowGitBackend(tmp_path)
    snap.init(tmp_path)

    (tmp_path / "app.py").write_text("v1\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("API_KEY=secret123\n", encoding="utf-8")
    nm_file = tmp_path / "node_modules" / "pkg.js"
    nm_file.parent.mkdir(parents=True, exist_ok=True)
    nm_file.write_text("module.exports = {}\n", encoding="utf-8")

    s1 = snap.capture("s1")
    (tmp_path / "app.py").write_text("v2\n", encoding="utf-8")
    s2 = snap.capture("s2")

    diff_text = snap.diff(s1, s2)
    assert "app.py" in diff_text
    assert ".env" not in diff_text
    assert "node_modules" not in diff_text

    snap.restore(s1)
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "v1\n"
    assert env_file.exists() and env_file.read_text(encoding="utf-8") == "API_KEY=secret123\n"
    assert nm_file.exists() and nm_file.read_text(encoding="utf-8") == "module.exports = {}\n"


def test_sqlite_wal_mode_snapshot_and_restore(tmp_path: Path) -> None:
    db_file = tmp_path / "wal.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO t (val) VALUES ('wal_before')")
    conn.commit()

    snap = DatabaseSnapshotter(tmp_path)
    snap.capture("wal_s1")

    conn.execute("UPDATE t SET val = 'wal_after'")
    conn.commit()
    conn.close()

    snap.restore("wal_s1")
    conn = sqlite3.connect(str(db_file))
    row = conn.execute("SELECT val FROM t WHERE id = 1").fetchone()
    conn.close()
    assert row == ("wal_before",)
