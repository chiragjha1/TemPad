from pathlib import Path

from tempad.engine import TemPadEngine
from tempad.sdk import TemPadSession


def test_engine_rewind_and_fork(tmp_path: Path) -> None:
    target = tmp_path / "app.txt"
    engine = TemPadEngine(tmp_path)
    started = engine.start_run("time-travel")
    run_id = started["run"]["id"]

    target.write_text("v1\n", encoding="utf-8")
    s1 = engine.record_step("edit", {"file": "app.txt"})
    engine.db.record_llm_call(
        step_id=s1["id"],
        provider="openai",
        endpoint="/v1/chat/completions",
        request_hash="h1",
        request_json="{}",
        response_json='{"cached":true}',
        status_code=200,
        latency_ms=5,
    )

    target.write_text("v2-bad\n", encoding="utf-8")
    s2 = engine.record_step("edit", {"file": "app.txt"})
    assert target.read_text(encoding="utf-8") == "v2-bad\n"

    # Rewind to step 1
    engine.rewind(run_id, 1, branch="main")
    assert target.read_text(encoding="utf-8") == "v1\n"

    # Fork from step 1 into fix-a
    forked = engine.fork(run_id, from_step=1, new_branch_name="fix-a", parent_branch="main")
    assert target.read_text(encoding="utf-8") == "v1\n"
    assert forked["branch"]["name"] == "fix-a"
    assert forked["branch"]["fork_step"] == 1

    # Inherited LLM call exists on the forked branch
    cached = engine.db.find_llm_calls_by_hash("h1", run_id=run_id, branch_id=forked["branch"]["id"])
    assert len(cached) == 1
    assert cached[0]["response_json"] == '{"cached":true}'

    # Record divergent step 2 on fix-a
    target.write_text("v2-good\n", encoding="utf-8")
    s2_fix = engine.record_step("edit", {"file": "app.txt"})
    assert s2_fix["step_num"] == 2

    diff = engine.diff_steps(s2["id"], s2_fix["id"])
    assert "-v2-bad" in diff
    assert "+v2-good" in diff


def test_sdk_context_manager(tmp_path: Path) -> None:
    f = tmp_path / "note.txt"
    with TemPadSession(tmp_path, name="sdk-run") as session:
        f.write_text("step1\n", encoding="utf-8")
        s1 = session.step("write")
        assert s1["step_num"] == 1
        f.write_text("step2\n", encoding="utf-8")
        s2 = session.step("write")
        assert s2["step_num"] == 2
        session.rewind(1)
        assert f.read_text(encoding="utf-8") == "step1\n"
        forked = session.fork(1, "alt")
        assert forked["branch"]["name"] == "alt"
        assert session.engine.db.get_run(session.run_id)["status"] == "running"

    assert session.engine.db.get_run(session.run_id)["status"] == "completed"
