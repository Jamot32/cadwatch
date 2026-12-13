"""`cadwatch replay-git`: rebuild a project's git history into a separate store."""

from __future__ import annotations

from pathlib import Path


def run(root: Path, rev_range: str | None, max_commits: int, store_dir: Path) -> int:
    """Build every commit in the range that touched watched paths, oldest first, into store_dir.
    Returns the exit status. Never touches the user's working tree or index."""
    raise NotImplementedError
