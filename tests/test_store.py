from __future__ import annotations

import hashlib
import json
import logging

import pytest

from cadwatch import store as store_module
from cadwatch.store import Store, summary

NOTE = "Adding M3 holes, \u00f8 3.2 \u2713"  # non-ASCII must survive the round trip


def part(glb: str) -> dict:
    return {
        "name": f"part-{glb[:8]}",
        "entry": "parts/bracket.py",
        "hash": glb,
        "url": f"/api/blobs/{glb}.glb",
        "color": None,
        "changed": True,
        "stale": False,
        "stats": {
            "triangles": 12,
            "bbox_mm": {"min": [0, 0, 0], "max": [10, 10, 10]},
            "volume_mm3": 1000.0,
            "watertight": True,
        },
    }


def make_snapshot(seq: int, parts=(), step_parts=(), files=(), deleted=()) -> dict:
    """A full Snapshot with every contract field. parts/step_parts are .glb hashes, files and
    deleted are .src hashes."""
    file_list = [
        {"path": f"parts/f{i}.py", "status": "added", "hash": h} for i, h in enumerate(files)
    ]
    file_list += [
        {"path": f"parts/gone{i}.py", "status": "deleted", "hash": h} for i, h in enumerate(deleted)
    ]
    step = {"index": 0, "label": "base plate", "entry": "parts/bracket.py", "parts": []}
    steps = [{**step, "parts": [part(h) for h in step_parts]}] if step_parts else []
    return {
        "seq": seq,
        "created_at": "2026-12-12T14:02:11.120Z",
        "status": "ok",
        "duration_ms": 1840,
        "trigger": {"kind": "file", "files": ["parts/bracket.py"], "commit": None},
        "geometry_changed": True,
        "part_count": len(parts),
        "changed_parts": [part(h)["name"] for h in parts],
        "step_count": len(steps),
        "note": NOTE,
        "error_summary": None,
        "diffstat": {"added": 12, "removed": 3},
        "parts": [part(h) for h in parts],
        "steps": steps,
        "files": file_list,
        "notes": [{"at": "2026-12-12T14:02:09.000Z", "author": "agent", "text": NOTE}],
        "error": None,
    }


def temp_files(directory) -> list:
    return list(directory.rglob(store_module.TMP_PREFIX + "*"))


def test_empty_store(tmp_path):
    s = Store(tmp_path / "store")
    assert s.latest_seq == 0
    assert s.summaries() == []
    for seq in (1, 0, -1):
        assert s.snapshot(seq) is None
        assert s.log(seq) is None


def test_put_blob_is_content_addressed_and_idempotent(tmp_path):
    s = Store(tmp_path)
    h = s.put_blob(b"box()\n", "src")
    assert h == hashlib.sha256(b"box()\n").hexdigest()
    path = s.blob_path(h, "src")
    before = path.stat()
    assert s.put_blob(b"box()\n", "src") == h
    assert path.stat().st_mtime_ns == before.st_mtime_ns and path.stat().st_ino == before.st_ino
    assert s.read_blob(h, "src") == b"box()\n"
    assert s.read_blob(h, "glb") is None
    assert [p.name for p in (tmp_path / "blobs").iterdir()] == [f"{h}.src"]
    with pytest.raises(ValueError):
        s.put_blob(b"x", "json")


def test_blob_path_rejects_anything_but_an_existing_hash(tmp_path):
    s = Store(tmp_path)
    h = s.put_blob(b"mesh", "glb")
    assert s.blob_path(h, "glb") == tmp_path / "blobs" / f"{h}.glb"
    bad = [
        ("../x", "glb"),
        ("../" + h, "glb"),
        (str(tmp_path / "blobs" / h), "glb"),
        ("/etc/passwd", "glb"),
        (h.upper(), "glb"),
        (h[:63], "glb"),
        (h + "0", "glb"),
        (h + "\n", "glb"),
        (h, "json"),
        (h, "../glb"),
        (h, "src"),  # stored as .glb only
        ("0" * 64, "glb"),  # well formed, but no such blob
        (None, "glb"),
    ]
    for hash_, ext in bad:
        assert s.blob_path(hash_, ext) is None, (hash_, ext)
        assert s.read_blob(hash_, ext) is None, (hash_, ext)


