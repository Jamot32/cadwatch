"""The build engine, against CONTRACT.md "Build semantics the UI can rely on" and the brief's
"Build logic", and the event bus.

Most tests replace builder.run_entry with Fake, an in-process stand-in that plays a short script
per entry. A few run real subprocesses to prove the real path.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from functools import cache

import pytest
import trimesh

import contract
from cadwatch import builder, events, mesh
from cadwatch.builder import RunResult
from cadwatch.engine import Engine, ReadOnly
from cadwatch.events import CLOSED, EventBus, format_sse
from cadwatch.store import Store, summary

A, B, LIB = "parts/a.py", "parts/b.py", "lib/util.py"
FILES = {A: "a = 1\n", B: "b = 1\n", LIB: "u = 1\n"}
TRACEBACK = """\
Traceback (most recent call last):
  File "parts/a.py", line 3, in <module>
    print(hole_d)
NameError: name 'hole_d' is not defined"""
FAIL = [*(("err", line) for line in TRACEBACK.splitlines()), ("exit", 1)]


def toml(extra: str = "") -> str:
    return f"""
[watch]
paths = ["parts/**/*.py", "lib/**/*.py"]
[build]
entries = ["parts/*.py"]
command = [{sys.executable!r}, "{{entry}}"]
jobs = 2
{extra}
"""


@cache
def stl(size: float) -> bytes:
    """A binary STL of a cube with this edge length, centred on the origin."""
    return trimesh.creation.box(extents=(size, size, size)).export(file_type="stl")


def write(cfg, rel: str, text: str) -> None:
    path = cfg.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class Fake:
    """Stands in for builder.run_entry. scripts[entry] is a list of actions, played in order:

    ("show", name, size[, color])  a part, a cube        ("step", label, size)  a step part
    ("raw", data)                  a part file of bytes  ("note", text)         a script note
    ("out" | "err", line)          a log line            ("call", fn)           fn() mid-run
    ("wait", event)                await event.wait()
    ("exit", code) | ("timeout",) | ("start_error", text): how the run ends (default: exit 0)
    """

    DEFAULT = [("show", "part", 10)]

    def __init__(self) -> None:
        self.scripts: dict[str, list] = {}
        self.runs: list[str] = []  # entries, in the order their runs started
        self.active = self.peak = 0

    async def run_entry(self, config, entry, capture_dir, on_line) -> RunResult:
        self.runs.append(entry)
        self.active += 1
        self.peak = max(self.peak, self.active)
        log, err, files = [], [], []
        code, timed_out, start_error = 0, False, None

        def record(kind, data=None, **item):
            if data is not None:
                files.append(f"{len(files) + 1:04d}.stl")
                (capture_dir / files[-1]).write_bytes(data)
                item["file"] = files[-1]
            blank = dict.fromkeys(("name", "label", "file", "color", "text"))
            with open(capture_dir / "manifest.jsonl", "a") as f:
                f.write(json.dumps({**blank, "kind": kind, **item}) + "\n")

        try:
            await asyncio.sleep(0)  # let the other entries start, so overlap shows in peak
            for action, *args in self.scripts.get(entry, self.DEFAULT):
                if action == "show":
                    record("part", stl(args[1]), name=args[0], color=(args[2:] or [None])[0])
                elif action == "step":
                    record("step", stl(args[1]), label=args[0])
                elif action == "raw":
                    record("part", args[0], name="raw")
                elif action == "note":
                    record("note", text=args[0])
                elif action in ("out", "err"):
                    log.append(args[0] + "\n")
                    err += [args[0] + "\n"] if action == "err" else []
                    on_line("stdout" if action == "out" else "stderr", args[0])
                elif action == "call":
                    args[0]()
                elif action == "wait":
                    await args[0].wait()
                elif action == "exit":
                    code = args[0]
                elif action == "timeout":
                    code, timed_out = None, True
                elif action == "start_error":
                    code, start_error = None, args[0]
        finally:
            self.active -= 1
        return RunResult(entry, code, timed_out, 5, "".join(log), "".join(err), start_error)


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(builder, "run_entry", f.run_entry)
    return f


class Harness:
    """An engine on the project's store, recording every event as (name, data)."""

    timeout = 5  # seconds for a whole play(); real subprocesses get more

    def __init__(self, cfg, **kw) -> None:
        self.cfg = cfg
        self.store = Store(cfg.root / ".cadwatch")
        self.bus = EventBus()
        self.events: list[tuple[str, dict]] = []
        self.bus.listeners.append(lambda _id, name, data: self.events.append((name, data)))
        self.engine = Engine(cfg, self.store, self.bus, **kw)

    def play(self, body):
        """asyncio.run(body()) with the worker going; bounded, so a deadlock fails fast."""

        async def main():
            worker = asyncio.ensure_future(self.engine.run())
            try:
                return await asyncio.wait_for(body(), self.timeout)
            finally:
                worker.cancel()

        return asyncio.run(main())

    def boot(self):
        """start() and wait: the startup build."""

        async def body():
            self.engine.start()
            await self.engine.wait_idle()

        return self.play(body)

    def latest(self) -> dict | None:
        return self.store.snapshot(self.store.latest_seq)

    def named(self, name: str) -> list[dict]:
        return [data for n, data in self.events if n == name]

    async def rebuild(self, entries=None) -> dict:
        self.engine.request_rebuild(entries)
        await self.engine.wait_idle()
        return self.latest()

    async def change(self, *rels: str) -> dict:
        """Edit the files on disk, report them as the watcher would, and wait for the build."""
        for rel in rels:
            path = self.cfg.root / rel
            path.write_text(path.read_text() + "# edited\n")
        self.engine.files_changed(rels)
        await self.engine.wait_idle()
        return self.latest()


