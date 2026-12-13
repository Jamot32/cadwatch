"""The local HTTP server: the API and events of CONTRACT.md, plus the built UI at "/"."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import json
import logging
import mimetypes
import os
import re
import signal
import socket
import sys
import threading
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

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

logger = logging.getLogger("cadwatch")
SERVER_FILE = "server.json"  # in the store directory: {"pid", "host", "port"} of the writing server
LOCK_FILE = "lock"  # in the store directory: held by the one server that writes to the store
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
    False when it binds a non-loopback address, and then IP addresses and this machine's own
    names pass.
    """
    store = engine.store
    ui = ui or ui_dir()
    # Windows takes these from the registry, which can say text/plain: browsers then refuse the UI
    for ext in (".js", ".mjs", ".css"):
        mimetypes.add_type("text/css" if ext == ".css" else "text/javascript", ext)

    def seq_of(request: Request) -> int:
        raw = request.path_params["seq"]
        return int(raw) if SEQ.fullmatch(raw) else 0  # seq 0 never exists: unknown, so 404

    def snapshot_of(request: Request) -> dict:
        snapshot = store.snapshot(seq_of(request))
        if snapshot is None:
            raise HTTPException(404, f"no snapshot {request.path_params['seq']}")
        return snapshot

    async def session(request: Request) -> JSONResponse:
        return _JSON(engine.session())

    async def snapshots(request: Request) -> JSONResponse:
        after, limit = _int_arg(request, "after", 0), _int_arg(request, "limit", 500)
        if after < 0 or not 1 <= limit <= 10000:
            raise HTTPException(400, "after must be an integer >= 0, limit one from 1 to 10000")
        return _JSON({"snapshots": store.summaries(after, limit), "latest_seq": store.latest_seq})

    async def snapshot(request: Request) -> JSONResponse:
        return _JSON(snapshot_of(request))

    async def diff(request: Request) -> JSONResponse:
        body = diffing.snapshot_diff(store, seq_of(request), _int_arg(request, "against", None))
        if body is None:
            raise HTTPException(404, "no such snapshot")
        return _JSON(body)

    async def source(request: Request) -> PlainTextResponse:
        path = request.query_params.get("path", "")
        snapshot = snapshot_of(request)
        # never touch the filesystem with the path: look it up, then read the blob by its hash
        listed = next((f for f in snapshot["files"] if f["path"] == path), None)
        data = store.read_blob(listed["hash"], "src") if listed else None
        if data is None:
            raise HTTPException(404, f"{path!r} is not in snapshot {snapshot['seq']}")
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
        return _JSON({"queued": True}, 202)

    async def notes(request: Request) -> JSONResponse:
        data = await _json_object(request)
        text, author = data.get("text"), data.get("author", "agent")
        if not isinstance(text, str) or not 1 <= len(text) <= 2000 or not text.strip():
            raise HTTPException(400, "text must be a string of 1 to 2000 characters, not blank")
        if not isinstance(author, str) or not 1 <= len(author.strip()) <= 64:
            raise HTTPException(400, "author must be a string of 1 to 64 characters")
        try:
            engine.add_note(text.strip(), author.strip())
        except ReadOnly:
            raise HTTPException(409, "this server only serves stored snapshots") from None
        return _JSON({"attached_to": "next"}, 201)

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


