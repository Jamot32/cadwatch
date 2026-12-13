"""The built-in demo: the headless export against CONTRACT.md, and the live agent's loop."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile

import pytest

import demo_checks
from cadwatch import demo

STALE = "api/blobs/" + "0" * 64 + ".glb"


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    """One export, with every temporary directory it makes inside `temp`, whose name JSON has to
    escape, as every Windows path does."""
    out, temp = tmp_path_factory.mktemp("export"), tmp_path_factory.mktemp("temp") / 'a\\b"q'
    temp.mkdir()
    (out / "keep.txt").write_text("not part of an export", encoding="utf-8")
    (out / STALE).parent.mkdir(parents=True)
    (out / STALE).write_bytes(b"from a previous export")
    (out / "api/.DS_Store").write_bytes(b"left by a file manager")  # does not make it foreign
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tempfile, "tempdir", str(temp))
        assert demo.run(export=out) == 0
    return out, temp


def test_every_version_has_a_note_and_compiles():
    assert len(demo.NOTES) == len(demo.TRIMESH) == len(demo.BUILD123D)
    for script in demo.TRIMESH + demo.BUILD123D:
        compile(script, demo.ENTRY, "exec")
        assert "except ImportError:  # running without cadwatch" in script


@pytest.mark.slow
def test_export_layout_and_shapes(exported):
    demo_checks.check_api(exported[0])


@pytest.mark.slow
def test_export_tells_the_story(exported):
    demo_checks.check_story(exported[0], demo.NOTES)


@pytest.mark.slow
def test_export_events(exported):
    demo_checks.check_events(exported[0])


@pytest.mark.slow
def test_export_reveals_no_local_path_and_cleans_up(exported):
    out, temp = exported
    demo_checks.check_private(out, (str(temp), str(temp.resolve())))
    assert list(temp.iterdir()) == []  # the temporary project and capture directories are gone


@pytest.mark.slow
def test_export_replaces_only_a_previous_export(exported):
    out, _ = exported
    assert (out / "keep.txt").exists()
    assert not (out / STALE).exists()
    assert not (out / "api/.DS_Store").exists()


@pytest.mark.slow
@pytest.mark.skipif(not demo_checks.FIXTURES.is_dir(), reason="no fixtures/ directory")
def test_committed_fixtures_match_a_fresh_export(exported):
    demo_checks.check_same(demo_checks.FIXTURES, exported[0])


def test_export_refuses_to_replace_an_api_directory_it_did_not_write(tmp_path, monkeypatch, capsys):
    mine = tmp_path / "api" / "handlers" / "users.py"
    mine.parent.mkdir(parents=True)
    mine.write_text("my real backend code", encoding="utf-8")
    monkeypatch.setattr(demo, "_record", None)  # refused before recording anything

    assert demo.run(export=tmp_path) == 1

    assert "not a cadwatch fixture export" in capsys.readouterr().err
    assert mine.read_text(encoding="utf-8") == "my real backend code"
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")] == [
        "api",
        "api/handlers",
        "api/handlers/users.py",
    ]


@pytest.mark.slow
def test_build123d_flavour_tells_the_same_story(tmp_path, monkeypatch):
    """The live demo's build123d scripts, run for real. Skipped where build123d is missing, as
    in CI."""
    pytest.importorskip("build123d")
    monkeypatch.setattr(demo, "TRIMESH", demo.BUILD123D)  # exports record TRIMESH
    root = demo._project(demo.BUILD123D[0])
    try:
        texts, blobs = asyncio.run(demo._record(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)
    for name, data in {**{n: t.encode("utf-8") for n, t in texts.items()}, **blobs}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(data)
    demo_checks.check_story(tmp_path, demo.NOTES)


def test_live_demo_plays_through_the_error_and_its_fix(monkeypatch, capsys):
    """The live path with a stand-in for server.serve: engine, start, a file watcher, the agent."""
    seen = {}

    async def serve(engine, host, port, *, watch=True, open_browser=False, extra=None):
        worker = asyncio.create_task(engine.run())
        engine.start()
        path = engine.config.root / demo.ENTRY

        async def watcher():
            last = path.read_bytes()
            while True:
                await asyncio.sleep(0.01)
                if path.read_bytes() != last:
                    last = path.read_bytes()
                    engine.files_changed([demo.ENTRY])

        watching = asyncio.create_task(watcher())
        await extra(engine)
        await engine.wait_idle()
        seen.update(root=engine.config.root, summaries=engine.store.summaries())
        watching.cancel()
        worker.cancel()

    monkeypatch.setattr(demo.server, "serve", serve)
    # through the error and its fix, in trimesh, which is quick wherever build123d is installed
    monkeypatch.setattr(demo, "TRIMESH", demo.TRIMESH[:5])
    monkeypatch.setattr(demo, "BUILD123D", demo.TRIMESH)
    assert demo.run(speed=1000) == 0
    summaries = seen["summaries"]
    assert [s["note"] for s in summaries] == demo.NOTES[:5]
    assert [s["status"] for s in summaries] == ["ok", "ok", "ok", "error", "ok"]
    assert not seen["root"].exists()
    out, err = capsys.readouterr()
    assert out == ""  # the intro goes where the progress goes, so it stays first when piped
    assert 0 <= err.index("an agent builds") < err.index(f"[5/{len(demo.NOTES)}]")


@pytest.mark.parametrize(
    "escape", [str, lambda path: json.dumps(path)[1:-1]], ids=["plain", "json"]
)
def test_export_refuses_to_write_a_local_path(tmp_path, monkeypatch, escape):
    temp = tmp_path / 'a\\b"q'
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))

    async def leaky(root):
        return {"api/session.json": f'{{"root": "{escape(str(temp))}/x"}}'}, {}

    monkeypatch.setattr(demo, "_record", leaky)
    (tmp_path / "out" / "api").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="local path"):
        demo.run(export=tmp_path / "out")
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["api"]  # nothing was written
    assert list((tmp_path / "out" / "api").iterdir()) == []


def test_live_demo_rejects_a_bad_speed(capsys):
    assert demo.run(speed=0) == 2
    assert "--speed" in capsys.readouterr().err