def names(snapshot: dict) -> list[str]:
    return [p["name"] for p in snapshot["parts"]]


def statuses(snapshot: dict) -> dict[str, str]:
    return {f["path"]: f["status"] for f in snapshot["files"]}


# ---- a whole build -------------------------------------------------------------------------


def test_first_build(project, fake):
    h = Harness(project(FILES))
    building = []
    fake.scripts[A] = [
        ("call", lambda: building.append(h.engine.session())),
        ("out", "hello a"),
        ("show", "pa", 10),
    ]
    fake.scripts[B] = [("err", "warn b"), ("show", "pb", 20, "#d9a441")]
    contract.check_session(h.engine.session())
    h.boot()

    snap = h.store.snapshot(1)
    contract.check_snapshot(snap)
    assert h.store.latest_seq == snap["seq"] == 1
    assert snap["trigger"] == {"kind": "initial", "files": [], "commit": None}
    assert (snap["status"], snap["error"], snap["geometry_changed"]) == ("ok", None, True)
    assert [(p["name"], p["entry"], p["changed"], p["stale"]) for p in snap["parts"]] == [
        ("pa", A, True, False),
        ("pb", B, True, False),
    ]
    assert snap["changed_parts"] == ["pa", "pb"]
    assert [p["color"] for p in snap["parts"]] == [None, "#d9a441"]
    assert snap["parts"][0]["stats"]["volume_mm3"] == pytest.approx(1000)
    assert all(h.store.blob_path(p["hash"], "glb") for p in snap["parts"])
    assert statuses(snap) == {LIB: "added", A: "added", B: "added"}
    assert snap["diffstat"] == {"added": 3, "removed": 0}
    assert h.store.log(1) == "=== parts/a.py ===\nhello a\n=== parts/b.py ===\nwarn b\n"

    # [file_changed] status(building) build_started build_log* snapshot status(idle)
    assert [n for n, _ in h.events] == [
        "status", "build_started", "build_log", "build_log", "snapshot", "status",
    ]  # fmt: skip
    status_building, started = h.events[0][1], h.events[1][1]
    build = status_building["build"]
    assert status_building["status"] == "building"
    assert build == {"build_id": build["build_id"], "started_at": started["at"],
                     "entries": [A, B], "files": []}  # fmt: skip
    assert started == {"build_id": build["build_id"], "entries": [A, B], "files": [],
                       "at": build["started_at"]}  # fmt: skip
    assert {(d["build_id"], d["entry"], d["stream"], d["line"]) for d in h.named("build_log")} == {
        (build["build_id"], A, "stdout", "hello a"),
        (build["build_id"], B, "stderr", "warn b"),
    }
    contract.check_summary(h.events[4][1])
    assert h.events[4][1] == summary(snap) == h.store.summaries()[0]
    assert h.events[5][1] == {"status": "idle", "build": None}

    contract.check_session(building[0])
    assert (building[0]["status"], building[0]["build"]) == ("building", build)
    session = h.engine.session()
    contract.check_session(session)
    assert (session["status"], session["build"], session["latest_seq"]) == ("idle", None, 1)
    assert session["entries"] == [A, B] and session["read_only"] is False
    assert session["watching"] == ["parts/**/*.py", "lib/**/*.py", "parts/*.py"]


def test_seq_goes_up_by_one_per_completed_build(project, fake):
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        fake.scripts[A] = FAIL
        await h.rebuild([A])
        fake.scripts[A] = Fake.DEFAULT
        await h.rebuild()

    h.play(body)
    rows = [(s["seq"], s["status"]) for s in h.store.summaries()]
    assert rows == [(1, "ok"), (2, "error"), (3, "ok")]
    assert [d["seq"] for d in h.named("snapshot")] == [1, 2, 3]


# ---- what gets built -----------------------------------------------------------------------


def test_an_entry_rebuilds_itself_and_a_shared_module_rebuilds_all(project, fake):
    h = Harness(project(FILES))

    def last_build():
        runs = sorted(fake.runs)
        fake.runs.clear()
        return h.named("build_started")[-1]["entries"], runs

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        assert last_build() == ([A, B], [A, B])

        fake.scripts[A] = [("show", "part", 11)]
        snap = await h.change(A)
        assert last_build() == ([A], [A])
        assert snap["trigger"] == {"kind": "file", "files": [A], "commit": None}
        a, b = snap["parts"]
        assert (a["entry"], a["changed"], b["entry"], b["changed"], b["stale"]) == (
            A, True, B, False, False,
        )  # fmt: skip

        await h.change(LIB)
        assert last_build() == ([A, B], [A, B])
        snap = await h.rebuild([B])
        assert last_build() == ([B], [B])
        assert snap["trigger"] == {"kind": "manual", "files": [], "commit": None}
        await h.rebuild()
        assert last_build() == ([A, B], [A, B])

        seq = h.store.latest_seq
        with pytest.raises(ValueError, match="parts/nope.py"):
            h.engine.request_rebuild([A, "parts/nope.py"])
        await h.engine.wait_idle()
        for _ in range(5):
            await asyncio.sleep(0)
        assert h.store.latest_seq == seq and fake.runs == []

    h.play(body)


