"""Click CLI for TemPad."""

from __future__ import annotations

import gc
import json
import os
import shutil
import socket
import stat
import subprocess
import threading
import time
from pathlib import Path

import click
import uvicorn

from tempad.bundle import export_bundle, import_bundle as _import_bundle
from tempad.ci import run_bundle_tests
from tempad.demo import run_demo
from tempad.diff import diff_branches, format_branch_diff
from tempad.engine import TemPadEngine
from tempad.mcp_server import serve_stdio
from tempad.proxy import create_proxy_app
from tempad.viewer import create_viewer_app


def _wait_for_port(host: str, port: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            try:
                sock.connect((host, port))
                return True
            except OSError:
                time.sleep(0.05)
    return False


def _latest_run_id(engine: TemPadEngine) -> str:
    runs = engine.db.list_runs()
    if not runs:
        raise click.ClickException("No runs found. Run `tempad run` first.")
    return runs[0]["id"]


@click.group()
def main() -> None:
    """TemPad: Stateful time-travel and branching engine for AI agents."""


@main.command("init")
@click.option("--dir", "workspace_dir", default=".", show_default=True, help="Workspace directory.")
@click.option(
    "--backend",
    default="auto",
    show_default=True,
    type=click.Choice(["auto", "cow", "git"], case_sensitive=False),
    help="Snapshot backend to initialize.",
)
def init_cmd(workspace_dir: str, backend: str) -> None:
    """Initialize .tempad/ state store and snapshot backend."""
    engine = TemPadEngine(Path(workspace_dir), backend=backend.lower())
    engine.init()
    click.echo(f"Initialized TemPad ({engine.snapshotter.name}) in {engine.tempad_dir}")


@main.command("run")
@click.option("--name", default=None, help="Human-readable name for a new run.")
@click.option("--run", "run_id_opt", default=None, help="Existing run ID to continue.")
@click.option("--branch", "branch_opt", default=None, help="Existing branch name to continue.")
@click.option(
    "--continue",
    "continue_head",
    is_flag=True,
    default=False,
    help="Resume the active run/branch recorded in .tempad/HEAD.json.",
)
@click.option("--port", default=8787, show_default=True, type=int, help="Local proxy port.")
@click.option(
    "--mode",
    default=None,
    type=click.Choice(["AUTO", "RECORD", "REPLAY"], case_sensitive=False),
    help="Proxy mode (defaults to RECORD for new runs, AUTO when continuing).",
)
@click.option("--target", default=None, help="Upstream base URL for proxied requests.")
@click.option(
    "--auto-checkpoint/--no-auto-checkpoint",
    default=True,
    show_default=True,
    help="Create a new snapshot step on every proxied LLM request.",
)
@click.option(
    "--allow-divergence",
    is_flag=True,
    default=False,
    help="Allow forwarding upstream if a request diverges from the replayed prefix.",
)
@click.argument("command", nargs=-1, required=True)
def run_cmd(
    name: str | None,
    run_id_opt: str | None,
    branch_opt: str | None,
    continue_head: bool,
    port: int,
    mode: str | None,
    target: str | None,
    auto_checkpoint: bool,
    allow_divergence: bool,
    command: tuple[str, ...],
) -> None:
    """Execute a command under the local TemPad proxy and snapshot monitor."""
    # Abort before running the command if the requested port is already bound
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise click.ClickException(
                f"Port {port} is already in use. Choose another port with --port."
            ) from exc

    ws = Path.cwd()
    newly_initialized = not (ws / ".tempad" / "config.json").exists()
    engine = TemPadEngine(ws)

    continuing = bool(continue_head or branch_opt or run_id_opt)
    if continuing:
        head = engine.get_head()
        rid = run_id_opt or (head["run_id"] if head else _latest_run_id(engine))
        if branch_opt:
            br = engine.db.get_branch_by_name(rid, branch_opt)
            if br is None:
                avail = ", ".join(b["name"] for b in engine.db.list_branches(rid)) or "none"
                raise click.ClickException(
                    f"Branch '{branch_opt}' not found in run '{rid}'. Available branches: {avail}"
                )
        elif head and head["run_id"] == rid:
            br = engine.db.get_branch(head["branch_id"]) or engine.db.get_branch_by_name(
                rid, head["branch_name"]
            )
        else:
            branches = engine.db.list_branches(rid)
            br = next((b for b in branches if b["name"] == "main"), branches[0] if branches else None)
        if br is None:
            raise click.ClickException(f"No branches found in run '{rid}'.")
        steps = engine.db.list_steps(rid, br["id"])
        step_id = steps[-1]["id"] if steps else engine.record_step("init", run_id=rid, branch_id=br["id"])["id"]
        run_id = rid
        branch_id = br["id"]
        branch_name = br["name"]
        engine._save_head(run_id, branch_id, branch_name)
        resolved_mode = (mode or "AUTO").upper()
    else:
        if not name:
            name = "run"
        started = engine.start_run(name)
        if newly_initialized:
            click.echo(f"[tempad] Auto-initialized .tempad/ ({engine.snapshotter.name})")
        run_id = started["run"]["id"]
        branch_id = started["branch"]["id"]
        branch_name = started["branch"]["name"]
        step_id = started["step"]["id"]
        resolved_mode = (mode or "RECORD").upper()

    cp_lock = threading.Lock()

    def _on_request_complete(endpoint: str, meta: dict[str, object]) -> str:
        with cp_lock:
            step = engine.record_step(
                action_type="llm_call",
                metadata=dict(meta),
                run_id=run_id,
                branch_id=branch_id,
            )
            return step["id"]

    orig_openai = os.environ.get("OPENAI_BASE_URL")
    openai_target = None
    if orig_openai:
        openai_target = orig_openai.rstrip("/")
        if openai_target.endswith("/v1"):
            openai_target = openai_target[:-3]
    anthropic_target = os.environ.get("ANTHROPIC_BASE_URL")

    app = create_proxy_app(
        db=engine.db,
        mode=resolved_mode,
        default_target=target,
        openai_target=openai_target,
        anthropic_target=anthropic_target,
        run_id=run_id,
        branch_id=branch_id,
        step_id=step_id,
        on_request_complete=_on_request_complete if auto_checkpoint else None,
        allow_divergence=allow_divergence,
    )
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    proxy_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["TEMPAD_PROXY_URL"] = proxy_url
    if target:
        env["OPENAI_BASE_URL"] = proxy_url
        env["ANTHROPIC_BASE_URL"] = proxy_url
    else:
        env["OPENAI_BASE_URL"] = f"{proxy_url}/openai/v1"
        env["ANTHROPIC_BASE_URL"] = f"{proxy_url}/anthropic"
    env["TEMPAD_RUN_ID"] = run_id
    env["TEMPAD_BRANCH_ID"] = branch_id

    exit_code = 0
    try:
        _wait_for_port("127.0.0.1", port, timeout=5.0)
        proc = subprocess.run(list(command), env=env, shell=False)
        exit_code = proc.returncode
        engine.record_step(
            action_type="command_end",
            metadata={"command": list(command), "exit_code": exit_code},
            run_id=run_id,
            branch_id=branch_id,
        )
        engine.db.update_run_status(run_id, "completed" if exit_code == 0 else "failed")
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)

    click.echo(f"[tempad] run={run_id} branch={branch_name} mode={resolved_mode} exit_code={exit_code}")
    if exit_code != 0:
        raise SystemExit(exit_code)


