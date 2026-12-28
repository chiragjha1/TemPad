"""Python SDK for TemPad sessions, RL rollouts, MCTS, and evals."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import TracebackType
from typing import Any, Callable

from tempad.engine import TemPadEngine


class TemPadSession:
    """Context manager wrapping TemPadEngine for programmatic checkpointing and forking."""

    def __init__(self, workspace_dir: Path | str, name: str = "session") -> None:
        self.engine = TemPadEngine(workspace_dir)
        self.name = name
        self.run_id: str | None = None
        self.branch_id: str | None = None
        self.branch_name: str = "main"

    def __enter__(self) -> TemPadSession:
        started = self.engine.start_run(self.name)
        self.run_id = started["run"]["id"]
        self.branch_id = started["branch"]["id"]
        self.branch_name = started["branch"]["name"]
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self.run_id is not None:
            status = "failed" if exc is not None else "completed"
            self.engine.db.update_run_status(self.run_id, status)

    def step(
        self,
        action_type: str = "tool",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.engine.record_step(action_type=action_type, metadata=metadata)

    def rewind(self, step_num: int, branch: str | None = None) -> dict[str, Any]:
        if self.run_id is None:
            raise RuntimeError("Session has not been started.")
        target_branch = branch or self.branch_name
        step = self.engine.rewind(self.run_id, step_num, branch=target_branch)
        self.branch_id = self.engine.active_branch_id
        self.branch_name = self.engine.active_branch_name or target_branch
        return step

    def fork(
        self,
        from_step: int,
        new_branch_name: str,
        parent_branch: str | None = None,
    ) -> dict[str, Any]:
        if self.run_id is None:
            raise RuntimeError("Session has not been started.")
        parent = parent_branch or self.branch_name
        forked = self.engine.fork(
            self.run_id,
            from_step=from_step,
            new_branch_name=new_branch_name,
            parent_branch=parent,
        )
        self.branch_id = forked["branch"]["id"]
        self.branch_name = forked["branch"]["name"]
        return forked


class AsyncTemPadEnv:
    """Async RL / MCTS / eval environment built on top of TemPadEngine."""

    def __init__(
        self,
        workspace_dir: Path | str,
        name: str = "rl-env",
        reward_fn: Callable[[list[dict[str, Any]]], float] | None = None,
    ) -> None:
        self.engine = TemPadEngine(workspace_dir)
        self.name = name
        self.reward_fn = reward_fn or (lambda trajectory: float(len(trajectory)))
        self.run_id: str | None = None
        self.branch_id: str | None = None
        self.branch_name: str = "main"

    async def start(self) -> dict[str, Any]:
        started = await asyncio.to_thread(self.engine.start_run, self.name)
        self.run_id = started["run"]["id"]
        self.branch_id = started["branch"]["id"]
        self.branch_name = started["branch"]["name"]
        return started

    async def reset(self, step_id: str | None = None) -> dict[str, Any]:
        if self.run_id is None:
            return await self.start()
        if step_id is None:
            step = await asyncio.to_thread(self.engine.rewind, self.run_id, 0, self.branch_name)
            return step
        target = self.engine.db.get_step(step_id)
        if target is None:
            raise ValueError(f"Step '{step_id}' not found")
        branch = self.engine.db.get_branch(target["branch_id"])
        branch_name = branch["name"] if branch else "main"
        step = await asyncio.to_thread(
            self.engine.rewind, self.run_id, target["step_num"], branch_name
        )
        self.branch_id = self.engine.active_branch_id
        self.branch_name = branch_name
        return step

    async def step(self, action: str | dict[str, Any]) -> tuple[dict[str, Any], float, bool, dict[str, Any]]:
        if self.run_id is None:
            await self.start()
        if isinstance(action, str):
            action_type = action
            metadata: dict[str, Any] = {}
        else:
            action_type = str(action.get("action_type", "action"))
            metadata = dict(action)
        recorded = await asyncio.to_thread(
            self.engine.record_step,
            action_type,
            metadata,
            self.run_id,
            self.branch_id,
        )
        traj = await self.get_trajectory()
        reward = float(self.reward_fn(traj))
        done = bool(metadata.get("done", False))
        info = {"branch": self.branch_name, "step_num": recorded["step_num"]}
        return recorded, reward, done, info

    async def fork_many(self, n: int, from_step: int | None = None, prefix: str = "rollout") -> list[dict[str, Any]]:
        if self.run_id is None:
            await self.start()
        assert self.run_id is not None
        step_num = from_step if from_step is not None else self.engine.active_step_num
        results: list[dict[str, Any]] = []
        for idx in range(n):
            forked = await asyncio.to_thread(
                self.engine.fork,
                self.run_id,
                step_num,
                f"{prefix}-{idx}",
                self.branch_name,
            )
            results.append(forked)
        return results

    async def get_trajectory(self, branch_id: str | None = None) -> list[dict[str, Any]]:
        if self.run_id is None:
            return []
        bid = branch_id or self.branch_id
        steps = await asyncio.to_thread(self.engine.db.list_steps, self.run_id, bid)
        trajectory: list[dict[str, Any]] = []
        for s in steps:
            calls = await asyncio.to_thread(self.engine.db.list_llm_calls, s["id"])
            trajectory.append(
                {
                    "step_id": s["id"],
                    "step_num": s["step_num"],
                    "branch_id": s["branch_id"],
                    "action_type": s["action_type"],
                    "git_sha": s["git_sha"],
                    "metadata": json.loads(s["metadata_json"]),
                    "llm_calls": calls,
                }
            )
        return trajectory

    async def export_trajectory_jsonl(self, output_path: Path | str, branch_id: str | None = None) -> Path:
        traj = await self.get_trajectory(branch_id=branch_id)
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(item, sort_keys=True) for item in traj]
        out.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        return out.resolve()