def test_write_snapshot_round_trips_through_a_reopened_store(tmp_path):
    s = Store(tmp_path)
    snap = make_snapshot(1, parts=[s.put_blob(b"mesh", "glb")])
    log = "=== parts/bracket.py ===\nsaved \u00f8 3.2 \u2713\n"
    s.write_snapshot(snap, log)
    assert s.latest_seq == 1
    assert s.snapshot(1) == snap
    assert s.log(1) == log
    # compact, deterministic, UTF-8 rather than \u escapes
    raw = (tmp_path / "snapshots" / "000001.json").read_bytes()
    assert raw == json.dumps(snap, ensure_ascii=False, separators=(",", ":")).encode()
    assert (tmp_path / "logs" / "000001.log").read_bytes() == log.encode()

    again = Store(tmp_path)
    assert again.latest_seq == 1
    assert again.snapshot(1) == snap
    assert again.log(1) == log
    assert again.summaries() == [summary(snap)]
    assert temp_files(tmp_path) == []


def test_seq_is_never_skipped_or_reused(tmp_path):
    s = Store(tmp_path)
    s.write_snapshot(make_snapshot(1), "one\n")
    with pytest.raises(ValueError):
        s.write_snapshot(make_snapshot(3), "three\n")
    with pytest.raises(ValueError):
        s.write_snapshot(make_snapshot(1), "again\n")
    assert not (tmp_path / "snapshots" / "000003.json").exists()
    assert not (tmp_path / "logs" / "000003.log").exists()
    assert s.log(1) == "one\n"
    s.write_snapshot(make_snapshot(2), "two\n")
    assert s.latest_seq == 2


def test_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    s = Store(tmp_path)

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "replace", broken_replace)
    with pytest.raises(OSError):
        s.write_snapshot(make_snapshot(1), "log\n")
    assert temp_files(tmp_path) == []
    assert s.latest_seq == 0


def test_summaries_after_and_limit(tmp_path):
    s = Store(tmp_path)
    for seq in range(1, 6):
        s.write_snapshot(make_snapshot(seq), "")

    def seqs(**kw):
        return [x["seq"] for x in s.summaries(**kw)]

    assert seqs() == [1, 2, 3, 4, 5]
    assert seqs(after=2) == [3, 4, 5]
    assert seqs(limit=2) == [1, 2]
    assert seqs(after=2, limit=2) == [3, 4]
    assert seqs(after=5) == []
    assert seqs(limit=0) == []
    assert s.summaries()[0] == summary(make_snapshot(1))


def test_retention_prunes_oldest_and_collects_unreferenced_blobs(tmp_path):
    s = Store(tmp_path)
    glb = {k: s.put_blob(f"glb {k}".encode(), "glb") for k in ("shared", "old", "old_step", "step")}
    src = {k: s.put_blob(f"src {k}".encode(), "src") for k in ("old", "kept", "deleted")}
    snaps = [
        make_snapshot(1, parts=[glb["shared"], glb["old"]], step_parts=[glb["step"]]),
        make_snapshot(2, step_parts=[glb["old_step"]], files=[src["old"], src["kept"]]),
        make_snapshot(3),
        make_snapshot(4, step_parts=[glb["step"]]),  # kept only through steps[].parts[]
        make_snapshot(5, files=[src["kept"]]),  # kept only through files[]
        make_snapshot(6, parts=[glb["shared"]], deleted=[src["deleted"]]),
    ]
    for snap in snaps:
        s.write_snapshot(snap, f"log {snap['seq']}\n")
    # leftovers of a crashed write go too
    for d in ("blobs", "snapshots", "logs"):
        (tmp_path / d / (store_module.TMP_PREFIX + "crash")).write_bytes(b"half")
    s.prune(4)

    assert [x["seq"] for x in s.summaries()] == [3, 4, 5, 6]
    for seq in (1, 2):
        assert s.snapshot(seq) is None and s.log(seq) is None
        assert not (tmp_path / "snapshots" / f"{seq:06d}.json").exists()
        assert not (tmp_path / "logs" / f"{seq:06d}.log").exists()
    assert s.log(3) == "log 3\n"
    for k in ("shared", "step"):
        assert s.blob_path(glb[k], "glb"), k
    for k in ("old", "old_step"):
        assert s.blob_path(glb[k], "glb") is None, k
    assert s.blob_path(src["old"], "src") is None
    assert s.blob_path(src["kept"], "src")
    assert s.blob_path(src["deleted"], "src")  # a deleted file keeps its last content
    assert temp_files(tmp_path) == []

    assert s.latest_seq == 6
    with pytest.raises(ValueError):
        s.write_snapshot(make_snapshot(6), "")
    reopened = Store(tmp_path)
    assert reopened.latest_seq == 6
    assert [x["seq"] for x in reopened.summaries()] == [3, 4, 5, 6]
    reopened.write_snapshot(make_snapshot(7), "")
    assert reopened.latest_seq == 7


