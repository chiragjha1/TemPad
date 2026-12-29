"""Offline CI regression runner for .tempad bundles."""

from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path
from typing import Any

from tempad.bundle import import_bundle
from tempad.engine import TemPadEngine


def run_bundle_tests(
    bundle_path: Path | str,
    assert_files: list[str] | None = None,
    max_steps: int | None = None,
    allow_unsafe_sql: bool = False,
) -> dict[str, Any]:
    """Import a .tempad bundle offline, restore final state, and validate assertions."""
    errors: list[str] = []

    # Reject bundles containing raw .sql dumps unless explicitly allowed
    if not allow_unsafe_sql:
        with zipfile.ZipFile(bundle_path, mode="r") as zf:
            sql_entries = [name for name in zf.namelist() if name.lower().endswith(".sql")]
            if sql_entries:
                return {
                    "ok": False,
                    "run_id": None,
                    "branch": None,
                    "step_count": 0,
                    "errors": [
                        f"Blocked untrusted SQL dump(s) in bundle ({', '.join(sql_entries)}). "
                        "Pass --allow-unsafe-sql only if you trust the bundle source."
                    ],
                }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        target = Path(tmpdir)
        manifest = import_bundle(bundle_path, target)
        run_id = manifest["run"]["id"]

        engine = TemPadEngine(target)
        branches = engine.db.list_branches(run_id)
        if not branches:
            errors.append(f"No branches found for run '{run_id}'")
            return {"ok": False, "run_id": run_id, "step_count": 0, "errors": errors}

        main_branch = next((b for b in branches if b["name"] == "main"), branches[0])
        steps = engine.db.list_steps(run_id, main_branch["id"])
        step_count = len(steps)

        if max_steps is not None and step_count > max_steps:
            errors.append(f"Step count {step_count} exceeds max_steps={max_steps}")

        if steps:
            last_sha = steps[-1]["git_sha"]
            engine.snapshotter.restore(last_sha)
            engine.db_snapshotter.restore(last_sha, allow_unsafe_sql=allow_unsafe_sql)

        for rel_file in assert_files or []:
            candidate = target / rel_file
            if not candidate.exists():
                errors.append(f"Expected file missing after replay: {rel_file}")

        return {
            "ok": len(errors) == 0,
            "run_id": run_id,
            "branch": main_branch["name"],
            "step_count": step_count,
            "errors": errors,
        }
