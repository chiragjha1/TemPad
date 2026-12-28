from pathlib import Path

from tempad.snapshot import ShadowSnapshotter


def test_snapshot_capture_restore_diff(tmp_path: Path) -> None:
    snap = ShadowSnapshotter(tmp_path)
    git_dir = snap.init(tmp_path)
    assert git_dir.exists()
    assert (tmp_path / ".tempad").exists()

    # Step 0: empty workspace
    sha0 = snap.capture("step-0")
    assert len(sha0) == 40

    # Step 1: add file
    target = tmp_path / "hello.txt"
    target.write_text("hello v1\n", encoding="utf-8")
    sha1 = snap.capture("step-1")
    assert sha1 != sha0

    # Step 2: modify file and add untracked file later
    target.write_text("hello v2\n", encoding="utf-8")
    extra = tmp_path / "extra.txt"
    extra.write_text("temp\n", encoding="utf-8")
    sha2 = snap.capture("step-2")

    diff_text = snap.diff(sha1, sha2)
    assert "-hello v1" in diff_text
    assert "+hello v2" in diff_text

    # Add an untracked file and restore to sha1
    untracked = tmp_path / "untracked.tmp"
    untracked.write_text("should be removed\n", encoding="utf-8")
    marker = tmp_path / ".tempad" / "keep.txt"
    marker.write_text("keep\n", encoding="utf-8")

    snap.restore(sha1)
    assert target.read_text(encoding="utf-8") == "hello v1\n"
    assert not extra.exists()
    assert not untracked.exists()
    assert marker.exists()
    assert (tmp_path / ".tempad" / "shadow.git").exists()
