"""Checks of an exported demo recording, shared by test_demo.py (a fresh export) and
test_fixtures.py (the committed fixtures/ directory). See CONTRACT.md, "Fixtures"."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import contract

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
ENTRY = "parts/bracket.py"
PUBLIC_ROOT = "/home/user/cadwatch-demo"
# what differs between two exports of the same demo: times, ids, hashes and mesh numbers
VOLATILE = {"t_ms", "id", "at", "created_at", "started_at", "duration_ms", "build_id"}
VOLATILE |= {"hash", "url", "stats", "app_version"}
# the lines under a traceback's failing expression, which only Python 3.11 and later print
MARKER = re.compile(r"[ \t]*[~^]+[ \t]*")
# a path that tells where the recording was made: a home or a temporary directory
LOCAL_PATH = re.compile(r"/Users/|/home/(?!user/cadwatch-demo)|/private/|/var/folders|/tmp/")


def read(out: Path) -> tuple[dict, dict, list[dict], list[dict]]:
    """session.json, snapshots.json, every snapshot in seq order, and the recorded events."""
    api = out / "api"
    session = json.loads((api / "session.json").read_text("utf-8"))
    listing = json.loads((api / "snapshots.json").read_text("utf-8"))
    snapshots = [
        json.loads((api / "snapshots" / f"{seq}.json").read_text("utf-8"))
        for seq in range(1, listing["latest_seq"] + 1)
    ]
    lines = (out / "events.jsonl").read_text("utf-8").splitlines()
    return session, listing, snapshots, [json.loads(line) for line in lines]


def check_api(out: Path) -> None:
    """The file layout, and every file's shape against the contract."""
    session, listing, snapshots, _ = read(out)
    n = listing["latest_seq"]
    assert 10 <= n <= 14, n
    contract.check_session(session)
    assert session["root"] == PUBLIC_ROOT and session["project"] == "cadwatch-demo"
    assert (session["status"], session["latest_seq"], session["read_only"]) == ("idle", n, False)
    assert session["entries"] == [ENTRY]

    assert set(listing) == {"snapshots", "latest_seq"}
    for row in listing["snapshots"]:
        contract.check_summary(row)
    assert [s["seq"] for s in snapshots] == list(range(1, n + 1))
    for snapshot in snapshots:
        contract.check_snapshot(snapshot)
    assert listing["snapshots"] == [{k: s[k] for k in contract.SUMMARY_KEYS} for s in snapshots]

    hashes = set()
    for s in snapshots:
        seq = s["seq"]
        diff = json.loads((out / f"api/snapshots/{seq}/diff.json").read_text("utf-8"))
        contract.check_diff(diff)
        assert (diff["from"], diff["to"]) == (seq - 1, seq)
        totals = {k: sum(f[k] for f in diff["files"]) for k in ("added", "removed")}
        assert totals == s["diffstat"]
        log = (out / f"api/snapshots/{seq}/log.txt").read_text("utf-8")
        assert log.startswith(f"=== {ENTRY} ===\n")
        hashes.update(p["hash"] for p in s["parts"] + [p for st in s["steps"] for p in st["parts"]])
    for h in hashes:
        data = (out / f"api/blobs/{h}.glb").read_bytes()
        assert data[:4] == b"glTF" and hashlib.sha256(data).hexdigest() == h

    files = {p.relative_to(out).as_posix() for p in (out / "api").rglob("*") if p.is_file()}
    per_seq = [
        f"api/snapshots/{seq}{rest}"
        for seq in range(1, n + 1)
        for rest in (".json", "/diff.json", "/log.txt")
    ]
    blobs = [f"api/blobs/{h}.glb" for h in hashes]
    assert files == {"api/session.json", "api/snapshots.json", *per_seq, *blobs}


def check_story(out: Path, notes: list[str]) -> None:
    """The demo's arc: an error the next build fixes, a refactor, steps, two parts, solid parts."""
    _, _, snapshots, _ = read(out)
    assert [s["note"] for s in snapshots] == list(notes)
    assert all(note["author"] == "agent" for s in snapshots for note in s["notes"])
    assert [s["trigger"]["kind"] for s in snapshots] == ["initial"] + ["demo"] * (
        len(snapshots) - 1
    )

    errors = [s for s in snapshots if s["status"] == "error"]
    assert len(errors) == 1
    error = errors[0]
    assert error["error"]["type"] == "NameError"  # the message differs between Python versions
    assert error["error"]["file"] == ENTRY and isinstance(error["error"]["line"], int)
    before, after = snapshots[error["seq"] - 2], snapshots[error["seq"]]
    assert error["parts"] == [{**p, "changed": False, "stale": True} for p in before["parts"]]
    assert after["status"] == "ok" and not any(p["stale"] for p in after["parts"])

    assert any(
        s["status"] == "ok" and not s["geometry_changed"] and sum(s["diffstat"].values()) > 0
        for s in snapshots[1:]
    ), "no refactor that leaves the geometry alone"
    assert sum(bool(s["steps"]) for s in snapshots) >= 2
    assert any(len(s["parts"]) >= 2 for s in snapshots)
    for s in snapshots:
        if s["status"] == "ok":
            for part in s["parts"] + [p for step in s["steps"] for p in step["parts"]]:
                assert part["stats"]["watertight"] and part["stats"]["volume_mm3"] > 0, part