@main.command("log")
@click.option("--run", "run_id", default=None, help="Run ID to inspect (defaults to latest).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def log_cmd(run_id: str | None, as_json: bool) -> None:
    """Display step tree and branches for a run."""
    engine = TemPadEngine(Path.cwd())
    rid = run_id or _latest_run_id(engine)
    run = engine.db.get_run(rid)
    if run is None:
        raise click.ClickException(f"Run '{rid}' not found.")

    branches_data = []
    for br in engine.db.list_branches(rid):
        steps = engine.db.list_steps(rid, br["id"])
        branches_data.append({**br, "steps": steps})

    if as_json:
        click.echo(json.dumps({"run": run, "branches": branches_data}))
        return

    click.echo(f"Run: {run['id']} ({run['name']}) [{run['status']}]")
    for br in branches_data:
        fork_info = f" (forked at step {br['fork_step']})" if br["fork_step"] is not None else ""
        click.echo(f"  Branch: {br['name']} [{br['id']}]{fork_info}")
        for st in br["steps"]:
            click.echo(
                f"    step {st['step_num']}: {st['id']} ({st['action_type']}) sha={st['git_sha'][:10]}"
            )


@main.command("diff")
@click.argument("step_a")
@click.argument("step_b")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def diff_cmd(step_a: str, step_b: str, as_json: bool) -> None:
    """Show unified git diff between two step IDs."""
    engine = TemPadEngine(Path.cwd())
    try:
        output = engine.diff_steps(step_a, step_b)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps({"step_a": step_a, "step_b": step_b, "diff": output}))
        return
    click.echo(output, nl=False)


