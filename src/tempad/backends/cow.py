"""OS-native Copy-on-Write (CoW) snapshot backend with graceful shadow-git fallback."""

from __future__ import annotations

import difflib
import platform
import shutil
import subprocess
import uuid
from pathlib import Path

from tempad.backends.base import SnapshotBackend, is_ignored_path, load_ignore_patterns
from tempad.backends.shadow_git import ShadowGitBackend


def is_cow_supported() -> bool:
    """Return True on Linux/macOS where cp reflink/clonefile is available."""
    return platform.system() in {"Linux", "Darwin"}


class CoWSnapshotBackend(SnapshotBackend):
    """Uses OS-native CoW copy on Linux/macOS and falls back to ShadowGit on Windows."""

    name = "cow"

    def __init__(self, workspace_dir: Path | str) -> None:
        super().__init__(workspace_dir)
        self.tempad_dir = self.workspace_dir / ".tempad"
        self.snapshots_dir = self.tempad_dir / "cow_snapshots"
        self._system = platform.system()
        self._fallback: ShadowGitBackend | None = (
            ShadowGitBackend(self.workspace_dir) if not is_cow_supported() else None
        )

    def init(self, workspace_dir: Path | str | None = None) -> Path:
        if workspace_dir is not None:
            self.workspace_dir = Path(workspace_dir).resolve()
            self.tempad_dir = self.workspace_dir / ".tempad"
            self.snapshots_dir = self.tempad_dir / "cow_snapshots"
            if self._fallback is not None:
                self._fallback = ShadowGitBackend(self.workspace_dir)

        if self._fallback is not None:
            return self._fallback.init(self.workspace_dir)

        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        return self.snapshots_dir

    def _copy_file_cow(self, src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if self._system == "Darwin":
            res = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True, shell=False)
            if res.returncode == 0:
                return
        elif self._system == "Linux":
            res = subprocess.run(
                ["cp", "--reflink=auto", str(src), str(dst)], capture_output=True, shell=False
            )
            if res.returncode == 0:
                return
        shutil.copy2(src, dst)

    def capture(self, step_label: str) -> str:
        if self._fallback is not None:
            return self._fallback.capture(step_label)

        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        snap_id = f"cow_{uuid.uuid4().hex[:12]}"
        snap_root = self.snapshots_dir / snap_id
        snap_root.mkdir(parents=True, exist_ok=True)

        patterns = load_ignore_patterns(self.workspace_dir)
        for item in self.workspace_dir.rglob("*"):
            rel = item.relative_to(self.workspace_dir)
            if is_ignored_path(rel, patterns):
                continue
            if item.is_file():
                self._copy_file_cow(item, snap_root / rel)
        return snap_id

    def restore(self, snapshot_id: str) -> None:
        if self._fallback is not None:
            self._fallback.restore(snapshot_id)
            return

        snap_root = self.snapshots_dir / snapshot_id
        if not snap_root.exists():
            raise FileNotFoundError(f"CoW snapshot not found: {snapshot_id}")

        patterns = load_ignore_patterns(self.workspace_dir)
        for item in list(self.workspace_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(self.workspace_dir)
            if is_ignored_path(rel, patterns):
                continue
            item.unlink()

        for item in snap_root.rglob("*"):
            if item.is_file():
                rel = item.relative_to(snap_root)
                self._copy_file_cow(item, self.workspace_dir / rel)

    def diff(self, snapshot_a: str, snapshot_b: str) -> str:
        if self._fallback is not None:
            return self._fallback.diff(snapshot_a, snapshot_b)

        root_a = self.snapshots_dir / snapshot_a
        root_b = self.snapshots_dir / snapshot_b
        files_a = {p.relative_to(root_a) for p in root_a.rglob("*") if p.is_file()}
        files_b = {p.relative_to(root_b) for p in root_b.rglob("*") if p.is_file()}

        chunks: list[str] = []
        for rel in sorted(files_a | files_b):
            pa = root_a / rel
            pb = root_b / rel
            lines_a = pa.read_text(encoding="utf-8", errors="replace").splitlines(True) if pa.exists() else []
            lines_b = pb.read_text(encoding="utf-8", errors="replace").splitlines(True) if pb.exists() else []
            chunks.extend(
                difflib.unified_diff(
                    lines_a,
                    lines_b,
                    fromfile=f"a/{rel.as_posix()}",
                    tofile=f"b/{rel.as_posix()}",
                )
            )
        return "".join(chunks)
