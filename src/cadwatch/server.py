"""The local HTTP server: the API and events of CONTRACT.md, plus the built UI at "/"."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import sys
import webbrowser
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import diffing, watcher
from .engine import Engine, ReadOnly
from .events import CLOSED, format_sse

logger = logging.getLogger("cadwatch")
SERVER_FILE = "server.json"  # in the store directory: {"pid", "host", "port"} of the running server
MAX_BODY = 16 * 1024
SEQ = re.compile(r"[0-9]{1,15}")
INT = re.compile(r"-?[0-9]{1,15}")
ERROR_CODES = {
    400: "bad_request",
    404: "not_found",
    405: "method_not_allowed",
    409: "read_only",  # the only conflict this API reports
    413: "payload_too_large",
}
PLACEHOLDER = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>cadwatch</title></head>
<body style="font-family: system-ui, sans-serif; max-width: 40rem; margin: 3rem auto">
<h1>cadwatch is running, the UI is not built yet</h1>
<p>To build the UI, run this in the cadwatch repository, then restart cadwatch:</p>
<pre>cd web &amp;&amp; npm ci &amp;&amp; npm run build</pre>
<p>The API works already: <a href="/api/session">/api/session</a>,
<a href="/api/snapshots">/api/snapshots</a>.</p>
</body>
</html>
"""


def ui_dir() -> Path | None:
    """Where the built UI is: web/dist of a repo checkout, else the packaged cadwatch/static,
    else None (the app then serves a small "UI not built yet" page at "/")."""
    here = Path(__file__).resolve()
    for directory in (here.parents[2] / "web" / "dist", here.parent / "static"):
        if (directory / "index.html").is_file():
            return directory
    return None


