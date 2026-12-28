"""Hermetic .tempad bundle export and import."""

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


def export_bundle(
    run_id: str,
    output_path: Path | str,
    workspace_dir: Path | str = ".",
) -> Path:
    """Export a run's tape, manifest, and shadow git bundle into a .tempad zip archive."""
    ws = Path(workspace_dir).resolve()
    tempad_dir = ws / ".tempad"
    db_path = tempad_dir / "tempad.db"
    git_dir = tempad_dir / "shadow.git"

    if not db_path.exists():
        raise FileNotFoundError(f"TemPad database not found: {db_path}")
    if not git_dir.exists():
        raise FileNotFoundError(f"Shadow git repo not found: {git_dir}")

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
        "format_version": "1.0",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "run": run,
        "branch_count": len(branches),
        "step_count": len(steps),
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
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

        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

        with zipfile.ZipFile(out, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(manifest_path, arcname="manifest.json")
            zf.write(db_path, arcname="tape.sqlite")
            zf.write(git_bundle_path, arcname="workspace.bundle")

    return out.resolve()


def import_bundle(bundle_path: Path | str, target_dir: Path | str) -> dict[str, Any]:
    """Extract a .tempad archive and restore .tempad/tempad.db and .tempad/shadow.git."""
    bundle = Path(bundle_path).resolve()
    if not bundle.exists():
        raise FileNotFoundError(f"Bundle not found: {bundle}")

    target = Path(target_dir).resolve()
    tempad_dir = target / ".tempad"
    tempad_dir.mkdir(parents=True, exist_ok=True)
    db_dest = tempad_dir / "tempad.db"
    git_dest = tempad_dir / "shadow.git"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        with zipfile.ZipFile(bundle, mode="r") as zf:
            zf.extractall(tmp)

        manifest = json.loads((tmp / "manifest.json").read_text(encoding="utf-8"))
        shutil.copy2(tmp / "tape.sqlite", db_dest)

        if git_dest.exists():
            shutil.rmtree(git_dest)

        subprocess.run(
            ["git", "clone", "--bare", str(tmp / "workspace.bundle"), str(git_dest)],
            cwd=str(target),
            capture_output=True,
            text=True,
            check=True,
            shell=False,
        )

    return manifest
