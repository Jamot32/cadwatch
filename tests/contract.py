"""Shape checks for CONTRACT.md data types, shared by the server, demo and fixture tests.

Each check asserts the exact key set and the types the contract gives, so a field that drifts
fails here rather than in the UI.
"""

from __future__ import annotations

import re

HASH = re.compile(r"[0-9a-f]{64}")
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
TRIGGERS = {"initial", "file", "manual", "demo", "git"}

SUMMARY_KEYS = {
    "seq", "created_at", "status", "duration_ms", "trigger", "geometry_changed", "part_count",
    "changed_parts", "step_count", "note", "error_summary", "diffstat",
}  # fmt: skip
SNAPSHOT_KEYS = SUMMARY_KEYS | {"parts", "steps", "files", "notes", "error"}
PART_KEYS = {"name", "entry", "hash", "url", "color", "changed", "stale", "stats"}
SESSION_KEYS = {
    "contract", "app_version", "project", "root", "read_only", "status", "build", "watching",
    "entries", "latest_seq", "units", "up_axis",
}  # fmt: skip


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def check_part(part: dict, *, in_step: bool = False) -> None:
    assert set(part) == PART_KEYS, part.keys()
    assert isinstance(part["name"], str) and part["name"]
    assert isinstance(part["entry"], str) and part["entry"]
    assert HASH.fullmatch(part["hash"])
    assert part["url"] == f"/api/blobs/{part['hash']}.glb"
    assert part["color"] is None or COLOR.fullmatch(part["color"])
    assert isinstance(part["changed"], bool) and isinstance(part["stale"], bool)
    if in_step:
        assert part["changed"] is False and part["stale"] is False
    stats = part["stats"]
    assert set(stats) == {"triangles", "bbox_mm", "volume_mm3", "watertight"}
    assert _is_int(stats["triangles"]) and stats["triangles"] > 0
    assert set(stats["bbox_mm"]) == {"min", "max"}
    for corner in stats["bbox_mm"].values():
        assert len(corner) == 3 and all(_is_num(c) for c in corner)
    assert isinstance(stats["watertight"], bool)
    if stats["watertight"]:
        assert _is_num(stats["volume_mm3"]) and stats["volume_mm3"] > 0
    else:
        assert stats["volume_mm3"] is None


def check_summary(summary: dict, *, exact: bool = True) -> None:
    if exact:
        assert set(summary) == SUMMARY_KEYS, summary.keys()
    assert _is_int(summary["seq"]) and summary["seq"] >= 1
    assert TIME.fullmatch(summary["created_at"]), summary["created_at"]
    assert summary["status"] in ("ok", "error")
    assert _is_int(summary["duration_ms"]) and summary["duration_ms"] >= 0
    trigger = summary["trigger"]
    assert set(trigger) == {"kind", "files", "commit"}
    assert trigger["kind"] in TRIGGERS
    assert _strings(trigger["files"])
    if trigger["kind"] == "git":
        assert set(trigger["commit"]) == {"sha", "subject", "author", "date"}
    else:
        assert trigger["commit"] is None
    assert isinstance(summary["geometry_changed"], bool)
    assert _is_int(summary["part_count"]) and _is_int(summary["step_count"])
    assert _strings(summary["changed_parts"])
    assert summary["note"] is None or isinstance(summary["note"], str)
    if summary["status"] == "error":
        assert isinstance(summary["error_summary"], str) and "\n" not in summary["error_summary"]
    else:
        assert summary["error_summary"] is None
    assert set(summary["diffstat"]) == {"added", "removed"}
    assert all(_is_int(v) and v >= 0 for v in summary["diffstat"].values())


def check_snapshot(snapshot: dict) -> None:
    assert set(snapshot) == SNAPSHOT_KEYS, snapshot.keys()
    check_summary(snapshot, exact=False)
    names = [p["name"] for p in snapshot["parts"]]
    assert len(names) == len(set(names)), f"part names are not unique: {names}"
    for part in snapshot["parts"]:
        check_part(part)
    assert snapshot["part_count"] == len(snapshot["parts"])
    assert snapshot["changed_parts"] == [p["name"] for p in snapshot["parts"] if p["changed"]]
    assert snapshot["step_count"] == len(snapshot["steps"])
    for index, step in enumerate(snapshot["steps"]):
        assert set(step) == {"index", "label", "entry", "parts"}
        assert step["index"] == index
        assert isinstance(step["label"], str) and isinstance(step["entry"], str)
        assert step["parts"]
        for part in step["parts"]:
            check_part(part, in_step=True)
    paths = [f["path"] for f in snapshot["files"]]
    assert paths == sorted(set(paths))
    for f in snapshot["files"]:
        assert set(f) == {"path", "status", "hash"}
        assert f["status"] in ("added", "modified", "deleted", "unchanged")
        assert HASH.fullmatch(f["hash"])
    for note in snapshot["notes"]:
        assert set(note) == {"at", "author", "text"}
        assert TIME.fullmatch(note["at"]) and isinstance(note["author"], str)
        assert isinstance(note["text"], str) and note["text"]
    assert snapshot["note"] == (snapshot["notes"][0]["text"] if snapshot["notes"] else None)
    error = snapshot["error"]
    if snapshot["status"] == "error":
        assert set(error) == {"type", "message", "entry", "file", "line", "traceback"}
        assert isinstance(error["type"], str) and isinstance(error["message"], str)
        assert isinstance(error["entry"], str)
        assert error["file"] is None or isinstance(error["file"], str)
        assert error["line"] is None or _is_int(error["line"])
        assert error["traceback"] is None or isinstance(error["traceback"], str)
    else:
        assert error is None


def check_session(session: dict) -> None:
    assert set(session) == SESSION_KEYS, session.keys()
    assert session["contract"] == 1
    assert isinstance(session["app_version"], str) and isinstance(session["project"], str)
    assert isinstance(session["root"], str) and isinstance(session["read_only"], bool)
    assert session["status"] in ("idle", "building")
    build = session["build"]
    if session["status"] == "building":
        assert set(build) == {"build_id", "started_at", "entries", "files"}
        assert isinstance(build["build_id"], str) and TIME.fullmatch(build["started_at"])
        assert _strings(build["entries"]) and _strings(build["files"])
    else:
        assert build is None
    assert _strings(session["watching"]) and _strings(session["entries"])
    assert _is_int(session["latest_seq"]) and session["latest_seq"] >= 0
    assert session["units"] == "mm" and session["up_axis"] == "+Z"


def check_diff(diff: dict) -> None:
    assert set(diff) == {"from", "to", "files"}
    assert _is_int(diff["from"]) and _is_int(diff["to"])
    for f in diff["files"]:
        assert set(f) == {"path", "status", "added", "removed", "unified"}
        assert f["status"] in ("added", "modified", "deleted")
        assert _is_int(f["added"]) and _is_int(f["removed"]) and isinstance(f["unified"], str)


def check_error_body(body: dict) -> None:
    """Every API error is {"error": "<code>", "message": "..."}."""
    assert set(body) == {"error", "message"}
    assert isinstance(body["error"], str) and re.fullmatch(r"[a-z_]+", body["error"])
    assert isinstance(body["message"], str) and body["message"]
