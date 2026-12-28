import json
from pathlib import Path

from tempad.engine import TemPadEngine
from tempad.mcp_server import handle_jsonrpc_message


def _call_tool(engine: TemPadEngine, req_id: int, name: str, arguments: dict) -> dict:
    resp = handle_jsonrpc_message(
        engine,
        {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert resp is not None
    assert resp["result"]["isError"] is False, resp["result"]["content"][0]["text"]
    return json.loads(resp["result"]["content"][0]["text"])


def test_mcp_server_protocol_and_tools(tmp_path: Path) -> None:
    engine = TemPadEngine(tmp_path)

    init_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "tempad"
    assert init_resp["result"]["capabilities"] == {"tools": {}}

    assert handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    list_resp = handle_jsonrpc_message(engine, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert tool_names == {
        "tempad_checkpoint",
        "tempad_rewind",
        "tempad_fork",
        "tempad_diff",
        "tempad_log",
    }

    target = tmp_path / "file.txt"
    target.write_text("v1\n", encoding="utf-8")
    cp1 = _call_tool(engine, 3, "tempad_checkpoint", {"action_type": "edit", "run_name": "mcp-run"})
    step1_id = cp1["step"]["id"]

    target.write_text("v2\n", encoding="utf-8")
    cp2 = _call_tool(engine, 4, "tempad_checkpoint", {"action_type": "edit"})
    step2_id = cp2["step"]["id"]

    diff = _call_tool(engine, 5, "tempad_diff", {"step_a": step1_id, "step_b": step2_id})
    assert "-v1" in diff["diff"]
    assert "+v2" in diff["diff"]

    log = _call_tool(engine, 6, "tempad_log", {})
    assert log["run"]["id"] == cp1["run_id"]

    rewound = _call_tool(engine, 7, "tempad_rewind", {"step_num": 1, "branch": "main"})
    assert rewound["step"]["step_num"] == 1
    assert target.read_text(encoding="utf-8") == "v1\n"

    forked = _call_tool(engine, 8, "tempad_fork", {"from_step": 1, "new_branch_name": "mcp-branch"})
    assert forked["branch"]["name"] == "mcp-branch"