def create_app(
    engine: Engine, ui: Path | None = None, *, ping_s: float = 15.0, local_only: bool = True
) -> Starlette:
    """The Starlette app. `ui` overrides ui_dir() (tests).

    ping_s: seconds of silence on the event stream before a ": ping" comment.
    local_only: refuse requests whose Host is not a loopback name (DNS rebinding); serve() passes
    False when it binds a non-loopback address.
    """
    store = engine.store
    ui = ui or ui_dir()

    def seq_of(request: Request) -> int:
        raw = request.path_params["seq"]
        return int(raw) if SEQ.fullmatch(raw) else 0  # seq 0 never exists: unknown, so 404

    def snapshot_of(request: Request) -> dict:
        snapshot = store.snapshot(seq_of(request))
        if snapshot is None:
            raise HTTPException(404, f"no snapshot {request.path_params['seq']}")
        return snapshot

    async def session(request: Request) -> JSONResponse:
        return JSONResponse(engine.session())

    async def snapshots(request: Request) -> JSONResponse:
        after, limit = _int_arg(request, "after", 0), _int_arg(request, "limit", 500)
        if after < 0 or not 1 <= limit <= 10000:
            raise HTTPException(400, "after must be an integer >= 0, limit one from 1 to 10000")
        return JSONResponse(
            {"snapshots": store.summaries(after, limit), "latest_seq": store.latest_seq}
        )

    async def snapshot(request: Request) -> JSONResponse:
        return JSONResponse(snapshot_of(request))

    async def diff(request: Request) -> JSONResponse:
        body = diffing.snapshot_diff(store, seq_of(request), _int_arg(request, "against", None))
        if body is None:
            raise HTTPException(404, "no such snapshot")
        return JSONResponse(body)

    async def source(request: Request) -> PlainTextResponse:
        path = request.query_params.get("path")
        if path is None:
            raise HTTPException(400, "the path parameter is required")
        snapshot = snapshot_of(request)
        # never touch the filesystem with the path: look it up, then read the blob by its hash
        listed = next((f for f in snapshot["files"] if f["path"] == path), None)
        data = store.read_blob(listed["hash"], "src") if listed else None
        if data is None:
            raise HTTPException(404, f"{path} is not in snapshot {snapshot['seq']}")
        return PlainTextResponse(data)

    async def build_log(request: Request) -> PlainTextResponse:
        text = store.log(seq_of(request))
        if text is None:
            raise HTTPException(404, f"no log for snapshot {request.path_params['seq']}")
        return PlainTextResponse(text)

    async def blob(request: Request) -> FileResponse:
        path = store.blob_path(request.path_params["hash"], "glb")
        if path is None:
            raise HTTPException(404, "no such blob")
        return FileResponse(
            path,
            media_type="model/gltf-binary",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    async def rebuild(request: Request) -> JSONResponse:
        data = await _json_object(request)
        entries = data.get("entries")
        if "entries" in data and not (
            isinstance(entries, list) and entries and all(isinstance(e, str) for e in entries)
        ):
            raise HTTPException(400, "entries must be a non-empty list of entry paths")
        try:
            engine.request_rebuild(entries)
        except ReadOnly:
            raise HTTPException(409, "this server only serves stored snapshots") from None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return JSONResponse({"queued": True}, 202)

    async def notes(request: Request) -> JSONResponse:
        data = await _json_object(request)
        text, author = data.get("text"), data.get("author", "agent")
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000:
            raise HTTPException(400, "text must be a string of 1 to 2000 characters")
        if not isinstance(author, str) or not 1 <= len(author.strip()) <= 64:
            raise HTTPException(400, "author must be a string of 1 to 64 characters")
        try:
            engine.add_note(text.strip(), author.strip())
        except ReadOnly:
            raise HTTPException(409, "this server only serves stored snapshots") from None
        return JSONResponse({"attached_to": "next"}, 201)

    async def events(request: Request) -> StreamingResponse:
        async def stream():
            # subscribed inside the generator: one that never starts has no finally to unsubscribe
            queue = engine.bus.subscribe()
            try:
                yield format_sse(engine.bus.next_id(), "hello", engine.session())
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), ping_s)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if event is CLOSED:
                        return
                    yield format_sse(*event)
            finally:
                engine.bus.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def placeholder(request: Request) -> HTMLResponse:
        return HTMLResponse(PLACEHOLDER)

    api = [
        Route("/session", session),
        Route("/snapshots", snapshots),
        Route("/snapshots/{seq}", snapshot),
        Route("/snapshots/{seq}/diff", diff),
        Route("/snapshots/{seq}/source", source),
        Route("/snapshots/{seq}/log", build_log),
        Route("/blobs/{hash}.glb", blob),
        Route("/rebuild", rebuild, methods=["POST"]),
        Route("/notes", notes, methods=["POST"]),
        Route("/events", events),
    ]
    return Starlette(
        # a Mount, so an unknown /api path is a JSON 404 rather than a lookup in the UI files
        routes=[
            Mount("/api", routes=api),
            Mount("/", StaticFiles(directory=ui, html=True)) if ui else Route("/", placeholder),
        ],
        middleware=[Middleware(_guard, local_only=local_only)],
        exception_handlers={HTTPException: _http_error, Exception: _internal_error},
    )


def _error(status: int, code: str, message: str, headers=None) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status, headers)


async def _http_error(request: Request, exc: HTTPException) -> JSONResponse:
    code = ERROR_CODES.get(exc.status_code, "http_error")
    return _error(exc.status_code, code, exc.detail, exc.headers)


async def _internal_error(request: Request, exc: Exception) -> JSONResponse:
    return _error(500, "internal_error", "internal server error, see the cadwatch output")


def _int_arg(request: Request, name: str, default: int | None) -> int | None:
    raw = request.query_params.get(name)
    if raw is None:
        return default
    if not INT.fullmatch(raw):
        raise HTTPException(400, f"{name} must be an integer")
    return int(raw)


async def _json_object(request: Request) -> dict:
    """The request body as a JSON object, {} when empty. At most MAX_BODY bytes."""
    size = request.headers.get("content-length")
    if size is not None and not SEQ.fullmatch(size):
        raise HTTPException(400, "invalid Content-Length")
    too_big = HTTPException(413, f"the request body is limited to {MAX_BODY} bytes")
    if size is not None and int(size) > MAX_BODY:
        raise too_big
    body = b""
    async for chunk in request.stream():  # counted, because Content-Length may lie or be absent
        body += chunk
        if len(body) > MAX_BODY:
            raise too_big
    if not body:
        return {}
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):  # not JSON, not UTF-8, or nested too deep
        raise HTTPException(400, "the request body is not valid JSON") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "the request body must be a JSON object")
    return data


def _hostname(url: str) -> str | None:
    """The lowercase host name of a URL, without port or IPv6 brackets; None when malformed."""
    try:
        return urlsplit(url).hostname
    except ValueError:  # an unclosed "[", say
        return None


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:  # a name, or None
        return False


