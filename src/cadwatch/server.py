"""The local HTTP server: the API and events of CONTRACT.md, plus the built UI at "/"."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

from starlette.applications import Starlette

from .engine import Engine

SERVER_FILE = "server.json"  # in the store directory: {"pid", "host", "port"} of the running server
MAX_BODY = 16 * 1024


def ui_dir() -> Path | None:
    """Where the built UI is: web/dist of a repo checkout, else the packaged cadwatch/static,
    else None (the app then serves a small "UI not built yet" page at "/")."""
    raise NotImplementedError


def create_app(engine: Engine, ui: Path | None = None) -> Starlette:
    """The Starlette app. `ui` overrides ui_dir() (tests)."""
    raise NotImplementedError


async def serve(
    engine: Engine,
    host: str,
    port: int,
    *,
    watch: bool = True,
    open_browser: bool = False,
    extra: Callable[[Engine], Awaitable[None]] | None = None,
) -> None:
    """Run the server until interrupted.

    Writes <store>/server.json, starts uvicorn, the engine worker (engine.run()), engine.start()
    and the watcher (the last three only when `watch` and not engine.read_only), then `extra(engine)`
    as a task (the demo's scripted agent). On exit, by Ctrl-C or SIGTERM, even with SSE clients
    connected: stops the tasks (killing a running build's process group), closes the event bus and
    removes server.json. Raises OSError with a clear message when the port is taken.
    """
    raise NotImplementedError
