"""SQLite state and cognitive tape store for TemPad."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS branches (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    name TEXT NOT NULL,
    parent_branch_id TEXT,
    fork_step INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(id)
);

CREATE TABLE IF NOT EXISTS steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    branch_id TEXT NOT NULL,
    step_num INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    git_sha TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(id),
    FOREIGN KEY (branch_id) REFERENCES branches(id)
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id TEXT PRIMARY KEY,
    step_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    request_json TEXT NOT NULL,
    response_json TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    FOREIGN KEY (step_id) REFERENCES steps(id)
);

CREATE INDEX IF NOT EXISTS idx_steps_run_branch ON steps(run_id, branch_id, step_num);
CREATE INDEX IF NOT EXISTS idx_llm_calls_hash ON llm_calls(request_hash);
CREATE INDEX IF NOT EXISTS idx_llm_calls_step ON llm_calls(step_id);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str = "") -> str:
    short = uuid.uuid4().hex[:12]
    return f"{prefix}_{short}" if prefix else short


class TemPadDB:
    """Thin sqlite3 wrapper for TemPad runs, branches, steps, and LLM calls."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ---- Runs ----

    def create_run(self, name: str, status: str = "running", run_id: str | None = None) -> dict[str, Any]:
        rid = run_id or _new_id("run")
        created_at = _now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO runs (id, name, created_at, status) VALUES (?, ?, ?, ?)",
                (rid, name, created_at, status),
            )
        return {"id": rid, "name": name, "created_at": created_at, "status": status}

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM runs ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def update_run_status(self, run_id: str, status: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))

    # ---- Branches ----

    def create_branch(
        self,
        run_id: str,
        name: str,
        parent_branch_id: str | None = None,
        fork_step: int | None = None,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        bid = branch_id or _new_id("br")
        created_at = _now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO branches (id, run_id, name, parent_branch_id, fork_step, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (bid, run_id, name, parent_branch_id, fork_step, created_at),
            )
        return {
            "id": bid,
            "run_id": run_id,
            "name": name,
            "parent_branch_id": parent_branch_id,
            "fork_step": fork_step,
            "created_at": created_at,
        }

    def get_branch(self, branch_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM branches WHERE id = ?", (branch_id,)).fetchone()
        return dict(row) if row else None

    def get_branch_by_name(self, run_id: str, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM branches WHERE run_id = ? AND name = ? ORDER BY created_at DESC LIMIT 1",
                (run_id, name),
            ).fetchone()
        return dict(row) if row else None

    def list_branches(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM branches WHERE run_id = ? ORDER BY created_at ASC",
                (run_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- Steps ----

    def create_step(
        self,
        run_id: str,
        branch_id: str,
        step_num: int,
        action_type: str,
        git_sha: str,
        metadata: dict[str, Any] | None = None,
        step_id: str | None = None,
    ) -> dict[str, Any]:
        sid = step_id or _new_id("step")
        created_at = _now_iso()
        metadata_json = json.dumps(metadata or {}, sort_keys=True)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO steps (id, run_id, branch_id, step_num, action_type, git_sha, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, run_id, branch_id, step_num, action_type, git_sha, metadata_json, created_at),
            )
        return {
            "id": sid,
            "run_id": run_id,
            "branch_id": branch_id,
            "step_num": step_num,
            "action_type": action_type,
            "git_sha": git_sha,
            "metadata_json": metadata_json,
            "created_at": created_at,
        }

    def get_step(self, step_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM steps WHERE id = ?", (step_id,)).fetchone()
        return dict(row) if row else None

    def get_step_by_num(self, run_id: str, branch_id: str, step_num: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM steps
                WHERE run_id = ? AND branch_id = ? AND step_num = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (run_id, branch_id, step_num),
            ).fetchone()
        return dict(row) if row else None

    def list_steps(self, run_id: str, branch_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if branch_id is not None:
                rows = conn.execute(
                    "SELECT * FROM steps WHERE run_id = ? AND branch_id = ? ORDER BY step_num ASC",
                    (run_id, branch_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM steps WHERE run_id = ? ORDER BY branch_id ASC, step_num ASC",
                    (run_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---- LLM Calls ----

    def record_llm_call(
        self,
        step_id: str,
        provider: str,
        endpoint: str,
        request_hash: str,
        request_json: str,
        response_json: str,
        status_code: int,
        latency_ms: int,
        call_id: str | None = None,
    ) -> dict[str, Any]:
        cid = call_id or _new_id("llm")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO llm_calls (
                    id, step_id, provider, endpoint, request_hash,
                    request_json, response_json, status_code, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cid,
                    step_id,
                    provider,
                    endpoint,
                    request_hash,
                    request_json,
                    response_json,
                    status_code,
                    latency_ms,
                ),
            )
        return {
            "id": cid,
            "step_id": step_id,
            "provider": provider,
            "endpoint": endpoint,
            "request_hash": request_hash,
            "request_json": request_json,
            "response_json": response_json,
            "status_code": status_code,
            "latency_ms": latency_ms,
        }

    def list_llm_calls(self, step_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if step_id is not None:
                rows = conn.execute(
                    "SELECT * FROM llm_calls WHERE step_id = ? ORDER BY rowid ASC",
                    (step_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM llm_calls ORDER BY rowid ASC").fetchall()
        return [dict(r) for r in rows]

    def find_llm_calls_by_hash(
        self,
        request_hash: str,
        run_id: str | None = None,
        branch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT c.*
            FROM llm_calls c
            JOIN steps s ON c.step_id = s.id
            WHERE c.request_hash = ?
        """
        params: list[Any] = [request_hash]
        if run_id is not None:
            query += " AND s.run_id = ?"
            params.append(run_id)
        if branch_id is not None:
            query += " AND s.branch_id = ?"
            params.append(branch_id)
        query += " ORDER BY c.rowid ASC"
        with self.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def find_llm_calls_by_hash_lineage(
        self,
        request_hash: str,
        run_id: str,
        branch_id: str,
    ) -> list[dict[str, Any]]:
        """Find cached LLM calls matching request_hash along the branch lineage."""
        lineage: list[tuple[str, int | None]] = []
        current = self.get_branch(branch_id)
        max_step: int | None = None
        while current is not None:
            lineage.append((current["id"], max_step))
            parent_id = current.get("parent_branch_id")
            if not parent_id:
                break
            max_step = current.get("fork_step")
            current = self.get_branch(parent_id)

        lineage.reverse()
        seen_keys: set[tuple[int, str, str]] = set()
        results: list[dict[str, Any]] = []
        with self.connect() as conn:
            for bid, step_limit in lineage:
                if step_limit is None:
                    rows = conn.execute(
                        """
                        SELECT c.*, s.step_num
                        FROM llm_calls c
                        JOIN steps s ON c.step_id = s.id
                        WHERE c.request_hash = ? AND s.run_id = ? AND s.branch_id = ?
                        ORDER BY s.step_num ASC, c.rowid ASC
                        """,
                        (request_hash, run_id, bid),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT c.*, s.step_num
                        FROM llm_calls c
                        JOIN steps s ON c.step_id = s.id
                        WHERE c.request_hash = ? AND s.run_id = ? AND s.branch_id = ? AND s.step_num <= ?
                        ORDER BY s.step_num ASC, c.rowid ASC
                        """,
                        (request_hash, run_id, bid, step_limit),
                    ).fetchall()
                for row in rows:
                    d = dict(row)
                    key = (int(d["step_num"]), d["request_hash"], d["response_json"])
                    if key not in seen_keys:
                        seen_keys.add(key)
                        results.append(d)
        return results
