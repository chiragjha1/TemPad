"""Abstract base interface for pluggable TemPad snapshot backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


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
