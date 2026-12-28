"""Backward-compatible wrapper around ShadowGitBackend."""

from __future__ import annotations

from tempad.backends.shadow_git import ShadowGitBackend as ShadowSnapshotter

__all__ = ["ShadowSnapshotter"]