def test_an_edit_reported_after_another_build_is_still_built(project, fake):
    # Both entries are edited, but the watcher reports b only after a's build: that build has
    # already frozen b's new text, so b must not be left with geometry from its old text.
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        write(h.cfg, B, "b = 2\n")
        fake.scripts[B] = [("show", "part", 20)]
        await h.change(A)
        assert h.named("build_started")[-1]["entries"] == [A, B]
        h.engine.files_changed([B])  # nothing new by now: skipped
        await h.engine.wait_idle()
        assert h.store.latest_seq == 2

        write(h.cfg, LIB, "u = 2\n")  # an unreported shared module builds everything
        await h.change(A)
        assert h.named("build_started")[-1]["entries"] == [A, B]
        write(h.cfg, A, "a = 3\n")  # and a manual build takes the unreported entry along
        await h.rebuild([B])
        assert h.named("build_started")[-1]["entries"] == [A, B]

    h.play(body)
    b = next(p for p in h.store.snapshot(2)["parts"] if p["entry"] == B)
    assert b["stats"]["bbox_mm"]["max"] == [10, 10, 10]


def test_changes_during_a_build_queue_exactly_one_follow_up(project, fake):
    h = Harness(project(FILES))

    async def body():
        entered, release = asyncio.Event(), asyncio.Event()
        fake.scripts[A] = [("call", entered.set), ("wait", release), ("show", "part", 10)]
        h.engine.request_rebuild()
        await entered.wait()
        for rel in (A, B, LIB):
            write(h.cfg, rel, "changed = True\n")
            h.engine.files_changed([rel])
        h.engine.request_rebuild([B])
        fake.scripts[A] = Fake.DEFAULT
        release.set()
        await h.engine.wait_idle()
        assert h.store.latest_seq == 2
        for _ in range(10):
            await asyncio.sleep(0)

    h.play(body)
    assert h.store.latest_seq == 2
    one, two = h.store.snapshot(1), h.store.snapshot(2)
    assert (one["trigger"]["kind"], one["status"], one["part_count"]) == ("manual", "ok", 2)
    assert set(statuses(one).values()) == {"added"}  # frozen before the edits
    assert two["trigger"] == {"kind": "file", "files": [LIB, A, B], "commit": None}
    assert set(statuses(two).values()) == {"modified"}
    assert [d["entries"] for d in h.named("build_started")] == [[A, B], [A, B]]
    assert fake.runs == [A, B, A, B]


def test_a_file_deleted_during_the_build_that_froze_it_is_built_again(project, fake):
    h = Harness(project(FILES))
    scratch = "parts/scratch.py"

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        entered, release = asyncio.Event(), asyncio.Event()
        fake.scripts[scratch] = [("call", entered.set), ("wait", release), ("show", "s", 10)]
        write(h.cfg, scratch, "s = 1\n")
        h.engine.files_changed([scratch])
        await entered.wait()
        (h.cfg.root / scratch).unlink()  # known only to the running build, which froze it
        h.engine.files_changed([scratch])
        release.set()
        await h.engine.wait_idle()

    h.play(body)
    assert [d["files"] for d in h.named("file_changed")] == [[scratch], [scratch]]
    three = h.latest()
    assert (three["seq"], statuses(three)[scratch], names(three)) == (
        3,
        "deleted",
        ["a/part", "b/part"],
    )


# ---- errors --------------------------------------------------------------------------------


def test_a_failed_entry_keeps_its_last_good_parts_as_stale(project, fake):
    h = Harness(project(FILES))
    fake.scripts[A] = [("step", "base", 5), ("show", "pa", 10)]
    fake.scripts[B] = [("show", "pb", 20)]

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        good = h.latest()
        fake.scripts[A] = FAIL
        bad = await h.rebuild([A])
        other = await h.rebuild([B])
        fake.scripts[A] = [("step", "base", 5), ("show", "pa", 12)]
        fixed = await h.rebuild([A])
        return good, bad, other, fixed

    good, bad, other, fixed = h.play(body)
    for snap in (good, bad, other, fixed):
        contract.check_snapshot(snap)

    run = RunResult(A, 1, False, 0, "", TRACEBACK + "\n")
    assert bad["status"] == "error" and bad["error"] == builder.parse_error(run, h.cfg.root)
    assert (bad["error"]["type"], bad["error"]["file"], bad["error"]["line"]) == ("NameError", A, 3)
    assert bad["error_summary"] == "NameError: name 'hole_d' is not defined (parts/a.py:3)"
    assert TRACEBACK in h.store.log(2)
    pa, pb = bad["parts"]
    assert pa == {**good["parts"][0], "stale": True, "changed": False}
    assert pb == {**good["parts"][1], "changed": False}
    assert bad["steps"] == good["steps"]
    assert (bad["geometry_changed"], bad["changed_parts"]) == (False, [])

    # b rebuilt alone: a was not rebuilt, so its part stays stale
    assert (other["status"], other["error"]) == ("ok", None)
    assert [p["stale"] for p in other["parts"]] == [True, False]

    assert (fixed["status"], fixed["error"], fixed["error_summary"]) == ("ok", None, None)
    assert [(p["stale"], p["changed"]) for p in fixed["parts"]] == [(False, True), (False, False)]


