"""Hermetic .tempad bundle export and import (supports Shadow-Git, CoW, and DB snapshots)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tempad.db import TemPadDB


def _detect_backend(tempad_dir: Path) -> str:
    config_path = tempad_dir / "config.json"
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            if "backend" in cfg:
                return str(cfg["backend"])
        except Exception:
            pass
    if (tempad_dir / "shadow.git").exists():
        return "git"
    if (tempad_dir / "cow_snapshots").exists():
        return "cow"
    return "git"


def _export_filtered_db(src_db: TemPadDB, run_id: str, dst_path: Path) -> None:
    """Create a fresh SQLite DB containing only rows belonging to run_id."""
    dst_db = TemPadDB(dst_path)
    run = src_db.get_run(run_id)
    if run is None:
        raise ValueError(f"Run '{run_id}' not found")
    branches = src_db.list_branches(run_id)
    steps = src_db.list_steps(run_id)
    calls = []
    for st in steps:
        calls.extend(src_db.list_llm_calls(st["id"]))

    conn = dst_db.connect()
    try:
        conn.execute(
            "INSERT INTO runs (id, name, created_at, status) VALUES (?, ?, ?, ?)",
            (run["id"], run["name"], run["created_at"], run["status"]),
        )
        for br in branches:
            conn.execute(
                """
                INSERT INTO branches (id, run_id, name, parent_branch_id, fork_step, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    br["id"],
                    br["run_id"],
                    br["name"],
                    br["parent_branch_id"],
                    br["fork_step"],
                    br["created_at"],
                ),
            )
        for st in steps:
            conn.execute(
                """
                INSERT INTO steps (id, run_id, branch_id, step_num, action_type, git_sha, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    st["id"],
                    st["run_id"],
                    st["branch_id"],
                    st["step_num"],
                    st["action_type"],
                    st["git_sha"],
                    st["metadata_json"],
                    st["created_at"],
                ),
            )
        for c in calls:
            conn.execute(
                """
                INSERT INTO llm_calls (
                    id, step_id, provider, endpoint, request_hash,
                    request_json, response_json, status_code, latency_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c["id"],
                    c["step_id"],
                    c["provider"],
                    c["endpoint"],
                    c["request_hash"],
                    c["request_json"],
                    c["response_json"],
                    c["status_code"],
                    c["latency_ms"],
                ),
            )
        conn.commit()
    finally:
        conn.close()


