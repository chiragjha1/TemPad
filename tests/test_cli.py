import sys
from pathlib import Path

from click.testing import CliRunner

from tempad.cli import main


def test_cli_workflow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    res_init = runner.invoke(main, ["init"])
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

    res_rewind = runner.invoke(main, ["rewind", "--step", "0", "--branch", "main"])
    assert res_rewind.exit_code == 0
    assert not (tmp_path / "out.txt").exists()

    res_fork = runner.invoke(main, ["fork", "--from-step", "0", "--name", "branch-b"])
    assert res_fork.exit_code == 0
    assert "branch-b" in res_fork.output

    bundle_file = tmp_path / "out.tempad"
    res_export = runner.invoke(main, ["export", "--run", run_id, "--out", str(bundle_file)])
    assert res_export.exit_code == 0
    assert bundle_file.exists()

    import_dir = tmp_path / "imported"
    res_import = runner.invoke(main, ["import", str(bundle_file), "--dir", str(import_dir)])
    assert res_import.exit_code == 0
    assert (import_dir / ".tempad" / "tempad.db").exists()
    assert (import_dir / ".tempad" / "shadow.git").exists()
