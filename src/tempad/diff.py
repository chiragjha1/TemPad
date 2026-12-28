"""Behavioral diffing between two TemPad branches."""

from __future__ import annotations

import json
from typing import Any

from tempad.engine import TemPadEngine


def _estimate_tokens(text: str) -> int:
    return max(0, len(text) // 4)


def _branch_metrics(engine: TemPadEngine, run_id: str, branch_id: str) -> dict[str, Any]:
    steps = engine.db.list_steps(run_id, branch_id)
    actions = [s["action_type"] for s in steps]
    total_latency_ms = 0
    total_tokens = 0
    for s in steps:
        for call in engine.db.list_llm_calls(s["id"]):
            total_latency_ms += int(call.get("latency_ms", 0))
            total_tokens += _estimate_tokens(call.get("request_json", ""))
            total_tokens += _estimate_tokens(call.get("response_json", ""))
    last_sha = steps[-1]["git_sha"] if steps else ""
    return {
        "steps": steps,
        "step_count": len(steps),
        "actions": actions,
        "total_latency_ms": total_latency_ms,
        "total_tokens": total_tokens,
        "last_sha": last_sha,
    }


def diff_branches(
    engine: TemPadEngine,
    run_id: str,
    branch_a_name: str,
    branch_b_name: str,
) -> dict[str, Any]:
    """Compare two branches across step count, tool sequence, tokens/latency, and file diffs."""
    br_a = engine.db.get_branch_by_name(run_id, branch_a_name)
    br_b = engine.db.get_branch_by_name(run_id, branch_b_name)
    if br_a is None:
        raise ValueError(f"Branch '{branch_a_name}' not found in run '{run_id}'")
    if br_b is None:
        raise ValueError(f"Branch '{branch_b_name}' not found in run '{run_id}'")

    ma = _branch_metrics(engine, run_id, br_a["id"])
    mb = _branch_metrics(engine, run_id, br_b["id"])

    divergence_step: int | None = None
    for idx in range(max(len(ma["actions"]), len(mb["actions"]))):
        act_a = ma["actions"][idx] if idx < len(ma["actions"]) else None
        act_b = mb["actions"][idx] if idx < len(mb["actions"]) else None
        if act_a != act_b:
            divergence_step = idx
            break

    file_diff = (
        engine.snapshotter.diff(ma["last_sha"], mb["last_sha"])
        if ma["last_sha"] and mb["last_sha"]
        else ""
    )

    return {
        "run_id": run_id,
        "branch_a": branch_a_name,
        "branch_b": branch_b_name,
        "step_count_a": ma["step_count"],
        "step_count_b": mb["step_count"],
        "step_count_delta": mb["step_count"] - ma["step_count"],
        "actions_a": ma["actions"],
        "actions_b": mb["actions"],
        "divergence_step": divergence_step,
        "tokens_a": ma["total_tokens"],
        "tokens_b": mb["total_tokens"],
        "tokens_delta": mb["total_tokens"] - ma["total_tokens"],
        "latency_ms_a": ma["total_latency_ms"],
        "latency_ms_b": mb["total_latency_ms"],
        "latency_ms_delta": mb["total_latency_ms"] - ma["total_latency_ms"],
        "file_diff": file_diff,
    }


def format_branch_diff(report: dict[str, Any]) -> str:
    """Format a behavioral branch diff report as human-readable text."""
    lines = [
        f"Branch Diff: {report['branch_a']} vs {report['branch_b']} (run {report['run_id']})",
        f"Steps:   {report['step_count_a']} -> {report['step_count_b']} (delta {report['step_count_delta']:+d})",
        f"Diverge: step {report['divergence_step']}",
        f"Tokens:  {report['tokens_a']} -> {report['tokens_b']} (delta {report['tokens_delta']:+d})",
        f"Latency: {report['latency_ms_a']}ms -> {report['latency_ms_b']}ms (delta {report['latency_ms_delta']:+d}ms)",
        f"Actions A: {json.dumps(report['actions_a'])}",
        f"Actions B: {json.dumps(report['actions_b'])}",
    ]
    if report["file_diff"]:
        lines.append("--- File Diff ---")
        lines.append(report["file_diff"].rstrip())
    return "\n".join(lines) + "\n"
