"""Pluggable snapshot backend factory."""

from __future__ import annotations

from pathlib import Path

from tempad.backends.base import SnapshotBackend
from tempad.backends.cow import CoWSnapshotBackend, is_cow_supported
from tempad.backends.db_snapshot import DatabaseSnapshotter
from tempad.backends.shadow_git import ShadowGitBackend


def get_backend(workspace_dir: Path | str, backend: str = "auto") -> SnapshotBackend:
    """Resolve snapshot backend by name: 'auto', 'cow', or 'git'."""
    mode = backend.lower()
    if mode == "git":
        return ShadowGitBackend(workspace_dir)
    if mode == "cow":
        return CoWSnapshotBackend(workspace_dir)
    if mode == "auto":
        return CoWSnapshotBackend(workspace_dir) if is_cow_supported() else ShadowGitBackend(workspace_dir)
    raise ValueError(f"Unknown snapshot backend: {backend!r}. Expected 'auto', 'cow', or 'git'.")


__all__ = [
    "SnapshotBackend",
    "ShadowGitBackend",
    "CoWSnapshotBackend",
    "DatabaseSnapshotter",
    "get_backend",
    "is_cow_supported",
]
