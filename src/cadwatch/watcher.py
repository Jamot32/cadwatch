"""File watching: debounced change sets from watchfiles, handed to the engine."""

from __future__ import annotations

import asyncio

from .engine import Engine


async def watch(engine: Engine, stop: asyncio.Event | None = None) -> None:
    """Watch engine.config.root until cancelled (or `stop` is set) and call
    engine.files_changed(paths) once per quiet period.

    - Uses watchfiles.awatch on the root, recursive. Its `step` is the quiet period: pass
      step=config.debounce_ms so a batch is delivered only after that long with no new event, and
      a generous `debounce` (its cap on one batch) so a constant stream of writes still builds.
    - Paths are made relative to the (resolved) root, posix style, and kept only when
      config.is_watched(rel). That drops ignored files and the temp files of atomic saves, and
      keys on final paths: an editor's write-temp-then-rename shows up as the target path.
    - Deletions count as changes too.
    """
    raise NotImplementedError
