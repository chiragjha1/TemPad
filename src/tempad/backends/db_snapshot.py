"""Database state snapshot and rollback helper (WAL-safe SQLite + optional Postgres)."""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from pathlib import Path


def _backup_sqlite(src_path: Path, dst_path: Path) -> None:
    """Copy a SQLite DB safely using the online backup API (includes WAL frames)."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(str(src_path))
        dst_conn = sqlite3.connect(str(dst_path))
        src_conn.backup(dst_conn)
    except sqlite3.DatabaseError:
        if dst_conn is not None:
            dst_conn.close()
            dst_conn = None
        if src_conn is not None:
            src_conn.close()
            src_conn = None
        shutil.copy2(src_path, dst_path)
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()


class DatabaseSnapshotter:
    """Snapshots and restores local SQLite files (WAL-safe) and optional Postgres databases."""

    def __init__(self, workspace_dir: Path | str) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.store_dir = self.workspace_dir / ".tempad" / "db_snapshots"
        self.pg_uri = os.environ.get("TEMPAD_PG_URI")

    def _discover_sqlite_files(self) -> list[Path]:
        files: list[Path] = []
        for pattern in ("*.db", "*.sqlite", "*.sqlite3"):
            for path in self.workspace_dir.rglob(pattern):
                rel = path.relative_to(self.workspace_dir)
                if rel.parts and rel.parts[0] in {".tempad", ".git"}:
                    continue
                if path.is_file():
                    files.append(path)
        return sorted(files)

    def capture(self, snapshot_id: str) -> dict[str, list[str]]:
        snap_dir = self.store_dir / snapshot_id
        snap_dir.mkdir(parents=True, exist_ok=True)
        captured: list[str] = []

        for db_file in self._discover_sqlite_files():
            rel = db_file.relative_to(self.workspace_dir)
            dest = snap_dir / rel
            _backup_sqlite(db_file, dest)
            captured.append(rel.as_posix())

        pg_dump_file: list[str] = []
        if self.pg_uri and shutil.which("pg_dump"):
            dump_path = snap_dir / "postgres.sql"
            subprocess.run(
                ["pg_dump", self.pg_uri, "-f", str(dump_path)],
                check=True,
                capture_output=True,
                text=True,
                shell=False,
            )
            pg_dump_file.append("postgres.sql")

        return {"sqlite": captured, "postgres": pg_dump_file}

    def restore(self, snapshot_id: str, allow_unsafe_sql: bool = False) -> None:
        snap_dir = self.store_dir / snapshot_id
        if not snap_dir.exists():
            return

        for item in snap_dir.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(snap_dir)
            if rel.as_posix() == "postgres.sql":
                if not allow_unsafe_sql:
                    raise PermissionError(
                        "Refusing to execute untrusted postgres.sql via psql. "
                        "Pass --allow-unsafe-sql to override."
                    )
                if self.pg_uri and shutil.which("psql"):
                    subprocess.run(
                        ["psql", self.pg_uri, "-f", str(item)],
                        check=True,
                        capture_output=True,
                        text=True,
                        shell=False,
                    )
                continue
            dest = self.workspace_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Remove stale WAL/SHM sidecar files before restoring
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(dest) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
            _backup_sqlite(item, dest)