def test_an_entry_that_never_built_keeps_its_error_until_it_builds(project, fake):
    h = Harness(project(FILES))
    fake.scripts[A] = FAIL

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        one, two = h.latest(), await h.change(B)  # a has no parts: only its error shows it fails
        fake.scripts[B] = [("start_error", "command not found: python")]
        three = await h.change(B)  # a fresh error comes first
        fake.scripts[A] = fake.scripts[B] = Fake.DEFAULT
        four = await h.change(A)
        return one, two, three, four

    one, two, three, four = h.play(body)
    assert (one["status"], one["error"]["entry"], names(one)) == ("error", A, ["part"])
    assert (two["status"], two["error"], two["error_summary"]) == (
        "error", one["error"], one["error_summary"],
    )  # fmt: skip
    assert names(two) == ["part"] and two["parts"][0]["entry"] == B
    assert (three["error"]["type"], three["error"]["entry"]) == ("CommandError", B)
    # a built; b was not rebuilt and has last good parts, now stale: "ok", as with any stale part
    assert (four["status"], four["error"]) == ("ok", None)
    assert [(p["entry"], p["stale"]) for p in four["parts"]] == [(A, False), (B, True)]


@pytest.mark.parametrize(
    "script, kind",
    [
        ([("timeout",)], "Timeout"),
        ([("start_error", "command not found: openscad")], "CommandError"),
        ([("step", "only a step", 5)], "NoGeometry"),
        ([("raw", b"this is not a mesh")], "MeshError"),
    ],
)
def test_failure_types_on_a_first_build(project, fake, script, kind):
    h = Harness(project(FILES))
    fake.scripts[A] = script
    fake.scripts[B] = [("err", "b broke"), ("exit", 2)]
    h.boot()

    snap = h.latest()
    contract.check_snapshot(snap)
    assert (snap["seq"], snap["status"], snap["parts"], snap["steps"]) == (1, "error", [], [])
    assert snap["geometry_changed"] is False
    error = snap["error"]
    assert (error["type"], error["entry"]) == (kind, A)  # the first failure by entry order
    assert snap["error_summary"] == builder.summarize_error(error)
    if kind == "NoGeometry":
        assert "show(" in error["message"] and "capture.outputs" in error["message"]
    if kind == "MeshError":  # names the show() call, not the shim's numbered copy 0001.stl
        assert error["message"] == "part 'raw': holds no triangles"
    line = f"cadwatch: {snap['error_summary']}"
    assert line in h.store.log(1).splitlines()
    logged = [(d["entry"], d["stream"], d["line"]) for d in h.named("build_log")]
    assert (A, "stderr", line) in logged


def test_a_source_only_change_leaves_the_geometry_unchanged(project, fake):
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        write(h.cfg, A, "a = 1  # same shape, new text\nnote = 'refactor'\n")
        h.engine.files_changed([A])
        await h.engine.wait_idle()

    h.play(body)
    one, two = h.store.snapshot(1), h.store.snapshot(2)
    contract.check_snapshot(two)
    assert (two["geometry_changed"], two["changed_parts"]) == (False, [])
    assert [p["hash"] for p in two["parts"]] == [p["hash"] for p in one["parts"]]
    assert two["diffstat"] == {"added": 2, "removed": 1}
    assert statuses(two) == {LIB: "unchanged", A: "modified", B: "unchanged"}
    second = [n for n, _ in h.events[h.events.index(("snapshot", summary(one))) + 2 :]]
    assert second == ["file_changed", "status", "build_started", "snapshot", "status"]


# ---- names, steps, notes, files ------------------------------------------------------------


def test_part_names_are_unique_and_stable(project, fake):
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        first = h.latest()
        fake.scripts[A] = [("show", "part", 10), ("show", "part", 11)]
        twice = await h.rebuild([A])
        carried = await h.rebuild([B])
        fake.scripts[B] = [("show", "other", 10)]
        gone = await h.rebuild([B])
        return first, twice, carried, gone

    first, twice, carried, gone = h.play(body)
    for snap in (first, twice, carried, gone):
        contract.check_snapshot(snap)  # names are unique
    assert names(first) == ["a/part", "b/part"]
    assert names(twice) == ["a/part", "part-2", "b/part"]
    # a was not rebuilt: its parts carry over under the same names
    assert carried["parts"] == [{**p, "changed": False} for p in twice["parts"]]
    assert carried["geometry_changed"] is False
    assert names(gone) == ["part", "part-2", "other"]


def test_part_names_stay_put_for_entries_that_share_a_stem(project, fake):
    sub, c = "parts/sub/a.py", "parts/c.py"
    wide = toml().replace('entries = ["parts/*.py"]', 'entries = ["parts/**/*.py"]')
    h = Harness(project({**FILES, sub: "s = 1\n"}, wide))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        first = h.latest()
        fake.scripts[sub] = FAIL
        failed = await h.rebuild([sub])
        rebuilt = await h.rebuild([A])
        write(h.cfg, c, "c = 1\n")
        h.engine.files_changed([c])
        await h.engine.wait_idle()
        added = h.latest()
        (h.cfg.root / c).unlink()
        h.engine.files_changed([c])
        await h.engine.wait_idle()
        return first, failed, rebuilt, added, h.latest()

    snaps = h.play(body)
    for snap in snaps:
        contract.check_snapshot(snap)  # names are unique
    first, failed, rebuilt, added, removed = snaps
    same = ["parts/a.py/part", "b/part", "parts/sub/a.py/part"]
    assert names(first) == names(failed) == names(rebuilt) == names(removed) == same
    assert names(added) == ["parts/a.py/part", "b/part", "c/part", "parts/sub/a.py/part"]
    for snap in (failed, rebuilt):
        assert (snap["geometry_changed"], snap["changed_parts"]) == (False, [])
    assert (added["changed_parts"], removed["changed_parts"]) == (["c/part"], [])


