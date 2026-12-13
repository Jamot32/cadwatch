"""The HTTP API (TestClient), the event stream (a real uvicorn server) and serve()'s lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import errno
import http.client
import json
import mimetypes
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
import trimesh
import uvicorn
from starlette.testclient import TestClient

import contract
from cadwatch import builder, server
from cadwatch.engine import Engine
from cadwatch.server import MAX_BODY, create_app, serve, ui_dir
from cadwatch.store import Store

BASE = "http://127.0.0.1:7878"


async def fake_run_entry(config, entry, capture_dir, on_line):
    """builder.run_entry without a subprocess: a box sized by the source, or a traceback when the
    source contains "raise"."""
    source = (config.root / entry).read_text()
    on_line("stdout", f"building {entry}")
    if "raise" in source:
        stderr = (
            "Traceback (most recent call last):\n"
            f'  File "{config.root / entry}", line 1, in <module>\n'
            "ValueError: boom\n"
        )
        on_line("stderr", "ValueError: boom")
        return builder.RunResult(entry, 1, False, 1, f"building {entry}\n{stderr}", stderr)
    trimesh.creation.box(extents=(1 + len(source) % 9, 2, 3)).export(capture_dir / "box.stl")
    manifest = [
        {"kind": "step", "label": "blank", "file": "box.stl"},
        {"kind": "part", "name": None, "file": "box.stl", "color": "#d9a441"},
    ]
    (capture_dir / "manifest.jsonl").write_text("".join(json.dumps(m) + "\n" for m in manifest))
    return builder.RunResult(entry, 0, False, 1, f"building {entry}\n", "")


@pytest.fixture
def engine(project, monkeypatch):
    """An engine with three snapshots: 1 ok, 2 an error in parts/a.py, 3 ok with parts/b.py
    deleted."""
    monkeypatch.setattr(builder, "run_entry", fake_run_entry)
    monkeypatch.setattr(server, "ui_dir", lambda: None)  # a built web/dist must not change tests
    config = project(
        files={"parts/a.py": "a = 1\n", "parts/b.py": "b = 1\n", "lib/util.py": "u = 1\n"}
    )
    engine = Engine(config, Store(config.root / ".cadwatch"))
    a, b = config.root / "parts/a.py", config.root / "parts/b.py"

    async def build():
        await engine.build("initial")
        a.write_text("raise ValueError('boom')\n")
        await engine.build("file", files=["parts/a.py"], entries=["parts/a.py"])
        a.write_text("a = 2\n")
        b.unlink()
        await engine.build("file", files=["parts/a.py", "parts/b.py"])

    asyncio.run(build())
    return engine


@pytest.fixture
def client(engine):
    return TestClient(create_app(engine), base_url=BASE)


def check_error(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    contract.check_error_body(body)
    assert body["error"] == code, body


# ---- endpoints --------------------------------------------------------------------------------


def test_session_and_snapshots(client):
    response = client.get("/api/session")
    assert response.headers["content-type"] == "application/json"
    session = response.json()
    contract.check_session(session)
    assert (session["latest_seq"], session["read_only"]) == (3, False)

    body = client.get("/api/snapshots").json()
    assert set(body) == {"snapshots", "latest_seq"} and body["latest_seq"] == 3
    for summary in body["snapshots"]:
        contract.check_summary(summary)
    assert [(s["seq"], s["status"]) for s in body["snapshots"]] == [
        (1, "ok"),
        (2, "error"),
        (3, "ok"),
    ]

    full = [client.get(f"/api/snapshots/{seq}").json() for seq in (1, 2, 3)]
    for snapshot in full:
        contract.check_snapshot(snapshot)
    assert {p["name"]: p["stale"] for p in full[1]["parts"]} == {"a/part": True, "b/part": False}
    assert full[1]["error_summary"].startswith("ValueError: boom")
    assert {f["path"]: f["status"] for f in full[2]["files"]} == {
        "lib/util.py": "unchanged",
        "parts/a.py": "modified",
        "parts/b.py": "deleted",
    }


def test_after_and_limit(client):
    def seqs(query: str) -> list[int]:
        return [s["seq"] for s in client.get("/api/snapshots" + query).json()["snapshots"]]

    assert seqs("?after=0&limit=500") == [1, 2, 3]
    assert seqs("?after=1") == [2, 3]
    assert seqs("?limit=1") == [1]
    assert seqs("?after=1&limit=1") == [2]
    assert seqs("?after=3") == []
    assert seqs("?limit=10000") == [1, 2, 3]


def test_diff(client):
    def get(query: str) -> dict:
        diff = client.get("/api/snapshots/" + query).json()
        contract.check_diff(diff)
        return diff

    default = get("3/diff")
    assert (default["from"], default["to"]) == (2, 3)
    assert [(f["path"], f["status"]) for f in default["files"]] == [
        ("parts/a.py", "modified"),
        ("parts/b.py", "deleted"),
    ]
    empty = get("3/diff?against=0")
    assert empty["from"] == 0 and {f["status"] for f in empty["files"]} == {"added"}
    assert get("3/diff?against=1")["from"] == 1
    assert get("1/diff")["from"] == 0


def test_source_and_log(client):
    def source(seq: int, path: str) -> str:
        response = client.get(f"/api/snapshots/{seq}/source", params={"path": path})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "text/plain; charset=utf-8"
        return response.text

    assert source(1, "parts/a.py") == "a = 1\n"
    assert source(2, "parts/a.py") == "raise ValueError('boom')\n"
    assert source(3, "parts/b.py") == "b = 1\n"  # deleted: its last content
    assert source(3, "lib/util.py") == "u = 1\n"

    log = client.get("/api/snapshots/2/log")
    assert log.headers["content-type"] == "text/plain; charset=utf-8"
    assert log.text.startswith("=== parts/a.py ===\n") and "ValueError: boom" in log.text


def test_blob(client, engine):
    part = client.get("/api/snapshots/1").json()["parts"][0]
    response = client.get(part["url"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "model/gltf-binary"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.content == engine.store.read_blob(part["hash"], "glb")
    assert response.content[:4] == b"glTF"


def test_rebuild_queues(client, engine, monkeypatch):
    calls = []
    monkeypatch.setattr(engine, "request_rebuild", calls.append)
    for body in (None, {}, {"entries": ["parts/a.py"]}):
        response = client.post("/api/rebuild", json=body)
        assert (response.status_code, response.json()) == (202, {"queued": True})
    assert calls == [None, None, ["parts/a.py"]]


def test_notes_reach_the_next_snapshot(client, engine):
    response = client.post("/api/notes", json={"text": "  Adding M3 holes  ", "author": "claude"})
    assert (response.status_code, response.json()) == (201, {"attached_to": "next"})
    assert client.post("/api/notes", json={"text": "and a slot"}).status_code == 201

    summary = asyncio.run(engine.build("manual"))
    assert summary["note"] == "Adding M3 holes"
    snapshot = client.get(f"/api/snapshots/{summary['seq']}").json()
    contract.check_snapshot(snapshot)
    assert [(n["author"], n["text"]) for n in snapshot["notes"]] == [
        ("claude", "Adding M3 holes"),
        ("agent", "and a slot"),
    ]


# ---- errors -----------------------------------------------------------------------------------

HUGE = "9" * 5000  # too many digits for int() on Python 3.11+

ERRORS = [
    ("GET", "/api/nope", None, 404, "not_found"),
    ("POST", "/api/nope", None, 404, "not_found"),
    ("GET", "/api/snapshots/99", None, 404, "not_found"),
    ("GET", "/api/snapshots/0", None, 404, "not_found"),
    ("GET", "/api/snapshots/-1", None, 404, "not_found"),
    ("GET", "/api/snapshots/abc", None, 404, "not_found"),
    ("GET", "/api/snapshots/1.5", None, 404, "not_found"),
    ("GET", f"/api/snapshots/{HUGE}", None, 404, "not_found"),
    ("GET", "/api/snapshots/99/log", None, 404, "not_found"),
    ("GET", "/api/snapshots/abc/log", None, 404, "not_found"),
    ("GET", "/api/snapshots/99/diff", None, 404, "not_found"),
    ("GET", "/api/snapshots/3/diff?against=99", None, 404, "not_found"),
    ("GET", "/api/snapshots/3/diff?against=-1", None, 404, "not_found"),
    ("GET", "/api/snapshots/3/diff?against=x", None, 400, "bad_request"),
    ("GET", "/api/snapshots/3/diff?against=1.0", None, 400, "bad_request"),
    ("GET", "/api/snapshots/99/source?path=parts/a.py", None, 404, "not_found"),
    ("GET", "/api/snapshots/1/source", None, 404, "not_found"),  # no path is like an unlisted one
    ("GET", "/api/snapshots?after=-1", None, 400, "bad_request"),
    ("GET", "/api/snapshots?after=x", None, 400, "bad_request"),
    ("GET", "/api/snapshots?after=1.5", None, 400, "bad_request"),
    ("GET", "/api/snapshots?after=", None, 400, "bad_request"),
    ("GET", f"/api/snapshots?after={HUGE}", None, 400, "bad_request"),
    ("GET", "/api/snapshots?limit=0", None, 400, "bad_request"),
    ("GET", "/api/snapshots?limit=10001", None, 400, "bad_request"),
    ("GET", "/api/snapshots?limit=abc", None, 400, "bad_request"),
    ("POST", "/api/session", None, 405, "method_not_allowed"),
    ("GET", "/api/rebuild", None, 405, "method_not_allowed"),
    ("DELETE", "/api/notes", None, 405, "method_not_allowed"),
    ("POST", "/api/rebuild", b"{", 400, "bad_request"),
    ("POST", "/api/rebuild", b"hello", 400, "bad_request"),
    ("POST", "/api/rebuild", b"\xff\xfe", 400, "bad_request"),
    ("POST", "/api/rebuild", b"[" * 10000, 400, "bad_request"),
    ("POST", "/api/rebuild", [], 400, "bad_request"),
    ("POST", "/api/rebuild", {"entries": "parts/a.py"}, 400, "bad_request"),
    ("POST", "/api/rebuild", {"entries": [1]}, 400, "bad_request"),
    ("POST", "/api/rebuild", {"entries": None}, 400, "bad_request"),
    ("POST", "/api/rebuild", {"entries": ["parts/nope.py"]}, 400, "bad_request"),
    # the message echoes the name: a lone surrogate must not turn the 400 into a 500
    ("POST", "/api/rebuild", b'{"entries": ["\\ud800"]}', 400, "bad_request"),
    ("POST", "/api/notes", None, 400, "bad_request"),
    ("POST", "/api/notes", b"not json", 400, "bad_request"),
    ("POST", "/api/notes", "a note", 400, "bad_request"),
    ("POST", "/api/notes", {}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": ""}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "   "}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "x" * 2001}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "x" * 2000 + "  "}, 400, "bad_request"),  # measured as sent
    ("POST", "/api/notes", {"text": "\n\t "}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": 5}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "ok", "author": ""}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "ok", "author": "a" * 65}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "ok", "author": 7}, 400, "bad_request"),
    ("POST", "/api/notes", {"text": "ok", "author": None}, 400, "bad_request"),
]


@pytest.mark.parametrize(("method", "url", "body", "status", "code"), ERRORS)
def test_errors(client, method, url, body, status, code):
    kwargs = {"content": body} if isinstance(body, bytes) else {"json": body}
    check_error(client.request(method, url, **kwargs), status, code)


def test_405_keeps_the_allow_header(client):
    assert "GET" in client.post("/api/session").headers["allow"]


def test_internal_error_has_no_traceback(engine, monkeypatch):
    monkeypatch.setattr(engine, "session", lambda: 1 / 0)
    client = TestClient(create_app(engine), base_url=BASE, raise_server_exceptions=False)
    response = client.get("/api/session")
    check_error(response, 500, "internal_error")
    assert "ZeroDivision" not in response.text and "Traceback" not in response.text


def test_body_limit(client):
    body = json.dumps({"text": "x" * 2000}).encode()
    body += b" " * (MAX_BODY - len(body))
    assert client.post("/api/notes", content=body).status_code == 201  # exactly the limit
    check_error(client.post("/api/notes", content=body + b" "), 413, "payload_too_large")

    big = {"content-length": str(10**9)}
    check_error(client.post("/api/notes", content=b"{}", headers=big), 413, "payload_too_large")

    def chunks():
        for _ in range(20):
            yield b" " * 1024

    # chunked, with no Content-Length, and with one that lies: the bytes are counted
    check_error(client.post("/api/notes", content=chunks()), 413, "payload_too_large")
    small = {"content-length": "10"}
    check_error(
        client.post("/api/notes", content=chunks(), headers=small), 413, "payload_too_large"
    )
    bad = {"content-length": "ten"}
    check_error(client.post("/api/notes", content=b"{}", headers=bad), 400, "bad_request")


@pytest.mark.parametrize(
    "path",
    [
        "../cadwatch.toml",
        "/etc/passwd",
        "parts/../cadwatch.toml",
        "parts/../../../../etc/passwd",
        "./parts/a.py",
        "parts/a.py/",
        "PARTS/A.PY",
        "cadwatch.toml",  # on disk, not watched
        "parts/new.py",  # on disk, not in the snapshot
        "",
    ],
)
def test_source_only_serves_listed_paths(client, engine, path):
    (engine.config.root / "parts/new.py").write_text("secret = 1\n")
    response = client.get("/api/snapshots/1/source", params={"path": path})
    check_error(response, 404, "not_found")


def test_source_absolute_path_of_a_listed_file(client, engine):
    path = str(engine.config.root / "parts/a.py")
    check_error(client.get("/api/snapshots/1/source", params={"path": path}), 404, "not_found")


def test_blob_names(client, engine):
    snapshot = client.get("/api/snapshots/1").json()
    glb = snapshot["parts"][0]["hash"]
    src = snapshot["files"][0]["hash"]
    assert engine.store.blob_path(src, "src") and not engine.store.blob_path(src, "glb")
    for name in [
        "xyz.glb",
        glb.upper() + ".glb",
        glb[:-1] + ".glb",
        glb + "0.glb",
        "0" * 64 + ".glb",
        src + ".glb",  # a source blob, asked for as a mesh
        glb + ".src",
        glb,
        glb + ".glb.glb",
        "..%2f..%2fcadwatch.toml",
        "..%2f..%2f" + glb + ".glb",
        "%2e%2e%2f%2e%2e%2fcadwatch.toml.glb",
        "../../cadwatch.toml",
    ]:
        check_error(client.get("/api/blobs/" + name), 404, "not_found")


def test_read_only(engine):
    read_only = Engine(engine.config, engine.store, read_only=True)
    client = TestClient(create_app(read_only), base_url=BASE)
    assert client.get("/api/session").json()["read_only"] is True
    assert client.get("/api/snapshots/1").status_code == 200
    check_error(client.post("/api/rebuild"), 409, "read_only")
    check_error(client.post("/api/rebuild", json={"entries": ["parts/a.py"]}), 409, "read_only")
    check_error(client.post("/api/notes", json={"text": "hi"}), 409, "read_only")


# ---- Host and Origin --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["evil.com", "evil.com:7878", "localhost.evil.com", "127.0.0.1.nip.io", "[::1", "", "0.0.0.0"],
)
def test_foreign_host_is_refused(engine, host):
    client = TestClient(create_app(engine), base_url=BASE)
    for path in ("/api/session", "/"):
        check_error(client.get(path, headers={"host": host}), 403, "forbidden_host")


@pytest.mark.parametrize(
    "host", ["localhost:5173", "LOCALHOST", "127.0.0.1", "127.0.0.1:7878", "[::1]:7878"]
)
def test_loopback_hosts_pass(client, host):
    assert client.get("/api/session", headers={"host": host}).status_code == 200


@pytest.mark.parametrize(
    ("host", "origin", "status"),
    [
        ("127.0.0.1:7878", None, 201),
        ("localhost:5173", "http://localhost:5173", 201),  # the Vite dev proxy
        ("127.0.0.1:7878", "http://localhost:5173", 201),  # the same, with changeOrigin
        ("127.0.0.1:7878", "http://[::1]:5173", 201),
        ("127.0.0.1:7878", "http://evil.com", 403),
        ("127.0.0.1:7878", "http://localhost.evil.com", 403),
        ("127.0.0.1:7878", "null", 403),
        ("127.0.0.1:7878", "http://[::1", 403),
    ],
)
def test_origin_of_posts(client, host, origin, status):
    headers = {"host": host, **({"origin": origin} if origin else {})}
    response = client.post("/api/notes", json={"text": "hi"}, headers=headers)
    assert response.status_code == status, response.text
    if status == 403:
        check_error(response, 403, "forbidden_origin")


def test_cross_site_get_is_answered_without_cors(client):
    response = client.get("/api/session", headers={"origin": "http://evil.com"})
    assert response.status_code == 200
    assert not any(h.startswith("access-control-") for h in response.headers)


@pytest.mark.parametrize("hostname", ["Bench", "Bench.local", "bench.local.", "Bench.lan"])
def test_network_mode_answers_to_ip_addresses_and_own_names(engine, monkeypatch, hostname):
    monkeypatch.setattr(server.socket, "gethostname", lambda: hostname)
    client = TestClient(create_app(engine, local_only=False), base_url="http://192.168.1.5:7878")
    for host in [
        hostname,
        "192.168.1.5:7878",
        "[fe80::1]:7878",
        "0.0.0.0",
        "127.0.0.1",
        "localhost:7878",
        "bench",
        "BENCH.LOCAL:7878",
        "bench.local.",
        "bench.:7878",
    ]:
        assert client.get("/api/session", headers={"host": host}).status_code == 200, host
    for host in [
        "rebind.attacker.example:7878",
        "bench.attacker.example",
        "bench.local..",
        "localhost.evil.com",
        "local",
        ".local",
        "[::1",
        "",
    ]:
        check_error(client.get("/api/session", headers={"host": host}), 403, "forbidden_host")

    # DNS rebinding: the page and the API share the attacker's name, so its Origin matches Host
    rebound = "rebind.attacker.example:7878"
    headers = {"host": rebound, "origin": f"http://{rebound}"}
    response = client.post("/api/notes", json={"text": "hi"}, headers=headers)
    check_error(response, 403, "forbidden_host")
    assert "bench" not in response.text.lower()  # the 403 does not tell a website our name

    def note(origin: str):
        return client.post("/api/notes", json={"text": "hi"}, headers={"origin": origin})

    assert note("http://192.168.1.5:5173").status_code == 201
    assert note("http://localhost:5173").status_code == 201
    check_error(note("http://evil.com"), 403, "forbidden_origin")


def test_no_hostname_adds_no_names(monkeypatch):
    monkeypatch.setattr(server.socket, "gethostname", lambda: "")
    assert server._own_names() == {"localhost"}  # not "" or ".local"


# ---- the UI -----------------------------------------------------------------------------------


def test_placeholder_page(client):
    response = client.get("/")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    assert "not built yet" in response.text and "npm ci" in response.text
    assert 'href="/api/session"' in response.text and 'href="/api/snapshots"' in response.text
    check_error(client.get("/nope"), 404, "not_found")
    check_error(client.get("/index.html"), 404, "not_found")


def test_ui_directory(engine, tmp_path, monkeypatch):
    ui = tmp_path / "dist"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text("<h1>the ui</h1>")
    (ui / "assets" / "app.js").write_text("console.log(1)")
    (ui / "assets" / "app.css").write_text("h1 {}")
    (tmp_path / "secret.txt").write_text("secret")
    # as some Windows registries have it: browsers then refuse the UI's module scripts
    mimetypes.guess_type("x.js")  # load the system's tables first, or they override the patch
    monkeypatch.setitem(mimetypes.types_map, ".js", "text/plain")
    monkeypatch.setitem(mimetypes.types_map, ".css", "text/plain")
    client = TestClient(create_app(engine, ui), base_url=BASE)

    assert client.get("/").text == "<h1>the ui</h1>"
    app = client.get("/assets/app.js")
    assert app.text == "console.log(1)"
    assert app.headers["content-type"].startswith("text/javascript")
    assert client.get("/assets/app.css").headers["content-type"].startswith("text/css")
    assert client.get("/api/session").status_code == 200
    check_error(client.get("/api/nope"), 404, "not_found")
    check_error(client.post("/api/nope"), 404, "not_found")
    check_error(client.post("/api/session"), 405, "method_not_allowed")
    assert client.get("/nope.js").status_code == 404
    assert client.get("/..%2fsecret.txt").status_code == 404


def test_ui_dir_prefers_a_checkout_build_to_the_packaged_copy(tmp_path, monkeypatch):
    module = tmp_path / "src" / "cadwatch" / "server.py"
    monkeypatch.setattr(server, "__file__", str(module))
    static, dist = module.parent / "static", tmp_path / "web" / "dist"
    static.mkdir(parents=True)
    dist.mkdir(parents=True)
    assert ui_dir() is None  # the real one, imported before the engine fixture replaces it
    (static / "index.html").write_text("installed")
    assert ui_dir() == static.resolve()  # an installed package: cadwatch/static
    (dist / "index.html").write_text("checkout")
    assert ui_dir() == dist.resolve()  # a repo checkout: web/dist


# ---- the event stream, on a real server ---------------------------------------------------------


def wait(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@contextlib.contextmanager
def live(engine, ping_s: float = 15.0):
    """A real uvicorn server with the engine worker in a thread; yields its port.

    TestClient never returns from an endless stream on some Starlette versions, hence this.
    """
    sock = socket.create_server(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        create_app(engine, ping_s=ping_s),
        log_level="warning",
        lifespan="off",
        timeout_graceful_shutdown=1,
    )
    uv = uvicorn.Server(config)
    loops = []

    async def main():
        loops.append(asyncio.get_running_loop())
        worker = asyncio.ensure_future(engine.run())
        try:
            await uv.serve(sockets=[sock])
        finally:
            worker.cancel()

    thread = threading.Thread(target=asyncio.run, args=(main(),), daemon=True)
    thread.start()
    wait(lambda: uv.started)
    try:
        yield port
    finally:
        loops[0].call_soon_threadsafe(engine.bus.close)  # the bus belongs to the server's loop
        uv.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


class Stream:
    """An SSE client on http.client."""

    def __init__(self, port: int) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        self.conn.request("GET", "/api/events")
        self.response = self.conn.getresponse()

    def next(self) -> dict:
        """The next block as {field: value}; a ": ping" comment is {"": "ping"}."""
        fields = {}
        while True:
            line = self.response.readline()
            assert line, "the stream ended"
            line = line.decode().rstrip("\r\n")
            if not line:
                return fields
            key, _, value = line.partition(":")
            fields[key] = value.strip()

    def close(self) -> None:
        self.response.close()
        self.conn.close()


def post(port: int, path: str, body: dict) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("POST", path, body=json.dumps(body))
        return conn.getresponse().status
    finally:
        conn.close()


def test_events_hello_then_notes(engine):
    with live(engine) as port:
        stream = Stream(port)
        headers = stream.response
        assert headers.status == 200
        assert headers.getheader("content-type").startswith("text/event-stream")
        assert headers.getheader("cache-control") == "no-cache"
        assert headers.getheader("x-accel-buffering") == "no"
        hello = stream.next()
        assert hello["event"] == "hello"
        contract.check_session(json.loads(hello["data"]))

        assert post(port, "/api/notes", {"text": "about to add holes"}) == 201
        note = stream.next()
        assert note["event"] == "note" and int(note["id"]) > int(hello["id"])
        data = json.loads(note["data"])
        assert set(data) == {"at", "author", "text", "attached_to"}
        assert (data["text"], data["author"], data["attached_to"]) == (
            "about to add holes",
            "agent",
            "next",
        )
        stream.close()


def test_events_of_a_build(engine):
    with live(engine) as port:
        stream = Stream(port)
        assert stream.next()["event"] == "hello"
        assert post(port, "/api/rebuild", {}) == 202
        seen, names = [], []
        while names[-2:] != ["snapshot", "status"]:
            seen.append(stream.next())
            names = [e["event"] for e in seen if e["event"] != "build_log"]
        stream.close()

    ids = [int(e["id"]) for e in seen]
    assert ids == sorted(set(ids))
    assert "build_log" in {e["event"] for e in seen}
    assert names == ["status", "build_started", "snapshot", "status"]
    main = [json.loads(e["data"]) for e in seen if e["event"] != "build_log"]
    assert main[0]["status"] == "building" and main[0]["build"]["build_id"] == "b4"
    assert main[1]["build_id"] == "b4"
    contract.check_summary(main[2])
    assert (main[2]["seq"], main[2]["trigger"]["kind"]) == (4, "manual")
    assert main[3] == {"status": "idle", "build": None}


def test_events_ping(engine):
    with live(engine, ping_s=0.2) as port:
        stream = Stream(port)
        assert stream.next()["event"] == "hello"
        assert stream.next() == {"": "ping"}
        stream.close()


def test_events_client_gone_unsubscribes(engine):
    with live(engine) as port:
        stream = Stream(port)
        assert stream.next()["event"] == "hello"
        assert len(engine.bus._subscribers) == 1
        stream.close()
        wait(lambda: not engine.bus._subscribers)


# ---- serve(): server.json, signals, a taken port ----------------------------------------------

SERVE = """
import asyncio, signal, sys
from pathlib import Path
from cadwatch.config import load_config
from cadwatch.engine import Engine
from cadwatch.server import serve
from cadwatch.store import Store

