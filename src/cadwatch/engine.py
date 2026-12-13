"""The build engine: picks what to build, runs it, and turns every completed build into a snapshot.

Everything here runs on the asyncio loop and it is the only code that writes to the store.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import __version__, builder, capture, diffing, mesh
from .config import Config
from .events import EventBus
from .store import Store, _write_atomic

log = logging.getLogger("cadwatch")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
NO_GEOMETRY = (
    "{entry} ran but produced no geometry: call show(obj) from cadwatch_capture, "
    "or set capture.outputs in cadwatch.toml"
)
NOTES_FILE = "pending-notes.json"  # in the store: notes posted but not attached yet
BUILD_CONFIG_FILE = "build-config.json"  # in the store: what the newest snapshot was built with


class ReadOnly(Exception):
    """This server only serves stored snapshots."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class _Pending:
    """Everything that asked for a build since the last one started."""

    files: set = field(default_factory=set)
    entries: set = field(default_factory=set)
    everything: bool = False
    manual: bool = False
    initial: bool = False

    def __bool__(self) -> bool:
        return bool(self.files or self.manual or self.initial)


@dataclass
class _EntryBuild:
    log: str = ""
    parts: list = field(default_factory=list)
    steps: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    error: dict | None = None


class Engine:
    def __init__(
        self,
        config: Config,
        store: Store,
        bus: EventBus | None = None,
        *,
        read_only: bool = False,
        file_trigger: str = "file",
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.config = config
        self.store = store
        self.bus = bus or EventBus()
        self.read_only = read_only
        self.status = "idle"
        self.build_info: dict | None = None
        self._file_trigger = file_trigger  # the demo labels its file-triggered builds "demo"
        self._now = now
        self._pending = _Pending()
        self._notes: list[dict] = [] if read_only else _saved_notes(store.directory / NOTES_FILE)
        self._last = store.snapshot(store.latest_seq)
        self._frozen: dict[str, str] = {}  # the sources of the running (or last) build
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._lock = asyncio.Lock()

    # ---- what the server and the CLI call -------------------------------------------------

    def session(self) -> dict:
        cfg = self.config
        watching = dict.fromkeys(cfg.watch_paths + cfg.entry_globs)  # the entries are watched too
        return {
            "contract": 1,
            "app_version": __version__,
            "project": cfg.name,
            "root": str(cfg.root),
            "read_only": self.read_only,
            "status": self.status,
            "build": self.build_info,
            "watching": [] if self.read_only else [*watching],
            "entries": cfg.entries(),
            "latest_seq": self.store.latest_seq,
            "units": "mm",
            "up_axis": "+Z",
        }

    def start(self) -> None:
        """Queue the startup build of every entry. It is skipped when the newest snapshot built OK,
        its sources match the disk and the build configuration has not changed since."""
        if not self.read_only:
            self._pending.initial = self._pending.everything = True
            saved = _read_json(self.store.directory / BUILD_CONFIG_FILE)
            if saved != self._build_config(self.config.entries()):
                self._pending.manual = True  # build even if the sources did not change
            self._kick()

    def files_changed(self, paths: Iterable[str]) -> None:
        """The watcher reports changed paths under the root (relative posix paths), debounced.

        A path may be a file or a directory, watched or not: a moved or renamed directory comes as
        the directory's own path. What counts is every watched file at or under a path that is on
        disk, in the last snapshot or in the sources frozen by a running build. A path that is
        none of these is the temp file of an atomic save, come and gone, and is dropped.
        """
        if self.read_only:
            return
        cfg = self.config
        last = diffing.tree(self._last["files"]) if self._last else {}
        paths = set(paths)
        dirs = tuple(p + "/" for p in paths)
        files = sorted(
            f
            for f in {*last, *self._frozen, *cfg.watched_files()}
            if cfg.is_watched(f) and (f in paths or f.startswith(dirs))
        )
        if not files:
            return
        self.bus.publish("file_changed", {"files": files, "at": iso(self._now())})
        self._pending.files.update(files)
        self._kick()

    def request_rebuild(self, entries: list[str] | None = None) -> None:
        """Queue a manual build of the given entries, or of all. ValueError for an unknown entry."""
        if self.read_only:
            raise ReadOnly
        if entries is None:
            self._pending.everything = True
        else:
            unknown = sorted(set(entries) - set(self.config.entries()))
            if unknown:
                raise ValueError(f"not a build entry: {', '.join(unknown)}")
            self._pending.entries.update(entries)
        self._pending.manual = True
        self._kick()

    def add_note(self, text: str, author: str = "agent") -> dict:
        """Keep a note for the next build that starts."""
        if self.read_only:
            raise ReadOnly
        note = {"at": iso(self._now()), "author": author, "text": text}
        self._notes.append(note)
        self._save(NOTES_FILE, self._notes)  # so that a restart before the next build keeps it
        self.bus.publish("note", {**note, "attached_to": "next"})
        return note

    async def wait_idle(self) -> None:
        """Return once nothing is building or queued. Needs run() to be going."""
        await self._idle.wait()

    async def run(self) -> None:
        """The one build worker. Requests that arrive during a build merge into one follow-up."""
        while True:
            await self._wake.wait()
            self._wake.clear()
            while self._pending:
                pending, self._pending = self._pending, _Pending()
                kind = (
                    "initial"
                    if pending.initial
                    else self._file_trigger
                    if pending.files
                    else "manual"
                )
                try:
                    await self.build(
                        kind,
                        files=sorted(pending.files),
                        # build() adds every entry when a shared module changed
                        entries=None if pending.everything else [*pending.entries, *pending.files],
                        skip_unchanged=not pending.manual,
                    )
                except Exception:  # one broken build must not stop the worker
                    log.exception("build failed unexpectedly")
            self._idle.set()

    # ---- one build cycle --------------------------------------------------------------------

    async def build(
        self,
        kind: str = "manual",
        *,
        files: Iterable[str] = (),
        entries: list[str] | None = None,
        commit: dict | None = None,
        notes: Iterable[dict] = (),
        skip_unchanged: bool = False,
    ) -> dict | None:
        """Run one build now and return its SnapshotSummary.

        entries=None builds every entry. Given entries are a minimum (paths that are not entries
        are left out): every entry whose source changed since the previous snapshot is added, and
        a changed non-entry file builds all. With skip_unchanged, returns None without building
        when the watched sources are byte-identical to the previous snapshot's and that one built
        OK, or nothing would be built. A failed build is retried, as its fix (the environment,
        cadwatch.toml) may lie outside the sources.
        """
        async with self._lock:
            return await self._build(
                kind, sorted(files), entries, commit, list(notes), skip_unchanged
            )

    async def _build(self, kind, files, entries, commit, notes, skip_unchanged) -> dict | None:
        cfg, prev = self.config, self._last
        started = self._now()
        sources = self._frozen = self._freeze()
        old = diffing.tree(prev["files"]) if prev else {}
        known = cfg.entries()
        if entries is not None:
            # Also build what changed on disk since the last snapshot but was not reported yet:
            # this snapshot freezes its new text, so a later report would find nothing to build.
            dirty = {p for p in old.keys() | sources.keys() if old.get(p) != sources.get(p)}
            entries = None if any(not cfg.is_entry(p) for p in dirty) else [*entries, *dirty]
        entries = known if entries is None else [e for e in known if e in set(entries)]
        if skip_unchanged and prev and sources == old and (prev["status"] == "ok" or not entries):
            return None
        seq = self.store.latest_seq + 1
        build_id = f"b{seq}"
        # posted notes leave the queue only once their snapshot is written, so a crash keeps them
        taken = len(self._notes)
        notes = self._notes[:taken] + notes
        self._set_status(
            "building",
            {"build_id": build_id, "started_at": iso(started), "entries": entries, "files": files},
        )
        try:
            self.bus.publish(
                "build_started",
                {"build_id": build_id, "entries": entries, "files": files, "at": iso(started)},
            )
            # shortcut: output files can't be told apart between entries that run at the same time,
            # so capture.outputs builds one entry at a time; upgrade with a per-entry output dir.
            slots = asyncio.Semaphore(1 if cfg.outputs else cfg.jobs)
            runs = [asyncio.ensure_future(self._run_entry(e, build_id, slots)) for e in entries]
            try:
                built = dict(zip(entries, await asyncio.gather(*runs), strict=True))
            except BaseException:  # one run crashed: gather leaves the others going, so stop them
                for run in runs:
                    run.cancel()
                raise

            prev_parts, prev_steps = _by_entry(prev, "parts"), _by_entry(prev, "steps")
            groups: dict[str, list] = {}
            steps: list[dict] = []
            errors: list[dict] = []
            carried = None
            for entry in known:
                result = built.get(entry)
                notes += result.notes if result else []
                if result and not result.error:
                    groups[entry] = result.parts
                    entry_steps = result.steps
                else:
                    # A failed entry keeps its last good parts, marked stale. An entry that was not
                    # rebuilt carries over as it was, stale or not. A raw name holds no "/", so a
                    # name's last segment is the raw name.
                    groups[entry] = [
                        {**p, "_raw": p["name"].split("/")[-1], "stale": p["stale"] or bool(result)}
                        for p in prev_parts.get(entry, [])
                    ]
                    entry_steps = prev_steps.get(entry, [])
                    if result:
                        errors.append(result.error)
                    elif not groups[entry] and prev and (prev["error"] or {}).get("entry") == entry:
                        carried = prev["error"]  # no good parts to show: its error must stay
                steps += [{**s, "entry": entry} for s in entry_steps]
            parts = _name_parts(groups)
            before = {p["name"]: p["hash"] for p in prev["parts"]} if prev else {}
            for p in parts:
                p["changed"] = before.get(p["name"]) != p["hash"]

            snapshot_files = diffing.file_statuses(prev["files"] if prev else None, sources)
            diffs = diffing.diff_files(
                prev["files"] if prev else [],
                snapshot_files,
                lambda h: self.store.read_blob(h, "src"),
            )
            error = errors[0] if errors else carried
            snapshot = {
                "seq": seq,
                "created_at": iso(self._now()),
                "status": "error" if error else "ok",
                "duration_ms": max(0, round((self._now() - started).total_seconds() * 1000)),
                "trigger": {"kind": kind, "files": files, "commit": commit},
                "geometry_changed": {p["name"]: p["hash"] for p in parts} != before,
                "part_count": len(parts),
                "changed_parts": [p["name"] for p in parts if p["changed"]],
                "step_count": len(steps),
                "note": notes[0]["text"] if notes else None,
                "error_summary": builder.summarize_error(error) if error else None,
                "diffstat": diffing.diffstat(diffs),
                "parts": parts,
                "steps": [
                    {"index": i, "label": s["label"], "entry": s["entry"], "parts": s["parts"]}
                    for i, s in enumerate(steps)
                ],
                "files": snapshot_files,
                "notes": notes,
                "error": error,
            }
            build_log = "".join(f"=== {e} ===\n{_ends_nl(built[e].log)}" for e in entries)
            self.store.write_snapshot(snapshot, build_log)
            self._last = snapshot
            if taken:
                del self._notes[:taken]
                self._save(NOTES_FILE, self._notes)
            self._save(BUILD_CONFIG_FILE, self._build_config(known))
            self.store.prune(cfg.max_snapshots)
            # the row the store serves, so the event and GET /api/snapshots never disagree
            row = self.store.summaries(seq - 1, 1)[0]
            self.bus.publish("snapshot", row)
            return row
        finally:
            self._set_status("idle", None)

    def _freeze(self) -> dict[str, str]:
        """Store every watched file as a blob: this snapshot's sources, whatever changes later."""
        frozen = {}
        for rel in self.config.watched_files():
            try:
                data = (self.config.root / rel).read_bytes()
            except OSError:  # deleted between the listing and the read
                continue
            frozen[rel] = self.store.put_blob(data, "src")
        return frozen

    async def _run_entry(self, entry: str, build_id: str, slots: asyncio.Semaphore) -> _EntryBuild:
        cfg = self.config

        def on_line(stream: str, line: str) -> None:
            self.bus.publish(
                "build_log", {"build_id": build_id, "entry": entry, "stream": stream, "line": line}
            )

        def explain(out: _EntryBuild) -> None:
            # the log always ends by saying why the entry failed, even when the process said nothing
            line = f"cadwatch: {builder.summarize_error(out.error)}"
            on_line("stderr", line)
            out.log = _ends_nl(out.log) + line + "\n"

        async with slots:
            capture_dir = Path(tempfile.mkdtemp(prefix="cadwatch-"))
            try:
                outputs_before = capture.outputs_signature(cfg)
                run = await builder.run_entry(cfg, entry, capture_dir, on_line)
                out = _EntryBuild(log=run.log)
                if run.exit_code != 0:
                    out.error = builder.parse_error(run, cfg.root)
                    for item in capture.read_manifest(capture_dir):
                        if item["kind"] == "note":  # a failed script's notes still count
                            await self._collect(entry, item, out)
                    explain(out)
                    return out
                items = capture.read_manifest(capture_dir)
                items += [
                    {"kind": "part", "name": PurePosixPath(rel).stem, "path": cfg.root / rel}
                    for rel in capture.changed_outputs(cfg, outputs_before)
                ]
                try:
                    for item in items:
                        warning = await self._collect(entry, item, out)
                        if warning:
                            on_line("stderr", warning)
                            out.log = _ends_nl(out.log) + warning + "\n"
                except mesh.MeshError as e:
                    # e names the shim's numbered copy of the file (0002.stl): name the call instead
                    what = (
                        f"step {str(item.get('label') or 'step')!r}"
                        if item["kind"] == "step"
                        else f"part {_clean_name(item.get('name'))!r}"
                    )
                    reason = str(e).removeprefix(f"{item['path'].name}: " if "file" in item else "")
                    out.error = _error("MeshError", f"{what}: {reason}", entry)
                for step in out.steps:
                    step["parts"] = _name_parts({entry: step["parts"]})
                if not out.error and not out.parts:
                    out.error = _error("NoGeometry", NO_GEOMETRY.format(entry=entry), entry)
                if out.error:
                    explain(out)
                return out
            finally:
                shutil.rmtree(capture_dir, ignore_errors=True)

    async def _collect(self, entry: str, item: dict, out: _EntryBuild) -> str | None:
        """Make a part, a step part or a note of a captured item; returns a warning line or None."""
        if item["kind"] == "note":
            text = str(item.get("text") or "").strip()[:2000]
            if text:
                out.notes.append({"at": iso(self._now()), "author": "script", "text": text})
            return None
        converted = await asyncio.to_thread(mesh.convert, item["path"])
        self.store.put_blob(converted.glb, "glb")
        color = item.get("color")
        part = {
            "_raw": _clean_name(item.get("name")),
            "entry": entry,
            "hash": converted.hash,
            "url": f"/api/blobs/{converted.hash}.glb",
            "color": color if isinstance(color, str) and COLOR.fullmatch(color) else None,
            "changed": False,
            "stale": False,
            "stats": converted.stats,
        }
        if item["kind"] == "step":
            label = str(item.get("label") or "step")
            # consecutive step() calls with one label are one step with several parts
            if not out.steps or out.steps[-1]["label"] != label:
                out.steps.append({"label": label, "parts": []})
            out.steps[-1]["parts"].append(part)
        else:
            out.parts.append(part)
        triangles = converted.stats["triangles"]
        if triangles > mesh.TRIANGLE_WARN:
            return (
                f"cadwatch: warning: {part['_raw']!r} has {triangles:,} triangles; "
                "the viewer may be slow above 2,000,000 (cadwatch does not decimate meshes)"
            )
        return None

    def _set_status(self, status: str, build: dict | None) -> None:
        if (status, build) != (self.status, self.build_info):
            self.status, self.build_info = status, build
            self.bus.publish("status", {"status": status, "build": build})

    def _kick(self) -> None:
        self._idle.clear()
        self._wake.set()

    def _build_config(self, entries: list[str]) -> dict:
        """What decides a build's result besides the sources; start() rebuilds when it changed."""
        cfg = self.config
        return {
            "entries": entries,
            "command": list(cfg.command),
            "outputs": list(cfg.outputs),
            "timeout_s": cfg.timeout_s,
        }

    def _save(self, name: str, data) -> None:
        try:
            _write_atomic(self.store.directory / name, json.dumps(data).encode())
        except OSError as e:  # only a restart is affected; the build itself must not fail
            log.warning("could not write %s: %s", name, e)


def _error(type_: str, message: str, entry: str) -> dict:
    return {
        "type": type_,
        "message": message,
        "entry": entry,
        "file": None,
        "line": None,
        "traceback": None,
    }


def _ends_nl(text: str) -> str:
    return text if not text or text.endswith("\n") else text + "\n"


def _clean_name(name) -> str:
    # "/" is kept for the entry-stem prefix
    return (str(name).strip().replace("/", "-") if name is not None else "")[:100] or "part"


def _read_json(path: Path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):  # missing or damaged
        return None


def _saved_notes(path: Path) -> list[dict]:
    """The pending notes saved at path; [] when the file is missing or damaged."""
    notes = _read_json(path)
    keys = ("at", "author", "text")
    return [
        {k: n[k] for k in keys}
        for n in (notes if isinstance(notes, list) else [])
        if isinstance(n, dict) and all(isinstance(n.get(k), str) for k in keys)
    ]


def _by_entry(snapshot: dict | None, key: str) -> dict[str, list]:
    grouped: dict[str, list] = {}
    for item in snapshot[key] if snapshot else []:
        grouped.setdefault(item["entry"], []).append(item)
    return grouped


def _name_parts(groups: dict[str, list]) -> list[dict]:
    """Give every part its final, unique name: "-2", "-3" for a name repeated within an entry,
    then, for a name that several entries use, the entry stem as a prefix ("a/part"), or the
    whole entry path when two of those entries share a stem ("parts/x/a.py/part").

    A name depends only on its entry, its raw name and the entries using that raw name, so a
    part carried over from an entry that was not rebuilt gets back the name it had."""
    raw = {entry: _unique([p["_raw"] for p in parts]) for entry, parts in groups.items()}
    stems = {entry: PurePosixPath(entry).stem for entry in groups}
    owners: dict[str, list[str]] = {}  # raw name -> the stems of the entries that use it
    for entry, names in raw.items():
        for name in names:
            owners.setdefault(name, []).append(stems[entry])
    named = []
    for entry, names in raw.items():
        for name, p in zip(names, groups[entry], strict=True):
            users, stem = owners[name], stems[entry]
            prefix = "" if len(users) == 1 else entry if users.count(stem) > 1 else stem
            named.append(
                {
                    "name": f"{prefix}/{name}" if prefix else name,
                    **{k: v for k, v in p.items() if k not in ("name", "_raw")},
                }
            )
    return named


def _unique(names: list[str]) -> list[str]:
    """names with a "-2", "-3", ... suffix on each repeat."""
    used: set[str] = set()
    unique = []
    for base in names:
        name, n = base, 2
        while name in used:
            name, n = f"{base}-{n}", n + 1
        used.add(name)
        unique.append(name)
    return unique