def test_steps(project, fake):
    h = Harness(project(FILES))
    fake.scripts[A] = [
        ("step", "base", 5),
        ("step", "base", 6),
        ("step", "holes", 7),
        ("step", "base", 8),
        ("show", "pa", 10),
    ]
    fake.scripts[B] = [("step", "blank", 9), ("show", "pb", 20)]

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        first = h.latest()
        carried = await h.rebuild([B])
        fake.scripts[A] = FAIL
        failed = await h.rebuild([A])
        return first, carried, failed

    first, carried, failed = h.play(body)
    for snap in (first, carried, failed):
        contract.check_snapshot(snap)  # in steps, changed and stale are false
    assert [(s["index"], s["label"], s["entry"], len(s["parts"])) for s in first["steps"]] == [
        (0, "base", A, 2),
        (1, "holes", A, 1),
        (2, "base", A, 1),
        (3, "blank", B, 1),
    ]
    assert first["step_count"] == 4
    assert [p["name"] for p in first["steps"][0]["parts"]] == ["part", "part-2"]
    assert carried["steps"] == first["steps"]
    assert failed["status"] == "error" and failed["steps"] == first["steps"]


def test_notes(project, fake):
    h = Harness(project(FILES))

    async def body():
        posted = h.engine.add_note("first")
        assert set(posted) == {"at", "author", "text"} and posted["author"] == "agent"
        assert h.events == [("note", {**posted, "attached_to": "next"})]
        fake.scripts[A] = [
            ("call", lambda: h.engine.add_note("posted during the build", author="human")),
            ("note", "from the script"),
            ("show", "part", 10),
        ]
        h.engine.start()
        await h.engine.wait_idle()
        one = h.latest()
        fake.scripts[A] = Fake.DEFAULT
        two = await h.rebuild()

        h.engine.add_note("survives a skipped build")
        h.engine.files_changed([A])  # the same bytes: skipped
        await h.engine.wait_idle()
        assert h.store.latest_seq == 2 and len(h.named("build_started")) == 2
        three = await h.change(A)

        fake.scripts[A] = [("note", "trying a fillet"), *FAIL]
        four = await h.rebuild([A])
        return one, two, three, four

    snaps = h.play(body)
    for snap in snaps:
        contract.check_snapshot(snap)  # summary note is the first note's text
    assert [[(n["author"], n["text"]) for n in s["notes"]] for s in snaps] == [
        [("agent", "first"), ("script", "from the script")],
        [("human", "posted during the build")],
        [("agent", "survives a skipped build")],
        [("script", "trying a fillet")],
    ]
    assert [s["note"] for s in snaps] == [
        "first", "posted during the build", "survives a skipped build", "trying a fillet",
    ]  # fmt: skip


def test_the_snapshot_event_is_the_row_the_store_serves(project, fake):
    h = Harness(project(FILES))
    h.engine.add_note("\ud800 cut off mid-character")  # as `cadwatch note` passes on a bad byte
    h.boot()
    assert h.named("snapshot") == h.store.summaries()
    assert h.named("snapshot")[0]["note"] == "? cut off mid-character"


def test_notes_posted_before_a_restart_attach_to_the_next_build(project, fake):
    cfg = project(FILES)
    saved = cfg.root / ".cadwatch" / "pending-notes.json"
    Harness(cfg).engine.add_note("before the restart")
    h = Harness(cfg)
    h.boot()
    assert [n["text"] for n in h.latest()["notes"]] == ["before the restart"]
    assert json.loads(saved.read_text()) == []

    for damaged, kept in [
        ('[{"text": "cut sh', []),
        ('[{"text": 1}, "x", {"at": "t", "author": "a", "text": "ok"}]', ["ok"]),
    ]:
        saved.write_text(damaged)
        h = Harness(cfg)
        assert [n["text"] for n in h.play(h.rebuild)["notes"]] == kept


def test_file_statuses_and_a_deleted_entry(project, fake):
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        write(h.cfg, LIB, "u = 2\n")
        write(h.cfg, "lib/extra.py", "x = 1\n")
        h.engine.files_changed([LIB, "lib/extra.py"])
        await h.engine.wait_idle()
        two = h.latest()
        (h.cfg.root / B).unlink()
        h.engine.files_changed([B])
        await h.engine.wait_idle()
        three = h.latest()
        four = await h.change(A)
        return two, three, four

    two, three, four = h.play(body)
    for snap in (two, three, four):
        contract.check_snapshot(snap)
    extra = "lib/extra.py"
    assert statuses(two) == {LIB: "modified", extra: "added", A: "unchanged", B: "unchanged"}
    assert statuses(three) == {LIB: "unchanged", extra: "unchanged", A: "unchanged", B: "deleted"}
    assert three["files"][-1]["hash"] == two["files"][-1]["hash"]  # the last content stays
    assert names(three) == ["part"] and three["geometry_changed"] is True
    assert h.named("build_started")[2]["entries"] == []
    assert statuses(four) == {LIB: "unchanged", extra: "unchanged", A: "modified"}