signal.signal(signal.SIGHUP, signal.SIG_DFL)  # as under a terminal, even if the tests run in nohup
config = load_config(Path(sys.argv[1]))
asyncio.run(serve(Engine(config, Store(config.root / ".cadwatch")), "127.0.0.1", 0))
"""
SLOW_BUILD = """
import os, time
with open("build.pid", "w") as f:
    f.write(str(os.getpid()))
time.sleep(60)
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):  # not there yet, or half written
        return None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM", "SIGHUP"])  # SIGHUP: the terminal closed
def test_lifecycle(project, sig):
    config = project(files={"parts/slow.py": SLOW_BUILD})
    server_file = config.root / ".cadwatch" / "server.json"
    proc = subprocess.Popen(
        [sys.executable, "-c", SERVE, str(config.root)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        wait(lambda: read_json(server_file), timeout=20)
        info = read_json(server_file)
        assert (info["pid"], info["host"]) == (proc.pid, "127.0.0.1") and info["port"] > 0
        stream = Stream(info["port"])
        assert stream.next()["event"] == "hello"
        pid_file = config.root / "build.pid"
        wait(lambda: pid_file.exists() and pid_file.read_text(), timeout=20)
        build_pid = int(pid_file.read_text())

        # a second writer on the same store fails clearly, on any port, and leaves the file alone
        second = Engine(config, Store(config.root / ".cadwatch"))
        held = re.escape(
            f"already using {second.store.directory} at http://127.0.0.1:{info['port']}"
        )
        for port in (info["port"], 0):
            with pytest.raises(OSError, match=f"^another cadwatch server is {held}$"):
                asyncio.run(serve(second, "127.0.0.1", port))
        assert read_json(server_file)["pid"] == proc.pid

        started = time.monotonic()
        proc.send_signal(getattr(signal, sig))
        proc.wait(timeout=5)
        assert time.monotonic() - started < 5
        stderr = proc.stderr.read()
        assert proc.returncode == 0, stderr
        assert not server_file.exists()
        assert f"http://127.0.0.1:{info['port']}" in stderr and "test-project" in stderr
        assert "graceful shutdown exceeded" not in stderr  # the streams ended, not the backstop
        assert stream.response.readline() == b""  # the event stream was closed
        stream.close()
        wait(lambda: not alive(build_pid))  # the running build's process group was killed
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# ---- serve() in this process, with uvicorn's loop stubbed out ----------------------------------


def stub_uvicorn(monkeypatch, during=None) -> list[int]:
    """Make serve() set up, await `during(port)` (once, at the outermost call) and clean up
    instead of serving. Returns the ports it would have served on."""
    ports = []

    async def fake(self, sockets):
        ports.append(sockets[0].getsockname()[1])
        if during and len(ports) == 1:
            await during(ports[0])

    monkeypatch.setattr(server._Server, "serve", fake)
    return ports


@pytest.mark.parametrize(
    ("host", "shown", "network"),
    [("127.0.0.1", "127.0.0.1", False), ("0.0.0.0", "127.0.0.1", True), ("::", "[::1]", True)],
)
def test_serve_banner_warning_and_open(engine, monkeypatch, capsys, host, shown, network):
    # binds loopback whatever the host, as CI may have no IPv6
    monkeypatch.setattr(server, "_listen", lambda *_: socket.create_server(("127.0.0.1", 0)))
    monkeypatch.setattr(server.socket, "gethostname", lambda: "bench")
    opened = []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    name = "bracket\x1b]0;PWNED\x07"  # a cloned repo's name must not drive the terminal
    monkeypatch.setattr(engine, "config", dataclasses.replace(engine.config, name=name))
    ports = stub_uvicorn(monkeypatch)

    asyncio.run(serve(engine, host, 0, watch=False, open_browser=True))
    url = f"http://{shown}:{ports[0]}"
    assert opened == [url]  # an address a browser can open, also for 0.0.0.0 and ::
    err = capsys.readouterr().err
    assert err.startswith(f"cadwatch: bracket?]0;PWNED? at {url}\n")
    assert ("anyone on your network can see your models and your source code" in err) == network
    refused = "other host names, such as a VPN or proxy name, are refused"
    assert ("as bench, bench.local:" in err and refused in err) == network


@pytest.mark.skipif(server.fcntl is None, reason="no store lock on Windows")
def test_one_writer_per_store(engine, monkeypatch):
    server_file = engine.store.directory / "server.json"
    foreign = json.dumps({"pid": 1, "host": "127.0.0.1", "port": 1})  # pid 1 is never us

    async def during(port):
        assert read_json(server_file) == {"pid": os.getpid(), "host": "127.0.0.1", "port": port}
        second = Engine(engine.config, Store(engine.store.directory))
        held = re.escape(f"already using {engine.store.directory} at http://127.0.0.1:{port}")
        with pytest.raises(OSError, match=f"^another cadwatch server is {held}$"):
            await serve(second, "127.0.0.1", 0, watch=False)
        # a read-only server needs no lock, and leaves server.json to the writer
        await serve(Engine(engine.config, engine.store, read_only=True), "127.0.0.1", 0)
        assert read_json(server_file)["port"] == port
        server_file.write_text(foreign)  # as if another server had replaced it

    stub_uvicorn(monkeypatch, during)
    asyncio.run(serve(engine, "127.0.0.1", 0, watch=False))
    assert server_file.read_text() == foreign  # only a file that names this process is removed

    # a failed start releases the store and leaves the file alone; the port hint keeps one server
    # per project
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
        hint = (
            f"port {port} is already in use on 127.0.0.1: stop the other server, or if it serves "
            "another project, pick a free port with --port"
        )
        with pytest.raises(OSError, match=f"^{re.escape(hint)}$"):
            asyncio.run(serve(engine, "127.0.0.1", port, watch=False))
    assert server_file.read_text() == foreign
    asyncio.run(serve(engine, "127.0.0.1", 0, watch=False))
    assert not server_file.exists()


@pytest.mark.skipif(server.fcntl is None, reason="no store lock on Windows")
def test_a_filesystem_without_locks_serves_with_a_warning(engine, monkeypatch, caplog):
    def no_locks(*_):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(server.fcntl, "flock", no_locks)
    ports = stub_uvicorn(monkeypatch)
    asyncio.run(serve(engine, "127.0.0.1", 0, watch=False))
    assert len(ports) == 1
    assert "running without the one-writer guard" in caplog.text


def test_server_file_names_the_bound_address(engine, monkeypatch):
    seen = []

    async def during(port):
        seen.append(read_json(engine.store.directory / "server.json"))

    stub_uvicorn(monkeypatch, during)
    asyncio.run(serve(engine, "localhost", 0, watch=False))  # `cadwatch note` refuses host names
    assert [info["host"] for info in seen] == ["127.0.0.1"]


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no SIGHUP")
@pytest.mark.parametrize("before", ["SIG_DFL", "SIG_IGN"])
def test_sighup_is_handled_unless_ignored(engine, monkeypatch, before):
    seen = []

    async def during(port):
        seen.append(signal.getsignal(signal.SIGHUP))

    stub_uvicorn(monkeypatch, during)
    old = signal.signal(signal.SIGHUP, getattr(signal, before))
    try:
        asyncio.run(serve(engine, "127.0.0.1", 0, watch=False))
    finally:
        signal.signal(signal.SIGHUP, old)
    # handled, except under nohup (SIG_IGN): there the server outlives the terminal
    assert (seen[0] == getattr(signal, before)) == (before == "SIG_IGN")
