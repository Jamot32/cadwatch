"""The snapshot store: a directory of snapshots, logs and content-addressed blobs.

    <dir>/snapshots/000012.json   the full Snapshot
    <dir>/logs/000012.log
    <dir>/blobs/<sha256>.glb      and <sha256>.src: immutable, named by the hash of their bytes

One writer only: the engine, on the asyncio loop. Readers (the HTTP handlers) share that loop.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger("cadwatch")
BLOB_EXTS = ("glb", "src")
HEX64 = re.compile(r"[0-9a-f]{64}")
SNAPSHOT_FILE = re.compile(r"([0-9]{6,})\.json")
# a "\ud800" escape, or the same lone surrogate as raw bytes, which json.loads lets through
SURROGATE = re.compile(rb"\\u[dD][89a-fA-F]|\xed[\xa0-\xbf]")
TMP_PREFIX = ".tmp-"

SUMMARY_KEYS = (
    "seq",
    "created_at",
    "status",
    "duration_ms",
    "trigger",
    "geometry_changed",
    "part_count",
    "changed_parts",
    "step_count",
    "note",
    "error_summary",
    "diffstat",
)


def summary(snapshot: dict) -> dict:
    """The SnapshotSummary of a full Snapshot."""
    return {key: snapshot[key] for key in SUMMARY_KEYS}


class Store:
    def __init__(self, directory: Path) -> None:
        """Open or create the store. Reads the existing snapshots once to index their summaries.

        A snapshot file that cannot be parsed (a crash mid-write cannot cause one, writes are
        atomic, but a user may damage one) is skipped with a warning on stderr, not fatal.
        """
        self.directory = Path(directory)
        self._snapshots = self.directory / "snapshots"
        self._logs = self.directory / "logs"
        self._blobs = self.directory / "blobs"
        for d in (self._snapshots, self._logs, self._blobs):
            d.mkdir(parents=True, exist_ok=True)
        seqs = sorted(
            int(m[1]) for p in self._snapshots.iterdir() if (m := SNAPSHOT_FILE.fullmatch(p.name))
        )
        # a damaged newest file still counts, so its seq is never reused
        self._latest = seqs[-1] if seqs else 0
        self._index: dict[int, dict] = {}  # seq -> SnapshotSummary, ascending
        for seq in seqs:
            path = self._snapshot_path(seq)
            try:
                self._index[seq] = summary(_load(path.read_bytes()))
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
                logger.warning("skipping unreadable snapshot %s: %s", path, e)

    @property
    def latest_seq(self) -> int:
        """The highest seq ever written here, 0 for an empty store. Never goes down."""
        return self._latest

    def put_blob(self, data: bytes, ext: str) -> str:
        """Store bytes under their sha256 and return the hex hash. ext is "glb" or "src".

        Writing is atomic (temp file in the same directory, then os.replace) and a blob that
        already exists is left untouched.
        """
        if ext not in BLOB_EXTS:
            raise ValueError(f"unknown blob type: {ext!r}")
        digest = hashlib.sha256(data).hexdigest()
        path = self._blobs / f"{digest}.{ext}"
        if not path.exists():
            _write_atomic(path, data)
        return digest

    def blob_path(self, hash: str, ext: str) -> Path | None:
        """The blob's path, or None when hash is not 64 lowercase hex chars or no such blob exists.

        This is the only way a request reaches the blobs directory, so it must be impossible to
        make it return a path outside it.
        """
        if not isinstance(hash, str) or not HEX64.fullmatch(hash) or ext not in BLOB_EXTS:
            return None
        path = self._blobs / f"{hash}.{ext}"
        return path if path.is_file() else None

    def read_blob(self, hash: str, ext: str) -> bytes | None:
        path = self.blob_path(hash, ext)
        try:
            return path.read_bytes() if path else None
        except OSError:
            return None

    def write_snapshot(self, snapshot: dict, log: str) -> None:
        """Write the log, then the snapshot (atomically, temp file then os.replace).

        snapshot["seq"] must be latest_seq + 1, else ValueError: seq is never reused or skipped.
        """
        seq = snapshot["seq"]
        if seq != self._latest + 1:
            raise ValueError(f"snapshot seq must be {self._latest + 1}, got {seq!r}")
        # a missing key or an unserialisable value fails here, before anything is written
        summary(snapshot)
        data = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
        # "replace": a lone surrogate (say, from an undecodable file name) must not lose the build
        encoded = data.encode("utf-8", "replace")
        _write_atomic(self._log_path(seq), log.encode("utf-8", "replace"))
        _write_atomic(self._snapshot_path(seq), encoded)
        # what was written, not `row`: a surrogate left in the index fails every UTF-8 response
        self._index[seq] = summary(json.loads(encoded))
        self._latest = seq

    def snapshot(self, seq: int) -> dict | None:
        """The full Snapshot, or None for an unknown (or pruned) seq, including seq <= 0."""
        if seq not in self._index:
            return None
        try:
            return _load(self._snapshot_path(seq).read_bytes())
        except (OSError, ValueError, RecursionError):
            return None

    def log(self, seq: int) -> str | None:
        if seq not in self._index:
            return None
        try:
            return self._log_path(seq).read_bytes().decode("utf-8", "replace")
        except OSError:
            return None

    def summaries(self, after: int = 0, limit: int = 500) -> list[dict]:
        """SnapshotSummary of every stored snapshot with seq > after, ascending, at most limit."""
        return [s for seq, s in self._index.items() if seq > after][: max(limit, 0)]

    def prune(self, max_snapshots: int) -> None:
        """Retention: delete the oldest snapshots (and logs) beyond max_snapshots, then delete
        every blob no remaining snapshot refers to (parts, step parts and files). Does nothing
        when nothing is over the limit. latest_seq is unaffected.
        """
        # keep at least one: latest_seq is read back from the newest snapshot file
        excess = len(self._index) - max(max_snapshots, 1)
        if excess <= 0:
            return
        # Errors are swallowed from here on: the new snapshot is already written and its event must
        # still go out. A blob that fails to delete (held open on Windows) goes on the next prune.
        for seq in list(self._index)[:excess]:
            del self._index[seq]
            _remove(self._snapshot_path(seq))
            _remove(self._log_path(seq))
        # shortcut: rereads every remaining snapshot, fine for a few thousand; keep each one's
        # hashes in the index if pruning ever shows up in build times.
        keep = set()
        for seq in self._index:
            try:
                snap = self.snapshot(seq)
                parts = snap["parts"] + [p for step in snap["steps"] for p in step["parts"]]
                keep.update(f"{p['hash']}.glb" for p in parts)
                keep.update(f"{f['hash']}.src" for f in snap["files"])
            except (KeyError, TypeError):  # gone or damaged, so its blobs are unknown: keep all
                return
        with contextlib.suppress(OSError):
            for path in [
                *self._blobs.iterdir(),
                *self._snapshots.glob(TMP_PREFIX + "*"),
                *self._logs.glob(TMP_PREFIX + "*"),
            ]:
                if path.name not in keep:  # unreferenced, or a temp file left by a crash
                    _remove(path)

    def _snapshot_path(self, seq: int) -> Path:
        return self._snapshots / f"{seq:06d}.json"

    def _log_path(self, seq: int) -> Path:
        return self._logs / f"{seq:06d}.log"


def _load(raw: bytes):
    """json.loads, with each lone surrogate replaced by "?", as write_snapshot does."""
    data = json.loads(raw)
    if SURROGATE.search(raw):  # never in a file written here, only in a foreign one
        data = json.loads(json.dumps(data, ensure_ascii=False).encode("utf-8", "replace"))
    return data


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=TMP_PREFIX)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        _remove(Path(tmp))
        raise


def _remove(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()
