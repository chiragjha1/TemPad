from pathlib import Path

from tempad.db import TemPadDB


def test_db_crud_lifecycle(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")

    run = db.create_run("auth-refactor")
    assert run["name"] == "auth-refactor"
    assert db.get_run(run["id"]) == run
    assert len(db.list_runs()) == 1

    db.update_run_status(run["id"], "completed")
    assert db.get_run(run["id"])["status"] == "completed"

    main = db.create_branch(run["id"], "main")
    fork = db.create_branch(run["id"], "fix-a", parent_branch_id=main["id"], fork_step=1)
    assert db.get_branch_by_name(run["id"], "main")["id"] == main["id"]
    assert len(db.list_branches(run["id"])) == 2
    assert fork["fork_step"] == 1

    s0 = db.create_step(run["id"], main["id"], 0, "init", "sha0", {"note": "start"})
    s1 = db.create_step(run["id"], main["id"], 1, "tool", "sha1", {"tool": "write"})
    assert db.get_step(s0["id"])["git_sha"] == "sha0"
    assert db.get_step_by_num(run["id"], main["id"], 1)["id"] == s1["id"]
    assert [s["step_num"] for s in db.list_steps(run["id"], main["id"])] == [0, 1]

    c1 = db.record_llm_call(
        step_id=s1["id"],
        provider="openai",
        endpoint="/v1/chat/completions",
        request_hash="hash_abc",
        request_json='{"model":"gpt-4o"}',
        response_json='{"id":"resp_1"}',
        status_code=200,
        latency_ms=12,
    )
    c2 = db.record_llm_call(
        step_id=s1["id"],
        provider="openai",
        endpoint="/v1/chat/completions",
        request_hash="hash_abc",
        request_json='{"model":"gpt-4o"}',
        response_json='{"id":"resp_2"}',
        status_code=200,
        latency_ms=15,
    )
    assert len(db.list_llm_calls(s1["id"])) == 2
    matches = db.find_llm_calls_by_hash("hash_abc", run_id=run["id"], branch_id=main["id"])
    assert [m["id"] for m in matches] == [c1["id"], c2["id"]]
