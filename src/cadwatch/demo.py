"""The built-in demo: a scripted "agent" that builds a bracket in about a dozen saves."""

from __future__ import annotations

from pathlib import Path


def run(
    speed: float = 1.0,
    export: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 7878,
    open_browser: bool = False,
) -> int:
    """`cadwatch demo`. With `export`, run headless as fast as possible and write the fixture layout
    of CONTRACT.md there; otherwise serve the live demo until interrupted. Returns the exit status."""
    raise NotImplementedError
