"""The file watcher, on real files with real watchfiles."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time

import pytest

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
    """Stands in for the engine: watch() only uses .config and .files_changed()."""

    def __init__(self, config) -> None:
        self.config = config
        self.calls: list[list[str]] = []
        self.probed = False

    def files_changed(self, paths) -> None:
        paths = set(paths)
        self.probed = self.probed or PROBE in paths
        if paths - {PROBE}:
            self.calls.append(sorted(paths - {PROBE}))

    def seen(self) -> set[str]:
        return {path for call in self.calls for path in call}


async def until(predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def watching(config):
    """watch() for the length of the block, which starts once a probe write has come through."""
    recorder, stop = Recorder(config), asyncio.Event()
    task = asyncio.ensure_future(watch(recorder, stop))
    deadline = time.monotonic() + 10
    while not recorder.probed:
        assert time.monotonic() < deadline, "the watcher never reported the probe"
        (config.root / PROBE).write_text(str(time.monotonic()))
        await asyncio.sleep(0.05)
    recorder.calls.clear()  # events from the setup that arrived late
    yield recorder
    stop.set()
    await asyncio.wait_for(task, 5)


def run(config, body) -> None:
    async def main():
        async with watching(config) as recorder:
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


def test_ignored_and_unwatched_files_are_dropped(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)
    dropped = [
        "parts/skip/x.py",  # [watch].ignore
        "parts/__pycache__/a.cpython-312.pyc",
        "parts/a.py.swp",
        ".cadwatch/snapshots/000001.json",
        "notes.txt",  # not watched
        "parts/readme.md",
    ]

    async def body(recorder, root):
        for rel in dropped:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text("x")
        (root / "parts/a.py").write_text("a = 2\n")  # last: when it is in, the others would be
        await until(lambda: "parts/a.py" in recorder.seen())
        assert recorder.seen() == {"parts/a.py"}

    run(config, body)


def test_atomic_save_reports_only_the_target(project):
    config = project(files={"parts/a.py": "a = 1\n"}, toml=TOML)

    async def body(recorder, root):
        temp = root / "parts/a.py.tmp123"
        temp.write_text("a = 2\n")
        os.replace(temp, root / "parts/a.py")
        await until(lambda: "parts/a.py" in recorder.seen())
        assert recorder.seen() == {"parts/a.py"}

    run(config, body)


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