@main.command("branch-diff")
@click.argument("branch_a")
@click.argument("branch_b")
@click.option("--run", "run_id", default=None, help="Run ID (defaults to latest).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def branch_diff_cmd(branch_a: str, branch_b: str, run_id: str | None, as_json: bool) -> None:
    """Show behavioral diff (steps, actions, tokens, latency, files) between two branches."""
    engine = TemPadEngine(Path.cwd())
    rid = run_id or _latest_run_id(engine)
    try:
        report = diff_branches(engine, rid, branch_a, branch_b)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report))
        return
    click.echo(format_branch_diff(report), nl=False)


@main.command("rewind")
@click.option("--step", "step_num", required=True, type=int, help="Target step number.")
@click.option("--branch", default="main", show_default=True, help="Branch name.")
@click.option("--run", "run_id", default=None, help="Run ID (defaults to latest).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def rewind_cmd(step_num: int, branch: str, run_id: str | None, as_json: bool) -> None:
    """Restore workspace to the snapshot captured at a given step."""
    engine = TemPadEngine(Path.cwd())
    rid = run_id or _latest_run_id(engine)
    try:
        step = engine.rewind(rid, step_num, branch=branch)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps({"run_id": rid, "branch": branch, "step": step}))
        return
    click.echo(f"Rewound {rid} ({branch}) to step {step['step_num']} sha={step['git_sha'][:10]}")


@main.command("fork")
@click.option("--from-step", "from_step", required=True, type=int, help="Step number to fork from.")
@click.option("--name", "new_branch_name", required=True, help="Name for the new branch.")
@click.option("--parent", "parent_branch", default="main", show_default=True, help="Parent branch.")
@click.option("--run", "run_id", default=None, help="Run ID (defaults to latest).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def fork_cmd(
    from_step: int,
    new_branch_name: str,
    parent_branch: str,
    run_id: str | None,
    as_json: bool,
) -> None:
    """Fork a new branch from a historical step."""
    engine = TemPadEngine(Path.cwd())
    rid = run_id or _latest_run_id(engine)
    try:
        forked = engine.fork(
            rid,
            from_step=from_step,
            new_branch_name=new_branch_name,
            parent_branch=parent_branch,
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps({"run_id": rid, "from_step": from_step, **forked}))
        return
    click.echo(
        f"Forked branch '{forked['branch']['name']}' ({forked['branch']['id']}) from step {from_step}"
    )