class _JSON(JSONResponse):
    """JSON that survives text that is not valid Unicode: a lone surrogate, from a file name or an
    echoed request, is sent as "?" instead of failing the response."""

    def render(self, content) -> bytes:
        text = json.dumps(content, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return text.encode("utf-8", "replace")


def _error(status: int, code: str, message: str, headers=None) -> JSONResponse:
    return _JSON({"error": code, "message": message}, status, headers)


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


def _own_names() -> set[str]:
    """The names this machine answers to in network mode, lowercase: localhost, the host name,
    and its first label with and without .local (mDNS), as "box.lan" is also "box.local"."""
    name = socket.gethostname().lower().removesuffix(".")
    short = name.split(".")[0]
    return {"localhost", name, short, short + ".local"} if short else {"localhost"}


def _ip_or_own_name(host: str | None, names: set[str]) -> bool:
    if host is None:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:  # a name
        return host.removesuffix(".") in names


def _guard(app, local_only: bool):
    """ASGI middleware against DNS rebinding (a foreign Host) and cross-site POSTs (a foreign
    Origin): this server shows source code, and its POSTs change what gets built.

    A rebinding site's requests carry the site's own name as Host, so in network mode only IP
    addresses and this machine's own names pass."""
    names = _own_names()

    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            host = _hostname("//" + headers.get("host", ""))
            origin = headers.get("origin")
            if not (_loopback(host) if local_only else _ip_or_own_name(host, names)):
                # never the host name itself: a rebinding site can read this answer
                where = "localhost" if local_only else "IP addresses and this machine's name"
                response = _error(403, "forbidden_host", f"this server only answers to {where}")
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


def _printable(text: str) -> str:
    """text without control characters, so a cloned project's names can't drive the terminal."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _url(host: str, port: int) -> str:
    """A URL a browser can open for a server bound to host: an any-address bind means loopback."""
    host = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _read_server_file(path: Path) -> dict:
    """server.json, or {} when it is missing or not readable."""
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return info if isinstance(info, dict) else {}


def _lock(directory: Path):
    """Lock the store for this server's life, so it has one writer. Returns the open lock file;
    raises OSError when another server holds it."""
    if fcntl is None:
        # shortcut: no store lock on Windows, so two servers there can share a store and overwrite
        # each other's snapshots; lock with msvcrt.locking when Windows users report it
        return None
    lock = open(directory / LOCK_FILE, "a")  # held open until serve() ends
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except BlockingIOError:  # held
        lock.close()
    except OSError as e:  # a filesystem without locks: some network and virtual-machine shares
        lock.close()
        logger.warning("cannot lock %s (%s): running without the one-writer guard", directory, e)
        return None
    info = _read_server_file(directory / SERVER_FILE)
    host, port = info.get("host"), info.get("port")
    where = f" at {_url(host, port)}" if isinstance(host, str) and isinstance(port, int) else ""
    raise OSError(_printable(f"another cadwatch server is already using {directory}{where}"))


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OSError as e:
        if e.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)):
            raise
        raise OSError(
            f"port {port} is already in use on {host}: stop the other server, or if it serves "
            "another project, pick a free port with --port"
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

    Unless engine.read_only, locks the store (one writer per store) and writes
    <store>/server.json. Starts uvicorn, the engine worker (engine.run()), engine.start() and the
    watcher (the last three only when `watch` and not engine.read_only), then `extra(engine)` as a
    task (the demo's scripted agent). On exit, by Ctrl-C, SIGTERM or SIGHUP, even with SSE clients
    connected: stops the tasks (killing a running build's process group), closes the event bus,
    removes server.json if it still names this process and releases the lock. Raises OSError
    with a clear message when another server uses the store or the port is taken.

    Returns normally after Ctrl-C, SIGTERM or SIGHUP: the signal is handled, not re-raised.
    """
    writer = not engine.read_only
    # before the port, so a second server for this project is told why, whatever its port
    lock = _lock(engine.store.directory) if writer else None
    try:
        sock = _listen(host, port)
    except BaseException:
        if lock:
            lock.close()
        raise
    # the bound address and the real port: `cadwatch note` only sends to an IP address
    bound, port = sock.getsockname()[:2]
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
        if writer:
            server_file.write_text(json.dumps({"pid": os.getpid(), "host": bound, "port": port}))
        if watching:
            tasks.append(asyncio.ensure_future(engine.run()))
            tasks.append(asyncio.ensure_future(watcher.watch(engine)))
            engine.start()
        if extra:
            tasks.append(asyncio.ensure_future(extra(engine)))
        for task in tasks:
            task.add_done_callback(_report)
        url = _url(host, port)
        globs = dict.fromkeys(engine.config.watch_paths + engine.config.entry_globs)
        what = "watching " + ", ".join(globs) if watching else "read-only: serving stored snapshots"
        name, what = _printable(engine.config.name), _printable(what)
        print(f"cadwatch: {name} at {url}\n  {what}", file=sys.stderr)
        if not local:
            names = ", ".join(sorted(_own_names() - {"localhost"}))
            print(
                f"WARNING: listening on {host}, so anyone on your network can see your models "
                "and your source code. Use --host 127.0.0.1 to keep them on this machine. "
                f"Other machines must open it by IP address{' or as ' + names if names else ''}: "
                "other host names, such as a VPN or proxy name, are refused.",
                file=sys.stderr,
            )
        if open_browser:
            webbrowser.open(url)
        # A closed terminal (SIGHUP) stops the server like SIGTERM, which uvicorn alone would not;
        # left alone under nohup (SIG_IGN), and off the main thread, where signals can't be handled
        hup = getattr(signal, "SIGHUP", None)  # not on Windows
        main = threading.current_thread() is threading.main_thread()
        if hup and main and signal.getsignal(hup) == signal.SIG_DFL:
            asyncio.get_running_loop().add_signal_handler(hup, server.handle_exit, hup, None)
        await server.serve(sockets=[sock])
    finally:
        # the synchronous part first: a second Ctrl-C may cancel us at the first await
        engine.bus.close()
        if writer and _read_server_file(server_file).get("pid") == os.getpid():
            server_file.unlink(missing_ok=True)
        sock.close()
        for task in tasks:
            task.cancel()  # a cancelled engine worker kills a running build's process group
        await asyncio.gather(*tasks, return_exceptions=True)
        if lock:  # last: until the tasks have stopped, they may still write to the store
            lock.close()
