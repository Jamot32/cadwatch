"""File watching: debounced change sets from watchfiles, handed to the engine."""

from __future__ import annotations

import asyncio
import math
import time
from pathlib import Path

import watchfiles

from .config import is_ignored
from .engine import Engine


async def watch(engine: Engine, stop: asyncio.Event | None = None) -> None:
    """Watch engine.config.root until cancelled (or `stop` is set) and call
    engine.files_changed(paths) once per quiet period.

    - Uses watchfiles.awatch on the root, recursive. Its `step` is the quiet period: pass
      step=config.debounce_ms so a batch is delivered only after that long with no new event, and
      a generous `debounce` (its cap on one batch) so a constant stream of writes still builds.
    - watchfiles ends a batch when no new path shows up, so a file written again and again (a
      slow copy, chunked writes) comes in batch after batch. Batches are held and merged until no
      path in them was modified within debounce_ms, again for at most that cap.
    - Paths are made relative to the (resolved) root, posix style, and every one that is not
      ignored is handed over: files or directories (a moved directory comes as its own path),
      watched or not. engine.files_changed decides what is watched.
    - Deletions count as changes too.
    """
    config = engine.config
    step = max(config.debounce_ms, 10)  # step=0 would spin watchfiles' thread
    cap = max(10 * config.debounce_ms, 2000)
    held: set[str] = set()
    since = 0.0
    async for changes in watchfiles.awatch(
        config.root,
        watch_filter=None,  # is_ignored decides, below
        step=step,
        debounce=cap,
        stop_event=stop,
        rust_timeout=step,
        yield_on_timeout=True,  # an empty batch: held paths are looked at again when writes stop
    ):
        if not held:
            since = time.monotonic()
        held |= {
            rel
            for _, path in changes
            if (rel := _relative(path, config.root)) and not is_ignored(rel, config.ignore)
        }
        # only watched files hold a batch back: a log written without end must not delay builds
        recent = any(
            config.is_watched(rel) and _age(config.root / rel) * 1000 < config.debounce_ms
            for rel in held
        )
        if held and (not recent or (time.monotonic() - since) * 1000 >= cap):
            engine.files_changed(held)
            held = set()


def _relative(path: str, root: Path) -> str | None:
    try:
        rel = Path(path).relative_to(root).as_posix()
    except ValueError:  # outside the root
        return None
    return None if rel == "." else rel


def _age(path: Path) -> float:
    """Seconds between path's last modification and now, either way (a file server's clock may
    run ahead of ours); infinite when it is gone."""
    try:
        return abs(time.time() - path.stat().st_mtime)
    except OSError:
        return math.inf