def check_events(out: Path) -> None:
    """events.jsonl: increasing ids and times, hello first, then each build in contract order."""
    _, listing, snapshots, events = read(out)
    for e in events:
        assert set(e) == {"t_ms", "id", "event", "data"}
        assert isinstance(e["t_ms"], int) and isinstance(e["id"], int)
    ids, times = [e["id"] for e in events], [e["t_ms"] for e in events]
    assert ids == sorted(set(ids)), ids  # strictly increasing
    assert times[0] == 0 and times == sorted(times)
    assert events[0]["event"] == "hello"
    contract.check_session(events[0]["data"])
    assert events[0]["data"]["root"] == PUBLIC_ROOT

    def token(e: dict) -> str:
        if e["event"] == "status":
            assert set(e["data"]) == {"status", "build"}
            return "B" if e["data"]["status"] == "building" else "I"
        if e["event"] == "note":
            assert e["data"]["attached_to"] == "next" and e["data"]["author"] == "agent"
        if e["event"] == "file_changed":
            assert e["data"]["files"] == [ENTRY]
        if e["event"] == "build_log":
            assert e["data"]["stream"] in ("stdout", "stderr") and e["data"]["entry"] == ENTRY
        names = {"note": "N", "file_changed": "F", "build_started": "S", "build_log": "L"}
        return {**names, "snapshot": "P"}[e["event"]]

    # note, file_changed (not for the initial build), building, build_started, logs, snapshot, idle
    stream = "".join(token(e) for e in events[1:])
    assert re.fullmatch(f"NBSL*PI(?:NFBSL*PI){{{len(snapshots) - 1}}}", stream), stream
    assert [e["data"] for e in events if e["event"] == "snapshot"] == listing["snapshots"]


def check_same(expected: Path, actual: Path) -> None:
    """Both exports hold the same recording: the same files and text, compared without what
    varies between runs, machines and Python versions (VOLATILE, traceback markers)."""
    want, got = comparable(expected), comparable(actual)
    for name in sorted(want.keys() | got.keys()):
        assert want.get(name) == got.get(name), (
            f"{expected / name} no longer matches a fresh export: "
            'regenerate with "cadwatch demo --export-fixtures fixtures"'
        )


def comparable(out: Path) -> dict[str, object]:
    """An export's files by name, each reduced to what every fresh export reproduces."""
    session, _, snapshots, events = read(out)
    view: dict[str, object] = {"api/session.json": _stable(session)}
    for s in snapshots:
        seq = s["seq"]
        diff = json.loads((out / f"api/snapshots/{seq}/diff.json").read_text("utf-8"))
        log = (out / f"api/snapshots/{seq}/log.txt").read_text("utf-8")
        view[f"api/snapshots/{seq}.json"] = _stable(s)
        view[f"api/snapshots/{seq}/diff.json"] = _stable(diff)
        view[f"api/snapshots/{seq}/log.txt"] = _stable(log)
    view["events.jsonl"] = [
        _stable(e)
        for e in events
        if not (e["event"] == "build_log" and MARKER.fullmatch(e["data"]["line"]))
    ]
    return view


def _stable(value):
    """value without VOLATILE keys and without traceback marker lines."""
    if isinstance(value, dict):
        return {k: _stable(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_stable(v) for v in value]
    if isinstance(value, str):
        return "".join(x for x in value.splitlines(True) if not MARKER.fullmatch(x.rstrip("\n")))
    return value


def check_private(out: Path, forbidden: tuple[str, ...] = ()) -> None:
    """No text file reveals where it was made: no home directory, temp directory or `forbidden`,
    written plainly or escaped in JSON."""
    home = str(Path.home())
    forbidden = (*forbidden, home) if len(home) > 1 else forbidden
    forbidden = {f for p in forbidden for f in (p, json.dumps(p, ensure_ascii=False)[1:-1])}
    texts = [p for p in out.rglob("*") if p.suffix in (".json", ".jsonl", ".txt")]
    assert texts
    for path in texts:
        text = path.read_text("utf-8")
        assert not LOCAL_PATH.search(text), (path, LOCAL_PATH.search(text))
        rest = text.replace(PUBLIC_ROOT, "")
        assert not [f for f in forbidden if f in rest], path