def _guard(app, local_only: bool):
    """ASGI middleware against DNS rebinding (a foreign Host) and cross-site POSTs (a foreign
    Origin): this server shows source code, and its POSTs change what gets built."""

    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            host = _hostname("//" + headers.get("host", ""))
            origin = headers.get("origin")
            if local_only and not _loopback(host):
                response = _error(403, "forbidden_host", "this server only answers to localhost")
                return await response(scope, receive, send)
            if scope["method"] == "POST" and origin is not None:
                name = _hostname(origin)
                if not name or not (_loopback(name) or name == host):
                    response = _error(403, "forbidden_origin", "cross-site requests are refused")
                    return await response(scope, receive, send)
        await app(scope, receive, send)

    return guarded


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, engine: Engine) -> None:
        super().__init__(config)
        self._engine = engine
        self._loop = asyncio.get_running_loop()

    def handle_exit(self, sig, frame) -> None:
        # Not uvicorn's own: that records the signal and re-raises it once the server stops, and a
        # re-raised SIGTERM would kill the process before serve() has cleaned up.
        if self.should_exit and sig == signal.SIGINT:
            self.force_exit = True
        self.should_exit = True
        # open event streams would hold up uvicorn's graceful shutdown: end them now
        self._loop.call_soon_threadsafe(self._engine.bus.close)


def _report(task: asyncio.Future) -> None:
    # a background task that dies would otherwise go unnoticed until shutdown
    if not task.cancelled() and task.exception() is not None:
        logger.error(
            "cadwatch: %s stopped", task.get_coro().__qualname__, exc_info=task.exception()
        )


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OSError as e:
        if e.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)):
            raise
        raise OSError(
            f"port {port} is already in use on {host}: stop the other server, "
            "or pick another port with --port"
        ) from None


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

    Writes <store>/server.json, starts uvicorn, the engine worker (engine.run()),
    engine.start() and the watcher (the last three only when `watch` and not engine.read_only),
    then `extra(engine)` as a task (the demo's scripted agent). On exit, by Ctrl-C or SIGTERM,
    even with SSE clients connected: stops the tasks (killing a running build's process group),
    closes the event bus and removes server.json. Raises OSError with a clear message when the
    port is taken.

    Returns normally after Ctrl-C or SIGTERM: the signal is handled, not re-raised.
    """
    sock = _listen(host, port)  # before the try: a failed start must not remove another's file
    port = sock.getsockname()[1]  # the real one when port was 0
    local = _loopback(host)
    config = uvicorn.Config(
        create_app(engine, local_only=local),
        log_level="warning",
        access_log=False,
        lifespan="off",
        timeout_graceful_shutdown=1,  # a backstop: the event streams end when the bus closes
    )
    server = _Server(config, engine)
    server_file = engine.store.directory / SERVER_FILE
    watching = watch and not engine.read_only
    tasks = []
    try:
        server_file.write_text(json.dumps({"pid": os.getpid(), "host": host, "port": port}))
        if watching:
            tasks.append(asyncio.ensure_future(engine.run()))
            tasks.append(asyncio.ensure_future(watcher.watch(engine)))
            engine.start()
        if extra:
            tasks.append(asyncio.ensure_future(extra(engine)))
        for task in tasks:
            task.add_done_callback(_report)
        url = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
        globs = dict.fromkeys(engine.config.watch_paths + engine.config.entry_globs)
        what = "watching " + ", ".join(globs) if watching else "read-only: serving stored snapshots"
        print(f"cadwatch: {engine.config.name} at {url}\n  {what}", file=sys.stderr)
        if not local:
            print(
                f"WARNING: listening on {host}, so anyone on your network can see your models "
                "and your source code. Use --host 127.0.0.1 to keep them on this machine.",
                file=sys.stderr,
            )
        if open_browser:
            webbrowser.open(url)
        await server.serve(sockets=[sock])
    finally:
        # the synchronous part first: a second Ctrl-C may cancel us at the first await
        engine.bus.close()
        server_file.unlink(missing_ok=True)
        sock.close()
        for task in tasks:
            task.cancel()  # a cancelled engine worker kills a running build's process group
        await asyncio.gather(*tasks, return_exceptions=True)
