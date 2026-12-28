import asyncio
import json
from pathlib import Path

from tempad.sdk import AsyncTemPadEnv


def test_async_tempad_env_rollouts_and_jsonl(tmp_path: Path) -> None:
    async def _run() -> None:
        env = AsyncTemPadEnv(
            tmp_path,
            name="rl-test",
            reward_fn=lambda traj: sum(1.0 for t in traj if t["action_type"] == "solve"),
        )
        await env.start()
        s1, r1, done1, info1 = await env.step({"action_type": "solve", "token": "a"})
        assert s1["step_num"] == 1
        assert r1 == 1.0
        assert done1 is False
        assert info1["branch"] == "main"

        branches = await env.fork_many(3, from_step=1, prefix="mcts")
        assert len(branches) == 3
        assert [b["branch"]["name"] for b in branches] == ["mcts-0", "mcts-1", "mcts-2"]

        await env.reset(s1["id"])
        traj = await env.get_trajectory()
        assert len(traj) == 2

        out_path = await env.export_trajectory_jsonl(tmp_path / "traj.jsonl")
        lines = [json.loads(line) for line in out_path.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 2
        assert lines[1]["action_type"] == "solve"

    asyncio.run(_run())
