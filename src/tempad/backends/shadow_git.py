"""Shadow-Git snapshot backend (cross-platform default)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from tempad.backends.base import SnapshotBackend, load_ignore_patterns


class ShadowGitBackend(SnapshotBackend):
    """Captures, restores, and diffs workspace states via a bare shadow Git repo."""

    name = "git"

    def __init__(self, workspace_dir: Path | str) -> None:
        super().__init__(workspace_dir)
        self.tempad_dir = self.workspace_dir / ".tempad"
        self.git_dir = self.tempad_dir / "shadow.git"

    def _run_git(self, args: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
        cmd = [
            "git",
            "-c",
            "core.autocrlf=false",
            f"--git-dir={self.git_dir}",
            f"--work-tree={self.workspace_dir}",
            *args,
        ]
        return subprocess.run(
            cmd,
            cwd=str(self.workspace_dir),
            capture_output=True,
            text=True,
            check=check,
            shell=False,
        )

    def _sync_excludes(self) -> None:
        exclude_file = self.git_dir / "info" / "exclude"
        exclude_file.parent.mkdir(parents=True, exist_ok=True)
        patterns = load_ignore_patterns(self.workspace_dir)
        exclude_file.write_text("\n".join(patterns) + "\n", encoding="utf-8")

    def init(self, workspace_dir: Path | str | None = None) -> Path:
        if workspace_dir is not None:
            self.workspace_dir = Path(workspace_dir).resolve()
            self.tempad_dir = self.workspace_dir / ".tempad"
            self.git_dir = self.tempad_dir / "shadow.git"

        self.tempad_dir.mkdir(parents=True, exist_ok=True)
        if not self.git_dir.exists():
            subprocess.run(
                ["git", "init", "--bare", str(self.git_dir)],
                cwd=str(self.workspace_dir),
                capture_output=True,
                text=True,
                check=True,
                shell=False,
            )

        self._sync_excludes()
        return self.git_dir

    def capture(self, step_label: str) -> str:
        if not self.git_dir.exists():
            self.init()
        else:
            self._sync_excludes()
        self._run_git(["add", "-A"])
        self._run_git(
            [
                "-c",
                "user.name=tempad",
                "-c",
                "user.email=tempad@local",
                "commit",
                "--allow-empty",
                "-m",
                step_label,
            ]
        )
        sha = self._run_git(["rev-parse", "HEAD"]).stdout.strip()
        # Pin every captured commit to a ref so git reset --hard during rewind never orphans it
        self._run_git(["update-ref", f"refs/tempad/steps/{sha}", sha])
        return sha

    def restore(self, snapshot_id: str) -> None:
        self._run_git(["reset", "--hard", snapshot_id])
        self._run_git(["clean", "-fd", "-e", ".tempad/", "-e", ".git/"])

    def diff(self, snapshot_a: str, snapshot_b: str) -> str:
        return self._run_git(["diff", snapshot_a, snapshot_b]).stdout
