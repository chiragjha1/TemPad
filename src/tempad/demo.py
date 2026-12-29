"""Built-in TemPad demo runner (works after pip install without examples/)."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from tempad.bundle import export_bundle
from tempad.diff import diff_branches, format_branch_diff
from tempad.engine import BranchVariant, TemPadEngine


def run_demo(output_dir: Path | str | None = None) -> dict[str, Any]:
    """Run an end-to-end demo: fail on step 3, rewind to step 2, fork 2 branches, diff, export."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        ws = Path(tmpdir)
        target = ws / "migration.sql"
        engine = TemPadEngine(ws)
        started = engine.start_run("auth-migration-demo")
        run_id = started["run"]["id"]

        target.write_text("CREATE TABLE users (id INT PRIMARY KEY);\n", encoding="utf-8")
        engine.record_step("write_schema", {"file": "migration.sql"})

        target.write_text(
            "CREATE TABLE users (id INT PRIMARY KEY, email TEXT NOT NULL);\n",
            encoding="utf-8",
        )
        engine.record_step("add_email", {"file": "migration.sql"})

        target.write_text("DROP TABLE users;\n", encoding="utf-8")
        engine.record_step("bad_migration", {"error": "hallucinated drop"})

        engine.rewind(run_id, step_num=2, branch="main")
        variants = [
            BranchVariant(name="fix-jwt", model_override="claude-sonnet-4"),
            BranchVariant(name="fix-session", model_override="gpt-4.1"),
        ]
        engine.fork_parallel(run_id, from_step=2, variants=variants, parent_branch="main")

        br_fix = engine.db.get_branch_by_name(run_id, "fix-jwt")
        assert br_fix is not None
        target.write_text(
            "CREATE TABLE users (id INT PRIMARY KEY, email TEXT NOT NULL, jwt_sub TEXT);\n",
            encoding="utf-8",
        )
        engine.record_step("add_jwt_sub", {"status": "ok"}, run_id=run_id, branch_id=br_fix["id"])

        report = diff_branches(engine, run_id, "main", "fix-jwt")
        out_dir = Path(output_dir).resolve() if output_dir is not None else ws
        bundle_path = export_bundle(run_id, out_dir / "demo_run.tempad", workspace_dir=ws)
        return {
            "run_id": run_id,
            "diff_report": report,
            "formatted_diff": format_branch_diff(report),
            "bundle_path": str(bundle_path),
        }
