import zipfile
from pathlib import Path

from tempad.bundle import export_bundle, import_bundle
from tempad.engine import TemPadEngine
from tempad.snapshot import ShadowSnapshotter


def test_export_and_import_bundle(tmp_path: Path) -> None:
    src = tmp_path / "src_ws"
    dst = tmp_path / "dst_ws"
    src.mkdir()
    dst.mkdir()

    engine = TemPadEngine(src)
    started = engine.start_run("bundle-test")
    run_id = started["run"]["id"]

    (src / "data.txt").write_text("hello bundle\n", encoding="utf-8")
    step1 = engine.record_step("write", {"file": "data.txt"})

    bundle_path = export_bundle(run_id, tmp_path / "bug_142", workspace_dir=src)
    assert bundle_path.suffix == ".tempad"
    assert bundle_path.exists()

    with zipfile.ZipFile(bundle_path, "r") as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "tape.sqlite", "workspace.bundle"}.issubset(names)

    manifest = import_bundle(bundle_path, dst)
    assert manifest["run"]["id"] == run_id
    assert (dst / ".tempad" / "tempad.db").exists()
    assert (dst / ".tempad" / "shadow.git").exists()

    # Restore step1 inside the imported workspace
    snap = ShadowSnapshotter(dst)
    snap.restore(step1["git_sha"])
    assert (dst / "data.txt").read_text(encoding="utf-8") == "hello bundle\n"