def test_sources_are_frozen_at_build_start(project, fake):
    h = Harness(project(FILES))
    fake.scripts[A] = [("call", lambda: write(h.cfg, LIB, "u = 2\n")), ("show", "part", 10)]
    h.boot()
    lib = next(f for f in h.latest()["files"] if f["path"] == LIB)
    assert h.store.read_blob(lib["hash"], "src") == b"u = 1\n"


# ---- startup, skipping, triggers -----------------------------------------------------------


def test_startup_builds_only_when_the_disk_differs_from_the_store(project, fake):
    cfg = project(FILES)
    first = Harness(cfg)
    first.boot()
    assert [s["trigger"]["kind"] for s in first.store.summaries()] == ["initial"]

    again = Harness(cfg)
    again.boot()
    assert again.store.latest_seq == 1 and again.events == []

    write(cfg, B, "b = 2\n")  # changed while cadwatch was not running
    after = Harness(cfg)
    after.boot()
    snap = after.latest()
    assert (snap["seq"], snap["trigger"]["kind"]) == (2, "initial")
    assert statuses(snap)[B] == "modified"


def test_startup_builds_every_entry_when_the_build_config_changed(project, fake):
    extra = "parts/extra/e.py"  # watched, but not an entry at first
    cfg = project({**FILES, extra: "e = 1\n"})
    fake.scripts[A] = [("step", "base", 5), ("show", "pa", 10)]
    Harness(cfg).boot()

    def boot(toml_text: str):
        h = Harness(project(toml=toml_text))
        h.boot()
        snap = h.latest()
        assert {p["entry"] for p in snap["parts"]} <= set(h.engine.session()["entries"])
        return snap["seq"], snap["trigger"]["kind"], [p["entry"] for p in snap["parts"]], snap

    wide = toml().replace('entries = ["parts/*.py"]', 'entries = ["parts/**/*.py"]')
    assert boot(wide)[:3] == (2, "initial", [A, B, extra])
    narrow = toml().replace('entries = ["parts/*.py"]', 'entries = ["parts/extra/*.py"]')
    seq, kind, entries, snap = boot(narrow)
    assert (seq, kind, entries, snap["steps"]) == (3, "initial", [extra], [])
    assert boot(narrow)[0] == 3  # nothing changed: nothing built
    assert boot(narrow + "timeout_s = 30\n")[:2] == (4, "initial")
    (cfg.root / ".cadwatch" / "build-config.json").unlink()  # a store from an older cadwatch
    assert boot(narrow + "timeout_s = 30\n")[:2] == (5, "initial")


def test_a_failed_build_is_retried_on_restart_and_on_a_resave(project, fake):
    cfg = project(FILES)
    fake.scripts[A] = FAIL
    Harness(cfg).boot()
    fake.scripts[A] = Fake.DEFAULT  # say, the user installed build123d
    h = Harness(cfg)

    async def body():
        h.engine.start()  # the sources did not change, but the last build failed
        await h.engine.wait_idle()
        h.engine.files_changed([A])  # the same bytes after a good build: skipped
        await h.engine.wait_idle()
        fake.scripts[A] = FAIL
        await h.rebuild([A])
        fake.scripts[A] = Fake.DEFAULT
        h.engine.files_changed([LIB])  # the same bytes, nothing to build: skipped
        await h.engine.wait_idle()
        h.engine.files_changed([A])  # the same bytes after a failed build: built again
        await h.engine.wait_idle()

    h.play(body)
    rows = [(s["trigger"]["kind"], s["status"]) for s in h.store.summaries()]
    assert rows == [("initial", "error"), ("initial", "ok"), ("manual", "error"), ("file", "ok")]
    assert h.named("build_started")[-1]["entries"] == [A]


def test_skips_unchanged_sources_and_labels_demo_builds(project, fake):
    h = Harness(project(FILES), file_trigger="demo")

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        h.engine.files_changed([A, LIB])  # saved, but byte-identical: no build
        await h.engine.wait_idle()
        assert h.store.latest_seq == 1 and len(h.named("build_started")) == 1
        await h.change(A)
        write(h.cfg, A, "a = 9\n")
        h.engine.files_changed([A, LIB])  # the shared module saved with the same bytes
        await h.engine.wait_idle()
        assert h.named("build_started")[-1]["entries"] == [A]
        await h.rebuild()  # manual rebuilds always build

    h.play(body)
    kinds = [s["trigger"]["kind"] for s in h.store.summaries()]
    assert kinds == ["initial", "demo", "demo", "manual"]


def test_the_temp_file_of_an_atomic_save_is_not_a_changed_file(project, fake):
    h = Harness(project(FILES))

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        (h.cfg.root / A).write_text("a = 2\n")
        # an editor wrote parts/.tmp1.py and renamed it over a.py; the watcher saw both paths
        h.engine.files_changed(["parts/.tmp1.py", A])
        await h.engine.wait_idle()
        (h.cfg.root / B).unlink()
        h.engine.files_changed([B])  # a real deletion is still a change
        await h.engine.wait_idle()

    h.play(body)
    assert [d["files"] for d in h.named("file_changed")] == [[A], [B]]
    assert [s["trigger"]["files"] for s in h.store.summaries()] == [[], [A], [B]]
    assert h.named("build_started")[1]["entries"] == [A]