def export_bundle(
    run_id: str,
    output_path: Path | str,
    workspace_dir: Path | str = ".",
) -> Path:
    """Export a run's tape, manifest, workspace snapshots, and DB snapshots into a .tempad zip."""
    ws = Path(workspace_dir).resolve()
    tempad_dir = ws / ".tempad"
    db_path = tempad_dir / "tempad.db"
    git_dir = tempad_dir / "shadow.git"
    cow_dir = tempad_dir / "cow_snapshots"
    db_snap_dir = tempad_dir / "db_snapshots"

    if not db_path.exists():
        raise FileNotFoundError(f"TemPad database not found: {db_path}")
    if not git_dir.exists() and not cow_dir.exists():
        raise FileNotFoundError(f"No snapshot store found in {tempad_dir}")

    backend_name = _detect_backend(tempad_dir)
    db = TemPadDB(db_path)
    run = db.get_run(run_id)
    if run is None:
        raise ValueError(f"Run '{run_id}' not found")

    branches = db.list_branches(run_id)
    steps = db.list_steps(run_id)

    out = Path(output_path)
    if out.suffix != ".tempad":
        out = out.with_suffix(".tempad")
    out.parent.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "format_version": "1.1",
        "backend": backend_name,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "run": run,
        "branch_count": len(branches),
        "step_count": len(steps),
    }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

        filtered_db_path = tmp / "tape.sqlite"
        _export_filtered_db(db, run_id, filtered_db_path)

        with zipfile.ZipFile(out, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(manifest_path, arcname="manifest.json")

            if git_dir.exists():
                git_bundle_path = tmp / "workspace.bundle"
                sha_map: dict[str, str] = {}
                temp_refs: list[str] = []
                for idx, st in enumerate(steps):
                    old_sha = st["git_sha"]
                    if old_sha in sha_map:
                        continue
                    tree_res = subprocess.run(
                        ["git", f"--git-dir={git_dir}", "rev-parse", f"{old_sha}^{{tree}}"],
                        cwd=str(ws),
                        capture_output=True,
                        text=True,
                        check=True,
                        shell=False,
                    )
                    tree_sha = tree_res.stdout.strip()
                    # Create parentless commit so earlier runs' history is never bundled
                    new_res = subprocess.run(
                        [
                            "git",
                            "-c",
                            "user.name=tempad",
                            "-c",
                            "user.email=tempad@local",
                            f"--git-dir={git_dir}",
                            "commit-tree",
                            tree_sha,
                            "-m",
                            f"{run_id}:step-{st['step_num']}",
                        ],
                        cwd=str(ws),
                        capture_output=True,
                        text=True,
                        check=True,
                        shell=False,
                    )
                    new_sha = new_res.stdout.strip()
                    sha_map[old_sha] = new_sha
                    ref_name = f"refs/heads/tempad-export-{idx}"
                    subprocess.run(
                        ["git", f"--git-dir={git_dir}", "update-ref", ref_name, new_sha],
                        cwd=str(ws),
                        capture_output=True,
                        text=True,
                        check=True,
                        shell=False,
                    )
                    temp_refs.append(ref_name)

                # Rewrite exported tape.sqlite steps.git_sha to match the isolated commits
                if sha_map:
                    dst_db = TemPadDB(filtered_db_path)
                    conn = dst_db.connect()
                    try:
                        for old_sha, new_sha in sha_map.items():
                            conn.execute(
                                "UPDATE steps SET git_sha = ? WHERE git_sha = ?",
                                (new_sha, old_sha),
                            )
                        conn.commit()
                    finally:
                        conn.close()
                    # Re-write tape.sqlite into the zip
                try:
                    subprocess.run(
                        [
                            "git",
                            f"--git-dir={git_dir}",
                            "bundle",
                            "create",
                            str(git_bundle_path),
                            *temp_refs,
                        ],
                        cwd=str(ws),
                        capture_output=True,
                        text=True,
                        check=True,
                        shell=False,
                    )
                finally:
                    for ref_name in temp_refs:
                        subprocess.run(
                            ["git", f"--git-dir={git_dir}", "update-ref", "-d", ref_name],
                            cwd=str(ws),
                            capture_output=True,
                            text=True,
                            check=False,
                            shell=False,
                        )
                zf.write(git_bundle_path, arcname="workspace.bundle")
            zf.write(filtered_db_path, arcname="tape.sqlite")
            if not git_dir.exists() and cow_dir.exists():
                for item in cow_dir.rglob("*"):
                    if item.is_file():
                        arc = "cow_snapshots/" + item.relative_to(cow_dir).as_posix()
                        zf.write(item, arcname=arc)

            if db_snap_dir.exists():
                for item in db_snap_dir.rglob("*"):
                    if item.is_file():
                        arc = "db_snapshots/" + item.relative_to(db_snap_dir).as_posix()
                        zf.write(item, arcname=arc)

    return out.resolve()


def import_bundle(bundle_path: Path | str, target_dir: Path | str) -> dict[str, Any]:
    """Extract a .tempad archive and restore DB, config, and workspace/DB snapshots."""
    bundle = Path(bundle_path).resolve()
    if not bundle.exists():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    target = Path(target_dir).resolve()
    tempad_dir = target / ".tempad"
    tempad_dir.mkdir(parents=True, exist_ok=True)
    db_dest = tempad_dir / "tempad.db"
    git_dest = tempad_dir / "shadow.git"
    cow_dest = tempad_dir / "cow_snapshots"
    db_snap_dest = tempad_dir / "db_snapshots"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        with zipfile.ZipFile(bundle, mode="r") as zf:
            zf.extractall(tmp)

        manifest = json.loads((tmp / "manifest.json").read_text(encoding="utf-8"))
        backend_name = str(manifest.get("backend", "git"))
        shutil.copy2(tmp / "tape.sqlite", db_dest)
        (tempad_dir / "config.json").write_text(
            json.dumps({"backend": backend_name}, indent=2),
            encoding="utf-8",
        )

        git_bundle = tmp / "workspace.bundle"
        cow_src = tmp / "cow_snapshots"
        if git_bundle.exists():
            if git_dest.exists():
                shutil.rmtree(git_dest)
            subprocess.run(
                ["git", "clone", "--bare", str(git_bundle), str(git_dest)],
                cwd=str(target),
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )
        elif cow_src.exists():
            if cow_dest.exists():
                shutil.rmtree(cow_dest)
            shutil.copytree(cow_src, cow_dest)

        db_snap_src = tmp / "db_snapshots"
        if db_snap_src.exists():
            if db_snap_dest.exists():
                shutil.rmtree(db_snap_dest)
            shutil.copytree(db_snap_src, db_snap_dest)

    return manifest
