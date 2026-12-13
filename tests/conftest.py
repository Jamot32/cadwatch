"""Shared fixtures. Tests are plain pytest: drive coroutines with asyncio.run, no async plugin."""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

from cadwatch.config import load_config


@pytest.fixture
def project(tmp_path: Path):
    """Factory: project(files={"parts/a.py": "..."}, toml="...") -> Config for a temp project.

    The default cadwatch.toml watches parts/**/*.py, builds parts/*.py with this interpreter and a
    short timeout. Pass `toml` to replace it entirely.
    """

    def make(files: dict[str, str] | None = None, toml: str | None = None):
        root = tmp_path / "proj"
        root.mkdir(exist_ok=True)
        if toml is None:
            toml = f"""
                [project]
                name = "test-project"
                [watch]
                paths = ["parts/**/*.py", "lib/**/*.py"]
                debounce_ms = 50
                [build]
                entries = ["parts/*.py"]
                command = [{sys.executable!r}, "{{entry}}"]
                timeout_s = 20
            """
        (root / "cadwatch.toml").write_text(textwrap.dedent(toml))
        for rel, text in (files or {}).items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(text))
        return load_config(root)

    return make