def test_files_changed_takes_any_path_and_keeps_the_watched_files_at_or_under_it(project, fake):
    h = Harness(project({**FILES, "lib/shapes/size.py": "s = 1\n", "lib/shapes/notes.txt": "x"}))
    root, elsewhere = h.cfg.root, h.cfg.root.parent / "elsewhere"
    write(h.cfg, "notes.txt", "x")
    write(h.cfg, "docs/readme.md", "x")

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        h.engine.files_changed(["notes.txt", "docs", "lib/shapes/notes.txt", "."])  # unwatched
        os.rename(root / "lib/shapes", root / "lib/shapes2")  # a directory renamed
        h.engine.files_changed(["lib/shapes", "lib/shapes2"])
        await h.engine.wait_idle()
        write(h.cfg, "parts/gears/g.py", "g = 1\n")  # a directory moved in
        h.engine.files_changed(["parts/gears"])
        await h.engine.wait_idle()
        shutil.move(root / "lib/shapes2", elsewhere)  # and one moved out
        h.engine.files_changed(["lib/shapes2"])
        await h.engine.wait_idle()

    h.play(body)
    reported = [
        ["lib/shapes/size.py", "lib/shapes2/size.py"],
        ["parts/gears/g.py"],
        ["lib/shapes2/size.py"],
    ]
    assert [d["files"] for d in h.named("file_changed")] == reported
    assert [s["trigger"]["files"] for s in h.store.summaries()[1:]] == reported
    assert statuses(h.latest()) == {
        LIB: "unchanged", A: "unchanged", B: "unchanged", "lib/shapes2/size.py": "deleted",
        "parts/gears/g.py": "unchanged",
    }  # fmt: skip


@pytest.mark.parametrize("extra, peak", [("", 2), ('[capture]\noutputs = ["out/*.stl"]', 1)])
def test_capture_outputs_build_one_entry_at_a_time(project, fake, extra, peak):
    h = Harness(project(FILES, toml(extra)))
    h.boot()
    assert fake.peak == peak and h.latest()["status"] == "ok"


# ---- store, warnings, crashes, read-only ---------------------------------------------------


def test_retention_prunes_snapshots_and_their_blobs(project, fake):
    h = Harness(project(FILES, toml("[store]\nmax_snapshots = 3")))
    hashes = []

    async def body():
        for size in range(11, 16):
            fake.scripts[A] = [("show", "part", size)]
            write(h.cfg, LIB, f"u = {size}\n")
            snap = await h.rebuild()
            hashes.append((snap["parts"][0]["hash"], snap["files"][0]["hash"]))

    h.play(body)
    assert [s["seq"] for s in h.store.summaries()] == [3, 4, 5]
    assert h.store.latest_seq == 5 and h.store.snapshot(2) is None and h.store.log(2) is None
    for seq, (glb, src) in enumerate(hashes, 1):
        kept = seq >= 3
        assert (h.store.blob_path(glb, "glb") is not None) == kept
        assert (h.store.blob_path(src, "src") is not None) == kept


def test_warns_above_the_triangle_limit(project, fake, monkeypatch):
    monkeypatch.setattr(mesh, "TRIANGLE_WARN", 11)  # a cube has 12
    h = Harness(project(FILES))
    h.boot()
    warnings = [d for d in h.named("build_log") if d["line"].startswith("cadwatch: warning:")]
    assert sorted((d["entry"], d["stream"]) for d in warnings) == [(A, "stderr"), (B, "stderr")]
    log = h.store.log(1).splitlines()
    assert all(d["line"] in log for d in warnings)
    assert h.latest()["status"] == "ok"


def test_the_worker_survives_a_crash_inside_a_build(project, fake, monkeypatch):
    h = Harness(project(FILES))
    real, calls = h.store.write_snapshot, []

    def flaky(snapshot, log):
        calls.append(snapshot["seq"])
        if len(calls) == 1:
            raise OSError("disk full")
        real(snapshot, log)

    monkeypatch.setattr(h.store, "write_snapshot", flaky)

    async def body():
        h.engine.add_note("keep me")
        h.engine.request_rebuild()
        await h.engine.wait_idle()
        assert (h.store.latest_seq, h.engine.status) == (0, "idle")
        assert h.events[-1] == ("status", {"status": "idle", "build": None})
        contract.check_session(h.engine.session())
        return await h.rebuild()

    snap = h.play(body)
    assert calls == [1, 1]
    assert (snap["seq"], snap["status"]) == (1, "ok")
    assert [n["text"] for n in snap["notes"]] == ["keep me"]  # the note was not lost


def test_read_only(project, fake):
    h = Harness(project(FILES), read_only=True)

    async def body():
        h.engine.start()
        h.engine.files_changed([A])
        await h.engine.wait_idle()
        with pytest.raises(ReadOnly):
            h.engine.request_rebuild()
        with pytest.raises(ReadOnly):
            h.engine.add_note("hello")
        for _ in range(5):
            await asyncio.sleep(0)

    h.play(body)
    assert (h.events, fake.runs, h.store.latest_seq) == ([], [], 0)
    assert h.engine.session()["read_only"] is True and h.engine.session()["watching"] == []
    assert sorted(p.name for p in h.store.directory.iterdir()) == ["blobs", "logs", "snapshots"]


