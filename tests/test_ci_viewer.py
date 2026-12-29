from pathlib import Path

from fastapi.testclient import TestClient

from tempad.bundle import export_bundle
from tempad.ci import run_bundle_tests
from tempad.engine import TemPadEngine
from tempad.viewer import create_viewer_app


def test_ci_runner_and_viewer_api(tmp_path: Path) -> None:
    engine = TemPadEngine(tmp_path)
    started = engine.start_run("ci-viewer-test")
    run_id = started["run"]["id"]

    (tmp_path / "result.txt").write_text("ok\n", encoding="utf-8")
    s1 = engine.record_step("write", {"file": "result.txt"})

    bundle_path = export_bundle(run_id, tmp_path / "regression.tempad", workspace_dir=tmp_path)

    passed = run_bundle_tests(bundle_path, assert_files=["result.txt"], max_steps=5)
    assert passed["ok"] is True

    failed = run_bundle_tests(bundle_path, assert_files=["missing.txt"], max_steps=1)
    assert failed["ok"] is False
    assert len(failed["errors"]) == 2

    app = create_viewer_app(tmp_path)
    with TestClient(app) as client:
        html = client.get("/")
        assert html.status_code == 200
        assert "TemPad Timeline Viewer" in html.text

        runs = client.get("/api/runs").json()
        assert len(runs["runs"]) == 1

        detail = client.get(f"/api/runs/{run_id}").json()
        assert detail["run"]["id"] == run_id
        assert len(detail["branches"][0]["steps"]) == 2

        diff_resp = client.get(f"/api/diff/{started['step']['id']}/{s1['id']}")
        assert diff_resp.status_code == 200
        assert "+ok" in diff_resp.json()["diff"]


def test_ci_runner_blocks_untrusted_sql_dump(tmp_path: Path) -> None:
    import zipfile

    engine = TemPadEngine(tmp_path)
    started = engine.start_run("sql-rce-test")
    run_id = started["run"]["id"]
    bundle_path = export_bundle(run_id, tmp_path / "unsafe.tempad", workspace_dir=tmp_path)

    with zipfile.ZipFile(bundle_path, mode="a") as zf:
        zf.writestr("db_snapshots/s0/postgres.sql", "\\! echo pwned\n")

    res = run_bundle_tests(bundle_path)
    assert res["ok"] is False
    assert any("Blocked untrusted SQL" in e for e in res["errors"])
