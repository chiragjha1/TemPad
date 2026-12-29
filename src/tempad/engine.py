"""Core time-travel and branching engine for TemPad."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
from typing import Any, Callable

from tempad.backends import DatabaseSnapshotter, SnapshotBackend, get_backend
from tempad.db import TemPadDB


@dataclass
class BranchVariant:
    """Configuration for a parallel forked branch variant."""

    name: str
    model_override: str | None = None
    system_prompt_override: str | None = None
    tool_mocks: dict[str, Any] = field(default_factory=dict)
    runner: Callable[[dict[str, Any], BranchVariant], Any] | None = None


class TemPadEngine:
    """Coordinates SQLite state store and pluggable snapshot backends."""

    def __init__(self, workspace_dir: Path | str, backend: str | None = None) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.tempad_dir = self.workspace_dir / ".tempad"
        self.config_path = self.tempad_dir / "config.json"
        self.head_path = self.tempad_dir / "HEAD.json"
        self.db_path = self.tempad_dir / "tempad.db"
        self.db = TemPadDB(self.db_path)

        if backend is None:
            if self.config_path.exists():
                try:
                    cfg = json.loads(self.config_path.read_text(encoding="utf-8"))
                    backend = str(cfg.get("backend", "git"))
                except Exception:
                    backend = "git"
            else:
                backend = "git"

        self.backend_name = backend
        self.snapshotter: SnapshotBackend = get_backend(self.workspace_dir, backend)
        self.db_snapshotter = DatabaseSnapshotter(self.workspace_dir)
        self._lock = threading.Lock()
        self.active_run_id: str | None = None
        self.active_branch_id: str | None = None
        self.active_branch_name: str | None = None
        self.active_step_num: int = 0
        self.active_step_id: str | None = None

    def _save_head(self, run_id: str, branch_id: str, branch_name: str) -> None:
        self.tempad_dir.mkdir(parents=True, exist_ok=True)
        self.head_path.write_text(
            json.dumps(
                {"run_id": run_id, "branch_id": branch_id, "branch_name": branch_name},
                indent=2,
            ),
            encoding="utf-8",
        )

    def get_head(self) -> dict[str, str] | None:
        if not self.head_path.exists():
            return None
        try:
            data = json.loads(self.head_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and {"run_id", "branch_id", "branch_name"}.issubset(data):
                return {
                    "run_id": str(data["run_id"]),
                    "branch_id": str(data["branch_id"]),
                    "branch_name": str(data["branch_name"]),
                }
        except Exception:
            return None
        return None

    def init(self) -> None:
        self.tempad_dir.mkdir(parents=True, exist_ok=True)
        self.snapshotter.init(self.workspace_dir)
        self.config_path.write_text(
            json.dumps({"backend": self.backend_name}, indent=2),
            encoding="utf-8",
        )

    def start_run(self, name: str) -> dict[str, Any]:
        self.init()
        run = self.db.create_run(name=name, status="running")
        branch = self.db.create_branch(run_id=run["id"], name="main")
        sha0 = self.snapshotter.capture(f"{run['id']}:main:step-0")
        self.db_snapshotter.capture(sha0)
        step0 = self.db.create_step(
            run_id=run["id"],
            branch_id=branch["id"],
            step_num=0,
            action_type="init",
            git_sha=sha0,
            metadata={"name": name},
        )
        self.active_run_id = run["id"]
        self.active_branch_id = branch["id"]
        self.active_branch_name = branch["name"]
        self.active_step_num = 0
        self.active_step_id = step0["id"]
        self._save_head(run["id"], branch["id"], branch["name"])
        return {"run": run, "branch": branch, "step": step0}

    def record_step(
        self,
        action_type: str = "tool",
        metadata: dict[str, Any] | None = None,
        run_id: str | None = None,
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        rid = run_id or self.active_run_id
        bid = branch_id or self.active_branch_id
        if not rid or not bid:
            raise RuntimeError("No active run/branch. Call start_run() first.")

        existing = self.db.list_steps(rid, bid)
        next_num = (existing[-1]["step_num"] + 1) if existing else 0
        sha = self.snapshotter.capture(f"{rid}:{bid}:step-{next_num}:{action_type}")
        self.db_snapshotter.capture(sha)
        step = self.db.create_step(
            run_id=rid,
            branch_id=bid,
            step_num=next_num,
            action_type=action_type,
            git_sha=sha,
            metadata=metadata or {},
        )
        self.active_run_id = rid
        self.active_branch_id = bid
        self.active_step_num = next_num
        self.active_step_id = step["id"]
        return step

    def rewind(self, run_id: str, step_num: int, branch: str = "main") -> dict[str, Any]:
        br = self.db.get_branch_by_name(run_id, branch)
        if br is None:
            available = ", ".join(b["name"] for b in self.db.list_branches(run_id)) or "none"
            raise ValueError(
                f"Branch '{branch}' not found in run '{run_id}'. Available branches: {available}"
            )
        step = self.db.get_step_by_num(run_id, br["id"], step_num)
        if step is None:
            valid = ", ".join(str(s["step_num"]) for s in self.db.list_steps(run_id, br["id"])) or "none"
            raise ValueError(
                f"Step {step_num} not found on branch '{branch}'. Valid steps: {valid}"
            )

        # Save pre-rewind workspace state so `tempad undo` can restore it
        undo_sha = self.snapshotter.capture(f"undo:{run_id}:{branch}:{step_num}")
        self.db_snapshotter.capture(undo_sha)
        (self.tempad_dir / "UNDO.json").write_text(
            json.dumps(
                {
                    "sha": undo_sha,
                    "run_id": run_id,
                    "branch_id": br["id"],
                    "branch_name": br["name"],
                    "step_num": self.active_step_num,
                }
            ),
            encoding="utf-8",
        )

        self.snapshotter.restore(step["git_sha"])
        self.db_snapshotter.restore(step["git_sha"])
        self.active_run_id = run_id
        self.active_branch_id = br["id"]
        self.active_branch_name = br["name"]
        self.active_step_num = step["step_num"]
        self.active_step_id = step["id"]
        self._save_head(run_id, br["id"], br["name"])
        return step

    def fork(
        self,
        run_id: str,
        from_step: int,
        new_branch_name: str,
        parent_branch: str = "main",
    ) -> dict[str, Any]:
        parent = self.db.get_branch_by_name(run_id, parent_branch)
        if parent is None:
            available = ", ".join(b["name"] for b in self.db.list_branches(run_id)) or "none"
            raise ValueError(
                f"Parent branch '{parent_branch}' not found in run '{run_id}'. Available branches: {available}"
            )

        all_parent_steps = self.db.list_steps(run_id, parent["id"])
        parent_steps = [s for s in all_parent_steps if s["step_num"] <= from_step]
        if not parent_steps or parent_steps[-1]["step_num"] != from_step:
            valid = ", ".join(str(s["step_num"]) for s in all_parent_steps) or "none"
            raise ValueError(
                f"Step {from_step} not found on branch '{parent_branch}'. Valid steps: {valid}"
            )

        new_branch = self.db.create_branch(
            run_id=run_id,
            name=new_branch_name,
            parent_branch_id=parent["id"],
            fork_step=from_step,
        )

        # Inherit steps 0..from_step and their recorded LLM calls so prefix replays from cache
        last_new_step: dict[str, Any] | None = None
        for ps in parent_steps:
            meta = json.loads(ps["metadata_json"])
            new_step = self.db.create_step(
                run_id=run_id,
                branch_id=new_branch["id"],
                step_num=ps["step_num"],
                action_type=ps["action_type"],
                git_sha=ps["git_sha"],
                metadata=meta,
            )
            for call in self.db.list_llm_calls(ps["id"]):
                self.db.record_llm_call(
                    step_id=new_step["id"],
                    provider=call["provider"],
                    endpoint=call["endpoint"],
                    request_hash=call["request_hash"],
                    request_json=call["request_json"],
                    response_json=call["response_json"],
                    status_code=call["status_code"],
                    latency_ms=call["latency_ms"],
                )
            last_new_step = new_step

        assert last_new_step is not None
        self.snapshotter.restore(last_new_step["git_sha"])
        self.db_snapshotter.restore(last_new_step["git_sha"])
        self.active_run_id = run_id
        self.active_branch_id = new_branch["id"]
        self.active_branch_name = new_branch["name"]
        self.active_step_num = from_step
        self.active_step_id = last_new_step["id"]
        self._save_head(run_id, new_branch["id"], new_branch["name"])
        return {"branch": new_branch, "step": last_new_step}

    def undo(self) -> dict[str, Any]:
        """Restore the workspace snapshot saved immediately before the last rewind."""
        undo_path = self.tempad_dir / "UNDO.json"
        if not undo_path.exists():
            raise ValueError("Nothing to undo (no prior rewind snapshot found).")
        data = json.loads(undo_path.read_text(encoding="utf-8"))
        sha = str(data["sha"])
        self.snapshotter.restore(sha)
        self.db_snapshotter.restore(sha)
        undo_path.unlink()
        return data

    def diff_steps(self, step_id_a: str, step_id_b: str) -> str:
        sa = self.db.get_step(step_id_a)
        sb = self.db.get_step(step_id_b)
        if sa is None or sb is None:
            raise ValueError("One or both step IDs were not found")
        return self.snapshotter.diff(sa["git_sha"], sb["git_sha"])

    def fork_parallel(
        self,
        run_id: str,
        from_step: int,
        variants: list[BranchVariant],
        parent_branch: str = "main",
        max_workers: int = 4,
    ) -> list[dict[str, Any]]:
        """Fork multiple branch variants from the same checkpoint and optionally run them concurrently."""
        forked_entries: list[tuple[BranchVariant, dict[str, Any]]] = []
        for variant in variants:
            forked = self.fork(
                run_id=run_id,
                from_step=from_step,
                new_branch_name=variant.name,
                parent_branch=parent_branch,
            )
            override_meta = {
                "model_override": variant.model_override,
                "system_prompt_override": variant.system_prompt_override,
                "tool_mocks": variant.tool_mocks,
            }
            if any(override_meta.values()):
                self.db.create_step(
                    run_id=run_id,
                    branch_id=forked["branch"]["id"],
                    step_num=from_step + 1,
                    action_type="variant_config",
                    git_sha=forked["step"]["git_sha"],
                    metadata=override_meta,
                )
            forked_entries.append((variant, forked))

        def _exec_variant(pair: tuple[BranchVariant, dict[str, Any]]) -> dict[str, Any]:
            var, info = pair
            result = None
            if var.runner is not None:
                with self._lock:
                    self.snapshotter.restore(info["step"]["git_sha"])
                    self.db_snapshotter.restore(info["step"]["git_sha"])
                    result = var.runner(info, var)
            return {
                "variant": var.name,
                "branch": info["branch"],
                "step": info["step"],
                "model_override": var.model_override,
                "result": result,
            }

        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(variants) or 1))) as pool:
            return list(pool.map(_exec_variant, forked_entries))