# ---- real subprocesses ---------------------------------------------------------------------


def test_real_scripts(project):
    cfg = project(
        {
            A: """
                from cadwatch_capture import note, show, step
                step("base", "data/cube.stl")
                show("data/cube.stl", name="cube", color="#112233")
                note("from the script")
                print("built a")
            """,
            B: """
                from cadwatch_capture import show
                print(hole_d)
            """,
        }
    )
    (cfg.root / "data").mkdir()
    (cfg.root / "data/cube.stl").write_bytes(stl(10))
    h = Harness(cfg)
    h.timeout = 60
    h.boot()

    snap = h.latest()
    contract.check_snapshot(snap)
    assert snap["status"] == "error"
    error = snap["error"]
    assert (error["type"], error["entry"], error["file"], error["line"]) == ("NameError", B, B, 3)
    [part] = snap["parts"]
    assert (part["name"], part["entry"], part["color"]) == ("cube", A, "#112233")
    assert part["stats"]["bbox_mm"] == {"min": [-5, -5, -5], "max": [5, 5, 5]}
    assert part["stats"]["volume_mm3"] == pytest.approx(1000)
    assert [(s["label"], s["entry"]) for s in snap["steps"]] == [("base", A)]
    assert [(n["author"], n["text"]) for n in snap["notes"]] == [("script", "from the script")]
    log = h.store.log(1)
    assert "=== parts/a.py ===\nbuilt a\n=== parts/b.py ===\n" in log and "NameError" in log


def test_real_capture_outputs(project):
    toml_text = f"""
        [watch]
        paths = ["parts/*.scad"]
        [build]
        entries = ["parts/*.scad"]
        command = [{sys.executable!r}, "tool.py", "{{entry}}", "out/{{stem}}.stl"]
        [capture]
        outputs = ["out/*.stl"]
    """
    tool = """
        import shutil, sys
        source = open(sys.argv[1]).read().strip()
        if source != "skip":
            shutil.copyfile(f"data/{source}.stl", sys.argv[2])
    """
    cfg = project({"tool.py": tool, "parts/a.scad": "one\n", "parts/b.scad": "one\n"}, toml_text)
    (cfg.root / "data").mkdir()
    (cfg.root / "data/one.stl").write_bytes(stl(10))
    sphere = trimesh.creation.icosphere(subdivisions=1, radius=5)
    (cfg.root / "data/two.stl").write_bytes(sphere.export(file_type="stl"))
    a, b = "parts/a.scad", "parts/b.scad"
    h = Harness(cfg)
    h.timeout = 60

    async def body():
        h.engine.start()
        await h.engine.wait_idle()
        first = h.latest()
        write(cfg, a, "two\n")
        h.engine.files_changed([a])
        await h.engine.wait_idle()
        second = h.latest()
        write(cfg, a, "skip\n")  # a writes nothing; its old out/a.stl must not count
        h.engine.files_changed([a])
        await h.engine.wait_idle()
        return first, second, h.latest()

    first, second, third = h.play(body)
    for snap in (first, second, third):
        contract.check_snapshot(snap)
    rows = lambda s: [(p["name"], p["entry"], p["changed"], p["stale"]) for p in s["parts"]]  # noqa: E731
    assert rows(first) == [("a", a, True, False), ("b", b, True, False)]
    assert rows(second) == [("a", a, True, False), ("b", b, False, False)]
    assert third["status"] == "error" and third["error"]["type"] == "NoGeometry"
    assert rows(third) == [("a", a, False, True), ("b", b, False, False)]


# ---- events --------------------------------------------------------------------------------


def test_every_subscriber_gets_every_event_with_increasing_ids():
    async def main():
        bus = EventBus()
        queues = [bus.subscribe(), bus.subscribe()]
        for i in range(3):
            bus.publish("status", {"i": i})
        return [[q.get_nowait() for _ in range(q.qsize())] for q in queues]

    one, two = asyncio.run(main())
    assert one == two and [e[1:] for e in one] == [("status", {"i": i}) for i in range(3)]
    ids = [e[0] for e in one]
    assert ids == sorted(set(ids))  # strictly increasing


def test_a_subscriber_that_falls_behind_is_dropped_and_close_ends_all(monkeypatch):
    monkeypatch.setattr(events, "QUEUE_MAX", 3)

    async def main():
        bus = EventBus()
        slow, fast = bus.subscribe(), bus.subscribe()
        seen = []
        for i in range(5):
            bus.publish("status", {"i": i})
            seen.append(fast.get_nowait()[2])
        assert seen == [{"i": i} for i in range(5)]
        assert slow.qsize() == 1 and slow.get_nowait() is CLOSED
        bus.publish("status", {})
        assert slow.empty() and fast.qsize() == 1
        bus.close()
        assert fast.qsize() == 1 and fast.get_nowait() is CLOSED
        bus.publish("status", {})
        assert fast.empty()

    asyncio.run(main())


def test_format_sse():
    data = {"line": "two\nlines\r and \u2028 ü", "n": 1}
    text = format_sse(42, "build_log", data)
    assert text.endswith("\n\n")
    lines = text[:-2].splitlines()
    fields = dict(line.split(": ", 1) for line in lines)
    assert len(lines) == 3 and set(fields) == {"event", "data", "id"}
    assert (fields["event"], fields["id"]) == ("build_log", "42")
    assert json.loads(fields["data"]) == data
