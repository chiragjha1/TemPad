"""Zero-dependency stdio MCP server (newline-delimited JSON-RPC 2.0) for TemPad."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from tempad import __version__
from tempad.engine import TemPadEngine

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "tempad_checkpoint",
        "description": "Capture a workspace and database snapshot step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action_type": {"type": "string", "default": "checkpoint"},
                "metadata": {"type": "object", "default": {}},
                "run_name": {"type": "string"},
            },
        },
    },
    {
        "name": "tempad_rewind",
        "description": "Restore workspace and database state to a historical step number.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_num": {"type": "integer"},
                "branch": {"type": "string", "default": "main"},
                "run_id": {"type": "string"},
            },
            "required": ["step_num"],
        },
    },
    {
        "name": "tempad_fork",
        "description": "Fork a new branch from a historical step.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_step": {"type": "integer"},
                "new_branch_name": {"type": "string"},
                "parent_branch": {"type": "string", "default": "main"},
                "run_id": {"type": "string"},
            },
            "required": ["from_step", "new_branch_name"],
        },
    },
    {
        "name": "tempad_diff",
        "description": "Return unified file diff between two step IDs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_a": {"type": "string"},
                "step_b": {"type": "string"},
            },
            "required": ["step_a", "step_b"],
        },
    },
    {
        "name": "tempad_log",
        "description": "Return runs, branches, and steps as JSON.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
            },
        },
    },
]


def _resolve_run_id(engine: TemPadEngine, run_id: str | None) -> str:
    if run_id:
        return run_id
    if engine.active_run_id:
        return engine.active_run_id
    runs = engine.db.list_runs()
    if not runs:
        raise ValueError("No runs found. Call tempad_checkpoint first.")
    return runs[0]["id"]


def _dispatch_tool(engine: TemPadEngine, name: str, args: dict[str, Any]) -> Any:
    if name == "tempad_checkpoint":
        action_type = str(args.get("action_type", "checkpoint"))
        metadata = dict(args.get("metadata") or {})
        run_name = args.get("run_name")
        if not engine.active_run_id:
            runs = engine.db.list_runs()
            if runs and not run_name:
                rid = runs[0]["id"]
                branches = engine.db.list_branches(rid)
                bid = branches[0]["id"] if branches else engine.db.create_branch(rid, "main")["id"]
                engine.active_run_id = rid
                engine.active_branch_id = bid
                engine.active_branch_name = branches[0]["name"] if branches else "main"
            else:
                engine.start_run(str(run_name or "mcp-session"))
        step = engine.record_step(action_type=action_type, metadata=metadata)
        return {"run_id": engine.active_run_id, "branch_id": engine.active_branch_id, "step": step}

    if name == "tempad_rewind":
        rid = _resolve_run_id(engine, args.get("run_id"))
        branch = str(args.get("branch", "main"))
        step_num = int(args["step_num"])
        step = engine.rewind(rid, step_num, branch=branch)
        return {"run_id": rid, "branch": branch, "step": step}

    if name == "tempad_fork":
        rid = _resolve_run_id(engine, args.get("run_id"))
        from_step = int(args["from_step"])
        new_branch_name = str(args["new_branch_name"])
        parent_branch = str(args.get("parent_branch", "main"))
        return engine.fork(rid, from_step=from_step, new_branch_name=new_branch_name, parent_branch=parent_branch)

    if name == "tempad_diff":
        diff_text = engine.diff_steps(str(args["step_a"]), str(args["step_b"]))
        return {"step_a": args["step_a"], "step_b": args["step_b"], "diff": diff_text}

    if name == "tempad_log":
        rid = _resolve_run_id(engine, args.get("run_id"))
        run = engine.db.get_run(rid)
        if run is None:
            raise ValueError(f"Run '{rid}' not found.")
        branches = []
        for br in engine.db.list_branches(rid):
            branches.append({**br, "steps": engine.db.list_steps(rid, br["id"])})
        return {"run": run, "branches": branches}

    raise ValueError(f"Unknown tool: {name}")


def handle_jsonrpc_message(engine: TemPadEngine, message: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single MCP JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
    method = message.get("method")
    msg_id = message.get("id")

    if method == "notifications/initialized" or msg_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "tempad", "version": __version__},
                "capabilities": {"tools": {}},
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"tools": MCP_TOOLS},
        }

    if method == "tools/call":
        params = message.get("params") or {}
        tool_name = str(params.get("name", ""))
        tool_args = dict(params.get("arguments") or {})
        try:
            result = _dispatch_tool(engine, tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(workspace_dir: Path | str = ".") -> None:
    """Run the MCP server reading newline-delimited JSON-RPC 2.0 from stdin."""
    engine = TemPadEngine(workspace_dir)
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_jsonrpc_message(engine, message)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