@main.command("export")
@click.option("--run", "run_id", required=True, help="Run ID to export.")
@click.option("--out", "output_path", required=True, help="Output .tempad file path.")
def export_cmd(run_id: str, output_path: str) -> None:
    """Export a run into a hermetic .tempad zip archive."""
    try:
        out = export_bundle(run_id, output_path, workspace_dir=Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Exported bundle to {out}")


@main.command("import")
@click.argument("bundle_path")
@click.option("--dir", "target_dir", required=True, help="Target workspace directory.")
def import_cmd(bundle_path: str, target_dir: str) -> None:
    """Import a .tempad archive into a target workspace directory."""
    try:
        manifest = _import_bundle(bundle_path, target_dir)
    except (FileNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Imported run {manifest['run']['id']} into {Path(target_dir).resolve()}")


@main.command("test")
@click.argument("bundle_path")
@click.option(
    "--assert-file",
    "assert_files",
    multiple=True,
    help="Relative path expected to exist after offline replay.",
)
@click.option("--max-steps", default=None, type=int, help="Maximum allowed step count.")
@click.option(
    "--allow-unsafe-sql",
    is_flag=True,
    default=False,
    help="Allow executing raw .sql dumps from trusted bundles via psql.",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def test_cmd(
    bundle_path: str,
    assert_files: tuple[str, ...],
    max_steps: int | None,
    allow_unsafe_sql: bool,
    as_json: bool,
) -> None:
    """Replay a .tempad bundle offline in CI and assert invariants."""
    result = run_bundle_tests(
        bundle_path,
        assert_files=list(assert_files),
        max_steps=max_steps,
        allow_unsafe_sql=allow_unsafe_sql,
    )
    if as_json:
        click.echo(json.dumps(result))
        if not result["ok"]:
            raise SystemExit(1)
        return
    if result["ok"]:
        click.echo(
            f"PASS run={result['run_id']} branch={result['branch']} steps={result['step_count']}"
        )
        return
    for err in result["errors"]:
        click.echo(f"FAIL: {err}", err=True)
    raise SystemExit(1)


@main.command("demo")
def demo_cmd() -> None:
    """Run a self-contained demo (fail, rewind, fork, diff, export)."""
    res = run_demo(output_dir=Path.cwd())
    click.echo(res["formatted_diff"], nl=False)
    click.echo(f"Exported bundle: {res['bundle_path']}")


@main.command("undo")
def undo_cmd() -> None:
    """Undo the most recent rewind and restore the previous workspace state."""
    engine = TemPadEngine(Path.cwd())
    try:
        data = engine.undo()
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Undid rewind to step {data['step_num']} on branch {data['branch_name']}")


@main.command("ui")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host.")
@click.option("--port", default=8788, show_default=True, type=int, help="Bind port.")
def ui_cmd(host: str, port: int) -> None:
    """Launch the interactive local TemPad Timeline Viewer."""
    app = create_viewer_app(Path.cwd())
    click.echo(f"TemPad UI running at http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="warning")


@main.command("mcp")
@click.option("--dir", "workspace_dir", default=".", show_default=True, help="Workspace directory.")
def mcp_cmd(workspace_dir: str) -> None:
    """Start the zero-dependency stdio MCP server for AI agents."""
    serve_stdio(Path(workspace_dir))


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 3)


@main.command("status")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON.")
def status_cmd(as_json: bool) -> None:
    """Show active run/branch, snapshot backend, run count, and .tempad/ disk usage."""
    ws = Path.cwd()
    tempad_dir = ws / ".tempad"
    if not tempad_dir.exists():
        data = {"initialized": False, "head": None, "backend": None, "total_runs": 0, "size_mb": 0.0}
        if as_json:
            click.echo(json.dumps(data))
        else:
            click.echo("TemPad is not initialized in this directory. Run `tempad init`.")
        return

    engine = TemPadEngine(ws)
    head = engine.get_head()
    total_runs = len(engine.db.list_runs())
    size_mb = _dir_size_mb(tempad_dir)
    data = {
        "initialized": True,
        "head": head,
        "backend": engine.snapshotter.name,
        "total_runs": total_runs,
        "size_mb": size_mb,
    }
    if as_json:
        click.echo(json.dumps(data))
        return
    click.echo(f"Backend: {data['backend']}")
    click.echo(f"Total runs: {total_runs}")
    click.echo(f"Disk usage: {size_mb:.3f} MB")
    if head:
        click.echo(f"HEAD: run={head['run_id']} branch={head['branch_name']}")
    else:
        click.echo("HEAD: none")


@main.command("clean")
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip confirmation prompt.")
def clean_cmd(yes: bool) -> None:
    """Remove .tempad/ data directory from the current workspace."""
    tempad_dir = Path.cwd() / ".tempad"
    if not tempad_dir.exists():
        click.echo("Nothing to clean (.tempad/ does not exist).")
        return
    size_mb = _dir_size_mb(tempad_dir)
    if not yes and not click.confirm(f"Remove .tempad/ ({size_mb:.3f} MB)?"):
        click.echo("Aborted.")
        return
    def _force_remove(func, path, _exc) -> None:
        os.chmod(path, stat.S_IWRITE)
        func(path)

    gc.collect()
    shutil.rmtree(tempad_dir, onexc=_force_remove)
    click.echo(f"Removed .tempad/ (freed {size_mb:.3f} MB).")


if __name__ == "__main__":
    main()
