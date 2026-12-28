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


def test_export_and_import_cow_bundle(tmp_path: Path) -> None:
    import json
    from tempad.db import TemPadDB

    src = tmp_path / "cow_src"
    dst = tmp_path / "cow_dst"
    tempad_dir = src / ".tempad"
    (tempad_dir / "cow_snapshots" / "cow_step1").mkdir(parents=True, exist_ok=True)
    (tempad_dir / "cow_snapshots" / "cow_step1" / "hello.txt").write_text("cow data\n", encoding="utf-8")
    (tempad_dir / "config.json").write_text(json.dumps({"backend": "cow"}), encoding="utf-8")

    db = TemPadDB(tempad_dir / "tempad.db")
    run = db.create_run("cow-run")
    br = db.create_branch(run["id"], "main")
    db.create_step(run["id"], br["id"], 0, "init", "cow_step1")

    bundle = export_bundle(run["id"], tmp_path / "cow.tempad", workspace_dir=src)
    with zipfile.ZipFile(bundle, "r") as zf:
        assert "cow_snapshots/cow_step1/hello.txt" in zf.namelist()

    manifest = import_bundle(bundle, dst)
    assert manifest["backend"] == "cow"
    assert (dst / ".tempad" / "cow_snapshots" / "cow_step1" / "hello.txt").read_text(encoding="utf-8") == "cow data\n"
    assert json.loads((dst / ".tempad" / "config.json").read_text(encoding="utf-8"))["backend"] == "cow"
