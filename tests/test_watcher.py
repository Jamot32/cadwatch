"""The file watcher, on real files with real watchfiles."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time

import pytest

from cadwatch.engine import Engine
from cadwatch.store import Store
from cadwatch.watcher import watch

TOML = """
    [watch]
    paths = ["parts/**/*.py", "lib/**/*.py"]
    ignore = ["parts/skip/**"]
    debounce_ms = 100
    [build]
    entries = ["parts/*.py"]
"""
PROBE = "parts/probe.py"


class Recorder:
    """Stands in for the engine: watch() only uses .config and .files_changed(). Passes the
    calls on to `engine`, when given, without the probe."""

    def __init__(self, config, engine=None) -> None:
        self.config = config
        self.engine = engine
        self.calls: list[list[str]] = []
        self.probed = False

    def files_changed(self, paths) -> None:
        paths = set(paths)
        self.probed = self.probed or PROBE in paths
        if paths - {PROBE}:
            self.calls.append(sorted(paths - {PROBE}))
            if self.engine:
                self.engine.files_changed(paths - {PROBE})

    def seen(self) -> set[str]:
        return {path for call in self.calls for path in call}


async def until(predicate, timeout: float = 10.0, fail: bool = True) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            assert not fail, "timed out"
            return
        await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def watching(config, engine=None):
    """watch() for the length of the block, which starts once a probe write has come through."""
    recorder, stop = Recorder(config, engine), asyncio.Event()
    task = asyncio.ensure_future(watch(recorder, stop))
    deadline = time.monotonic() + 10
    while not recorder.probed:
        assert time.monotonic() < deadline, "the watcher never reported the probe"
        (config.root / PROBE).write_text(str(time.monotonic()))
        # writes closer together than the quiet period would be held back as one long write
        await until(lambda: recorder.probed, config.debounce_ms / 250, fail=False)
    recorder.calls.clear()  # events from the setup that arrived late
    yield recorder
    stop.set()
    await asyncio.wait_for(task, 5)


def run(config, body, engine=None) -> None:
    async def main():
        async with watching(config, engine) as recorder:
            await body(recorder, config.root)

    asyncio.run(main())


def test_reports_relative_posix_paths(project):
    config = project(files={"parts/a.py": "a = 1\n", "lib/deep/util.py": "u = 1\n"}, toml=TOML)

    async def body(recorder, root):
        (root / "parts/a.py").write_text("a = 2\n")
        (root / "lib/deep/util.py").write_text("u = 2\n")
        await until(lambda: recorder.seen() >= {"parts/a.py", "lib/deep/util.py"})
        assert recorder.seen() == {"parts/a.py", "lib/deep/util.py"}

    run(config, body)


def test_only_ignored_paths_are_dropped(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)
    dropped = [
        "parts/skip/x.py",  # [watch].ignore
        "parts/__pycache__/a.cpython-312.pyc",
        "parts/a.py.swp",
        ".cadwatch/snapshots/000001.json",
    ]
    unwatched = ["notes.txt", "parts/readme.md"]  # handed over: the engine drops them

    async def body(recorder, root):
        for rel in dropped + unwatched:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x")
        (root / "parts/a.py").write_text("a = 2\n")  # last: when it is in, the others would be
        await until(lambda: "parts/a.py" in recorder.seen())
        assert recorder.seen() == {"parts/a.py", *unwatched}

    run(config, body)


def test_atomic_save_reports_the_target(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)

    async def body(recorder, root):
        temp = root / "parts/a.py.tmp123"
        temp.write_text("a = 2\n")
        os.replace(temp, root / "parts/a.py")
        await until(lambda: "parts/a.py" in recorder.seen())
        assert recorder.seen() <= {"parts/a.py", "parts/a.py.tmp123"}  # the engine drops the temp

    run(config, body)


@pytest.mark.slow
def test_a_burst_is_one_call(project):
    config = project(
        files={"parts/a.py": "a = 1\n", "parts/b.py": "b = 1\n"},
        toml=TOML.replace("= 100", "= 200"),
    )

    async def body(recorder, root):
        for i, rel in enumerate(["parts/a.py", "parts/b.py"] * 2 + ["parts/a.py"]):
            (root / rel).write_text(f"x = {i}\n")  # repeated saves, as an agent makes them
            await asyncio.sleep(0.02)  # 80 ms in all, well inside the 200 ms quiet period
        await until(lambda: recorder.seen() >= {"parts/a.py", "parts/b.py"})
        (root / "parts/c.py").write_text("c = 1\n")
        await until(lambda: "parts/c.py" in recorder.seen())
        assert recorder.calls == [["parts/a.py", "parts/b.py"], ["parts/c.py"]]

    run(config, body)


@pytest.mark.slow
def test_a_file_written_again_and_again_is_one_call_once_it_is_quiet(project):
    # watchfiles alone ends a batch every 300-600 ms here: the path it holds is not new
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML.replace("= 100", "= 300"))

    async def body(recorder, root):
        for i in range(40):  # 1.2 s of writes, 30 ms apart
            (root / "parts/a.py").write_text(f"a = {i}\n")
            await asyncio.sleep(0.03)
        await until(lambda: recorder.calls)
        (root / "parts/c.py").write_text("c = 1\n")  # anything held back would come before it
        await until(lambda: "parts/c.py" in recorder.seen())
        assert recorder.calls == [["parts/a.py"], ["parts/c.py"]]

    run(config, body)


@pytest.mark.slow
def test_a_file_written_without_end_is_still_reported(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)  # quiet 100 ms, cap 2 s

    async def body(recorder, root):
        deadline = time.monotonic() + 10
        while not recorder.calls:
            assert time.monotonic() < deadline, "never reported"
            (root / "parts/a.py").write_text(str(time.monotonic()))
            await asyncio.sleep(0.02)
        assert recorder.calls[0] == ["parts/a.py"]

    run(config, body)


@pytest.mark.slow
def test_an_unwatched_file_written_without_end_does_not_delay_a_save(project):
    config = project(
        files={"parts/a.py": "a = 1\n"}, toml=TOML.replace("= 100", "= 300")
    )  # cap 3 s

    async def body(recorder, root):
        async def log():
            while True:
                (root / "agent.log").write_text(str(time.monotonic()))
                await asyncio.sleep(0.02)

        logging = asyncio.ensure_future(log())
        try:
            await asyncio.sleep(0.5)
            saved = time.monotonic()
            (root / "parts/a.py").write_text("a = 2\n")
            await until(lambda: "parts/a.py" in recorder.seen())
            assert time.monotonic() - saved < 2  # well before the cap that ends an endless write
        finally:
            logging.cancel()

    run(config, body)


def test_a_moved_directory_reaches_the_engine_as_the_files_under_it(project):
    config = project(files={"lib/shapes/size.py": "s = 1\n"}, toml=TOML)
    (config.root / "parts").mkdir()  # no entries, so the build below runs nothing
    engine = Engine(config, Store(config.root / ".cadwatch"))
    asyncio.run(engine.build())  # a snapshot that holds lib/shapes/size.py
    changed: set[str] = set()
    engine.bus.listeners.append(
        lambda _id, name, data: changed.update(data["files"]) if name == "file_changed" else None
    )
    expected = {"lib/shapes/size.py", "lib/shapes2/size.py"}

    async def body(recorder, root):
        changed.clear()  # from the setup, say the parts directory: it holds the probe
        os.rename(root / "lib/shapes", root / "lib/shapes2")  # comes as the two directories
        await until(lambda: changed >= expected)
        assert changed == expected

    run(config, body, engine)


def test_deletion_is_reported(project):
    config = project(files={"parts/a.py": "a = 1\n", "lib/util.py": "u = 1\n"}, toml=TOML)

    async def body(recorder, root):
        (root / "lib/util.py").unlink()
        await until(lambda: recorder.calls)
        assert recorder.calls == [["lib/util.py"]]

    run(config, body)


def test_stop_and_cancel_end_it(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)

    async def main():
        stop = asyncio.Event()
        task = asyncio.ensure_future(watch(Recorder(config), stop))
        await asyncio.sleep(0.1)
        assert not task.done()
        stop.set()
        assert await asyncio.wait_for(task, 2) is None

        task = asyncio.ensure_future(watch(Recorder(config)))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    asyncio.run(main())
