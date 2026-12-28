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

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

        with zipfile.ZipFile(out, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(manifest_path, arcname="manifest.json")
            zf.write(db_path, arcname="tape.sqlite")

            if git_dir.exists():
                git_bundle_path = tmp / "workspace.bundle"
                subprocess.run(
                    [
                        "git",
                        f"--git-dir={git_dir}",
                        "bundle",
                        "create",
                        str(git_bundle_path),
                        "--all",
                    ],
                    cwd=str(ws),
                    capture_output=True,
                    text=True,
                    check=True,
                    shell=False,
                )
                zf.write(git_bundle_path, arcname="workspace.bundle")
            elif cow_dir.exists():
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
