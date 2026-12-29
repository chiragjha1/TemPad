import json
import sys
from pathlib import Path

from click.testing import CliRunner

from tempad.cli import main


def test_cli_workflow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    res_init = runner.invoke(main, ["init", "--backend", "git"])
    assert res_init.exit_code == 0
    assert (tmp_path / ".tempad" / "shadow.git").exists()

    script = tmp_path / "agent.py"
    script.write_text(
        "from pathlib import Path\nPath('out.txt').write_text('hello cli\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )

    res_run = runner.invoke(
        main,
        ["run", "--name", "cli-test", "--port", "18787", "--", sys.executable, str(script)],
    )
    assert res_run.exit_code == 0, res_run.output
    assert (tmp_path / "out.txt").read_text(encoding="utf-8") == "hello cli\n"

    res_log = runner.invoke(main, ["log"])
    assert res_log.exit_code == 0
    assert "cli-test" in res_log.output
    assert "step 0:" in res_log.output
    assert "step 1:" in res_log.output

    # Extract run_id from "Run: <run_id> ..."
    run_id = res_log.output.splitlines()[0].split()[1]

    bundle_file = tmp_path.parent / f"{tmp_path.name}_out.tempad"
    res_export = runner.invoke(main, ["export", "--run", run_id, "--out", str(bundle_file)])
    assert res_export.exit_code == 0
    assert bundle_file.exists()

    import_dir = tmp_path / "imported"
    res_import = runner.invoke(main, ["import", str(bundle_file), "--dir", str(import_dir)])
    assert res_import.exit_code == 0
    assert (import_dir / ".tempad" / "tempad.db").exists()
    assert (import_dir / ".tempad" / "shadow.git").exists()

    res_rewind = runner.invoke(main, ["rewind", "--step", "0", "--branch", "main"])
    assert res_rewind.exit_code == 0
    assert not (tmp_path / "out.txt").exists()

    res_fork = runner.invoke(main, ["fork", "--from-step", "0", "--name", "branch-b"])
    assert res_fork.exit_code == 0
    assert "branch-b" in res_fork.output

    # --json flags
    j_log = json.loads(runner.invoke(main, ["log", "--json"]).output)
    assert j_log["run"]["id"] == run_id
    assert len(j_log["branches"]) >= 2

    j_rewind = json.loads(
        runner.invoke(main, ["rewind", "--step", "0", "--branch", "main", "--json"]).output
    )
    assert j_rewind["step"]["step_num"] == 0

    j_fork = json.loads(
        runner.invoke(main, ["fork", "--from-step", "0", "--name", "branch-c", "--json"]).output
    )
    assert j_fork["branch"]["name"] == "branch-c"

    res_test = runner.invoke(main, ["test", str(bundle_file), "--max-steps", "10", "--json"])
    assert res_test.exit_code == 0, f"exit={res_test.exit_code} out={res_test.output!r} exc={res_test.exception!r}"
    j_test = json.loads(res_test.output)
    assert j_test["ok"] is True

    # Actionable errors
    bad_br = runner.invoke(main, ["rewind", "--step", "0", "--branch", "missing"])
    assert bad_br.exit_code != 0
    assert "Available branches:" in bad_br.output

    bad_st = runner.invoke(main, ["rewind", "--step", "99", "--branch", "main"])
    assert bad_st.exit_code != 0
    assert "Valid steps:" in bad_st.output

    # Built-in demo command
    res_demo = runner.invoke(main, ["demo"])
    assert res_demo.exit_code == 0
    assert "Branch Diff: main vs fix-jwt" in res_demo.output

    # Branch continuation via --continue appends onto forked branch-c
    script2 = tmp_path / "agent2.py"
    script2.write_text(
        "from pathlib import Path\nPath('cont.txt').write_text('forked\\n', encoding='utf-8')\n",
        encoding="utf-8",
    )
    res_cont = runner.invoke(
        main,
        ["run", "--continue", "--port", "18788", "--", sys.executable, str(script2)],
    )
    assert res_cont.exit_code == 0, res_cont.output
    assert "branch=branch-c" in res_cont.output
    assert "mode=AUTO" in res_cont.output
    j_log2 = json.loads(runner.invoke(main, ["log", "--json"]).output)
    br_c = next(b for b in j_log2["branches"] if b["name"] == "branch-c")
    assert len(br_c["steps"]) == 2

    # status --json and clean --yes
    j_status = json.loads(runner.invoke(main, ["status", "--json"]).output)
    assert j_status["initialized"] is True
    assert j_status["head"]["branch_name"] == "branch-c"
    assert j_status["total_runs"] >= 1

    res_clean = runner.invoke(main, ["clean", "--yes"])
    assert res_clean.exit_code == 0
    assert not (tmp_path / ".tempad").exists()
