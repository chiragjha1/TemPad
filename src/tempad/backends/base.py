"""Abstract base interface and shared ignore helpers for TemPad snapshot backends."""

from __future__ import annotations

import fnmatch
from abc import ABC, abstractmethod
from pathlib import Path

DEFAULT_IGNORES: list[str] = [
    ".tempad/",
    ".git/",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    ".venv/",
    "venv/",
    "node_modules/",
    "__pycache__/",
    "*.pyc",
    ".pytest_cache/",
    "dist/",
    "build/",
    ".next/",
    "target/",
]


def load_ignore_patterns(workspace_dir: Path | str) -> list[str]:
    """Return DEFAULT_IGNORES plus non-empty, non-comment lines from .tempadignore."""
    patterns = list(DEFAULT_IGNORES)
    ignore_file = Path(workspace_dir) / ".tempadignore"
    if ignore_file.exists():
        for raw in ignore_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and line not in patterns:
                patterns.append(line)
    return patterns


def is_ignored_path(rel_path: Path, patterns: list[str]) -> bool:
    """Return True if a relative path matches any ignore pattern."""
    posix = rel_path.as_posix()
    parts = rel_path.parts
    for pat in patterns:
        if pat.endswith("/"):
            dir_name = pat.rstrip("/")
            if dir_name in parts:
                return True
        elif fnmatch.fnmatch(rel_path.name, pat) or fnmatch.fnmatch(posix, pat):
            return True
    return False


class SnapshotBackend(ABC):
    """Pluggable workspace snapshot backend."""

    name: str = "base"

    def __init__(self, workspace_dir: Path | str) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()

    @abstractmethod
    def init(self, workspace_dir: Path | str | None = None) -> Path:
        """Initialize snapshot storage for the workspace."""

    @abstractmethod
    def capture(self, step_label: str) -> str:
        """Capture current workspace state and return its snapshot identifier."""

    @abstractmethod
    def restore(self, snapshot_id: str) -> None:
        """Restore workspace state to the given snapshot identifier."""

    @abstractmethod
    def diff(self, snapshot_a: str, snapshot_b: str) -> str:
        """Return unified diff text between two snapshot identifiers."""
