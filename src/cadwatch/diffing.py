"""Source diffs between snapshots. A snapshot's "files" list is the unit everything works on."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable

NO_NEWLINE = "\n\\ No newline at end of file\n"


def tree(files: list[dict]) -> dict[str, str]:
    """{path: hash} of the files that exist at a snapshot, i.e. without the "deleted" ones."""
    return {f["path"]: f["hash"] for f in files if f["status"] != "deleted"}


def file_statuses(prev_files: list[dict] | None, current: dict[str, str]) -> list[dict]:
    """The contract's `files` list for a new snapshot, sorted by path.

    `current` is {path: hash} of every watched file now. Compared with tree(prev_files):
    "added", "modified", "unchanged", plus one "deleted" entry (keeping the last hash, so the
    last content stays readable) for each file that was there and is gone. With prev_files None
    (first snapshot) everything is "added".
    """
    before = tree(prev_files or [])
    files = [
        {"path": p, "status": "deleted", "hash": h} for p, h in before.items() if p not in current
    ]
    for path, h in current.items():
        old = before.get(path)
        status = "added" if old is None else "unchanged" if old == h else "modified"
        files.append({"path": path, "status": status, "hash": h})
    return sorted(files, key=lambda f: f["path"])


def diff_files(
    old_files: list[dict], new_files: list[dict], read: Callable[[str], bytes | None]
) -> list[dict]:
    """Changed files between two snapshots' file lists, sorted by path.

    Each is {"path", "status": "added"|"modified"|"deleted", "added": int, "removed": int,
    "unified": str}. Compares tree(old_files) with tree(new_files), so it works for any pair of
    snapshots, not just neighbours. `read(hash)` returns a blob's bytes (None if missing, treated
    as empty). `unified` is difflib's unified diff with "a/<path>" and "b/<path>" headers
    ("/dev/null" on the missing side), 3 lines of context, text decoded as UTF-8 with
    errors="replace"; a file with a NUL byte gives "Binary files differ" and 0/0. added/removed
    count the "+"/"-" lines without the headers.
    """
    old, new = tree(old_files), tree(new_files)
    diffs = []
    for path in sorted(old.keys() | new.keys()):
        a, b = old.get(path), new.get(path)
        if a == b:
            continue
        status = "added" if a is None else "deleted" if b is None else "modified"
        a_data, b_data = ((read(h) or b"") if h else b"" for h in (a, b))
        if b"\0" in a_data or b"\0" in b_data:
            added, removed, unified = 0, 0, "Binary files differ"
        else:
            lines = list(
                difflib.unified_diff(
                    _lines(a_data),
                    _lines(b_data),
                    f"a/{path}" if a else "/dev/null",
                    f"b/{path}" if b else "/dev/null",
                    n=3,
                )
            )
            body = lines[2:]  # by position: an added "++x" line starts with "+++" too
            added = sum(line[0] == "+" for line in body)
            removed = sum(line[0] == "-" for line in body)
            unified = "".join(line if line.endswith("\n") else line + NO_NEWLINE for line in lines)
        diffs.append(
            {"path": path, "status": status, "added": added, "removed": removed, "unified": unified}
        )
    return diffs


def diffstat(diffs: list[dict]) -> dict:
    """{"added": total, "removed": total} over diff_files() output."""
    return {
        "added": sum(d["added"] for d in diffs),
        "removed": sum(d["removed"] for d in diffs),
    }


def snapshot_diff(store, seq: int, against: int | None = None) -> dict | None:
    """The body of GET /api/snapshots/{seq}/diff, or None when seq (or a given against) is unknown.

    {"from": against, "to": seq, "files": diff_files(...)}. `against` defaults to seq - 1; when
    that snapshot does not exist (seq is the first one, or it was pruned) the comparison is with
    an empty tree and "from" is 0. An explicit against=0 means the empty tree too, so a client can
    send back the "from" it was given.
    """
    new = store.snapshot(seq)
    if new is None:
        return None
    if not against:
        old = store.snapshot(seq - 1) if against is None else None
        against = seq - 1 if old else 0
    else:
        old = store.snapshot(against)
        if old is None:
            return None
    return {
        "from": against,
        "to": seq,
        "files": diff_files(
            old["files"] if old else [], new["files"], lambda h: store.read_blob(h, "src")
        ),
    }


def _lines(data: bytes) -> list[str]:
    # split on "\n" only: str.splitlines also splits on "\r", "\f" and Unicode separators
    return re.findall(r".*\n|.+", data.decode("utf-8", "replace"))
