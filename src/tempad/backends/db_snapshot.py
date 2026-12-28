"""Database state snapshot and rollback helper (SQLite + optional Postgres)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path


class DatabaseSnapshotter:
    """Snapshots and restores local SQLite files and optional Postgres databases."""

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
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(db_file, dest)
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

    def restore(self, snapshot_id: str) -> None:
        snap_dir = self.store_dir / snapshot_id
        if not snap_dir.exists():
            return

        for item in snap_dir.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(snap_dir)
            if rel.as_posix() == "postgres.sql":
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
            shutil.copy2(item, dest)
