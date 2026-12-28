from pathlib import Path

from tempad.diff import diff_branches, format_branch_diff
from tempad.engine import BranchVariant, TemPadEngine


def test_fork_parallel_and_branch_diff(tmp_path: Path) -> None:
    engine = TemPadEngine(tmp_path)
    started = engine.start_run("parallel-test")
    run_id = started["run"]["id"]

    target = tmp_path / "code.py"
    target.write_text("x = 1\n", encoding="utf-8")
    s1 = engine.record_step("edit", {"file": "code.py"})
    engine.db.record_llm_call(
        step_id=s1["id"],
        provider="openai",
        endpoint="/v1/chat/completions",
        request_hash="h_base",
        request_json='{"prompt":"base"}',
        response_json='{"answer":"ok"}',
        status_code=200,
        latency_ms=10,
    )

    variants = [
        BranchVariant(
            name="fix-claude",
            model_override="claude-sonnet-4",
            runner=lambda info, var: f"ran:{var.name}",
        ),
        BranchVariant(
            name="fix-gpt",
            model_override="gpt-4.1",
            system_prompt_override="be concise",
            runner=lambda info, var: f"ran:{var.name}",
        ),
    ]
    results = engine.fork_parallel(run_id, from_step=1, variants=variants, parent_branch="main")
    assert [r["result"] for r in results] == ["ran:fix-claude", "ran:fix-gpt"]

    report = diff_branches(engine, run_id, "main", "fix-gpt")
    assert report["branch_a"] == "main"
    assert report["branch_b"] == "fix-gpt"
    assert report["divergence_step"] == 2
    assert report["step_count_delta"] == 1
    formatted = format_branch_diff(report)
    assert "Branch Diff: main vs fix-gpt" in formatted
