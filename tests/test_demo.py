"""The built-in demo: the headless export against CONTRACT.md, and the live agent's loop."""

from __future__ import annotations

import asyncio
import tempfile

import pytest

import demo_checks
from cadwatch import demo


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    """One export, with every temporary directory it makes inside `temp`."""
    out, temp = tmp_path_factory.mktemp("export"), tmp_path_factory.mktemp("temp")
    (out / "keep.txt").write_text("not part of an export", encoding="utf-8")
    (out / "api" / "blobs").mkdir(parents=True)
    (out / "api" / "blobs" / "stale.glb").write_bytes(b"from a previous export")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(tempfile, "tempdir", str(temp))
        assert demo.run(export=out) == 0
    return out, temp


def test_every_version_has_a_note_and_compiles():
    assert len(demo.NOTES) == len(demo.TRIMESH) == len(demo.BUILD123D)
    for script in demo.TRIMESH + demo.BUILD123D:
        compile(script, demo.ENTRY, "exec")
        assert "except ImportError:  # running without cadwatch" in script


def test_export_layout_and_shapes(exported):
    demo_checks.check_api(exported[0])


def test_export_tells_the_story(exported):
    demo_checks.check_story(exported[0], demo.NOTES)


def test_export_events(exported):
    demo_checks.check_events(exported[0])


def test_export_reveals_no_local_path_and_cleans_up(exported):
    out, temp = exported
    demo_checks.check_private(out, (str(temp), str(temp.resolve())))
    assert list(temp.iterdir()) == []  # the temporary project and capture directories are gone


def test_export_replaces_only_a_previous_export(exported):
    out, _ = exported
    assert (out / "keep.txt").exists()
    assert not (out / "api" / "blobs" / "stale.glb").exists()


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
    assert f"[5/{len(demo.NOTES)}]" in capsys.readouterr().err


def test_export_refuses_to_write_a_local_path(tmp_path, monkeypatch):
    async def leaky(root):
        return {"api/session.json": f'{{"root": "{tempfile.gettempdir()}/x"}}'}, {}

    monkeypatch.setattr(demo, "_record", leaky)
    (tmp_path / "api").mkdir()
    with pytest.raises(RuntimeError, match="local path"):
        demo.run(export=tmp_path)
    assert (tmp_path / "api").is_dir()  # the previous export is left alone


def test_live_demo_rejects_a_bad_speed(capsys):
    assert demo.run(speed=0) == 2
    assert "--speed" in capsys.readouterr().err