def test_prune_under_the_limit_does_nothing(tmp_path):
    s = Store(tmp_path)
    orphan = s.put_blob(b"orphan", "glb")
    s.write_snapshot(make_snapshot(1), "")
    s.prune(10)
    assert s.blob_path(orphan, "glb")
    assert s.snapshot(1)


def test_prune_keeps_every_blob_when_a_remaining_snapshot_is_unreadable(tmp_path):
    s = Store(tmp_path)
    orphan = s.put_blob(b"orphan", "glb")
    for seq in (1, 2, 3):
        s.write_snapshot(make_snapshot(seq), "")
    (tmp_path / "snapshots" / "000003.json").write_text("{damaged")
    s.prune(2)
    assert s.snapshot(1) is None
    assert s.blob_path(orphan, "glb")


def test_lone_surrogates_never_reach_a_reader(tmp_path):
    s = Store(tmp_path)
    s.write_snapshot({**make_snapshot(1), "note": "\ud800 lone"}, "log \udcff\n")
    # a store written by another tool may hold the JSON escape itself
    foreign = {**make_snapshot(2), "note": "\ud800 lone"}
    (tmp_path / "snapshots" / "000002.json").write_text(json.dumps(foreign))
    # or the raw bytes of one, which json.loads decodes as a lone surrogate too
    raw = json.dumps({**foreign, "seq": 3}, ensure_ascii=False).encode("utf-8", "surrogatepass")
    (tmp_path / "snapshots" / "000003.json").write_bytes(raw)
    reopened = Store(tmp_path)
    for store in (s, reopened):
        read = [store.summaries(), *map(store.snapshot, (1, 2, 3)), store.log(1)]
        json.dumps(read, ensure_ascii=False).encode()  # what a response does; must not raise
    assert [x["note"] for x in reopened.summaries()] == ["? lone"] * 3
    assert s.summaries()[0]["note"] == "? lone" and s.log(1) == "log ?\n"


def test_a_deeply_nested_snapshot_file_is_skipped(tmp_path):
    s = Store(tmp_path)
    for seq in (1, 2):
        s.write_snapshot(make_snapshot(seq), "")
    (tmp_path / "snapshots" / "000001.json").write_text("[" * 200_000 + "]" * 200_000)
    assert s.snapshot(1) is None
    assert [x["seq"] for x in Store(tmp_path).summaries()] == [2]


def test_corrupt_snapshot_files_are_skipped(tmp_path, caplog):
    s = Store(tmp_path)
    for seq in (1, 2, 3):
        s.write_snapshot(make_snapshot(seq), "")
    (tmp_path / "snapshots" / "000002.json").write_text("{not json")
    (tmp_path / "snapshots" / "000003.json").write_text("[1, 2]")  # JSON, but not a snapshot
    (tmp_path / "snapshots" / "000004.json").write_bytes(b"\xff\xfe garbage")
    (tmp_path / "snapshots" / "notes.json").write_text("{}")  # not a snapshot file name
    with caplog.at_level(logging.WARNING, logger="cadwatch"):
        reopened = Store(tmp_path)
    assert [x["seq"] for x in reopened.summaries()] == [1]
    assert reopened.snapshot(2) is None and reopened.snapshot(4) is None
    assert "000002.json" in caplog.text
    # a damaged newest file still holds its seq
    assert reopened.latest_seq == 4
    with pytest.raises(ValueError):
        reopened.write_snapshot(make_snapshot(4), "")
    reopened.write_snapshot(make_snapshot(5), "")
