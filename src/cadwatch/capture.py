"""The backend half of the capture protocol (CONTRACT.md, "Capture protocol").

The other half is shim/cadwatch_capture.py, which runs inside the user's CAD environment.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .config import Config

SHIM_DIR = Path(__file__).parent / "shim"
MANIFEST = "manifest.jsonl"
GEOMETRY_SUFFIXES = (".stl", ".obj", ".3mf", ".ply", ".glb")


def capture_env(
    entry: str, capture_dir: Path, base: dict[str, str] | None = None
) -> dict[str, str]:
    """The environment for one entry's subprocess, built on `base` (default os.environ).

    Sets CADWATCH_CAPTURE_DIR and CADWATCH_ENTRY, prepends SHIM_DIR to PYTHONPATH (keeping what was
    there), and sets PYTHONUNBUFFERED=1 so output streams line by line.
    """
    env = dict(os.environ if base is None else base)
    old = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{SHIM_DIR}{os.pathsep}{old}" if old else str(SHIM_DIR)
    env["CADWATCH_CAPTURE_DIR"] = str(capture_dir)
    env["CADWATCH_ENTRY"] = entry
    env["PYTHONUNBUFFERED"] = "1"
    return env


def read_manifest(capture_dir: Path) -> list[dict]:
    """The items of capture_dir/manifest.jsonl, in call order. A missing file gives [].

    Each item is the manifest line's dict. "kind" is "part", "step" or "note"; lines with another
    kind, lines that are not JSON objects, and blank lines are skipped. For "part" and "step" the
    item gets "path": the absolute Path of its "file". The script is untrusted input: an item whose
    file is missing, is not a regular file directly inside capture_dir (no "..", no absolute path,
    no symlink out), or has a suffix outside GEOMETRY_SUFFIXES is skipped.
    """
    try:
        text = (capture_dir / MANIFEST).read_text(encoding="utf-8", errors="replace")
    except OSError:  # missing, or not a readable file
        return []
    # the engine's temp dir may be reached through a symlink (macOS /var -> /private/var)
    directory = capture_dir.resolve()
    items = []
    for line in text.split("\n"):
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):  # blank, malformed, cut short by a crash, too deep
            continue
        if not isinstance(item, dict) or item.get("kind") not in ("part", "step", "note"):
            continue
        if item["kind"] != "note":
            name = item.get("file")
            if not isinstance(name, str) or not name:
                continue
            try:
                path = (directory / name).resolve()
                ok = path.parent == directory and path.is_file()
            except (OSError, ValueError, RuntimeError):  # a NUL byte in the name, a symlink loop
                continue
            if not ok or path.suffix.lower() not in GEOMETRY_SUFFIXES:
                continue
            item["path"] = path
        items.append(item)
    return items


def outputs_signature(config: Config) -> dict[str, tuple[int, int]]:
    """{relative path: (mtime_ns, size)} for every file matching capture.outputs.

    {} with no globs.
    """
    # shortcut: misses a same-size rewrite within one mtime tick; hash contents if that bites
    signature = {}
    for rel in config.output_files() if config.outputs else []:
        try:
            st = (config.root / rel).stat()
        except OSError:  # deleted since the listing
            continue
        signature[rel] = (st.st_mtime_ns, st.st_size)
    return signature


def changed_outputs(config: Config, before: dict[str, tuple[int, int]]) -> list[str]:
    """The output files that are new or whose signature changed since `before`, sorted.

    This is "modified during the run", done by comparing signatures rather than against a start
    time, so a coarse filesystem mtime cannot miss or double-count a file.
    """
    return sorted(rel for rel, sig in outputs_signature(config).items() if before.get(rel) != sig)
