"""The capture shim, loaded fresh for each test from its file, as a CAD script would import it."""

from __future__ import annotations

import ast
import importlib.util
import json
import struct
import subprocess
import sys
import textwrap

import numpy as np
import pytest
import trimesh

from cadwatch import capture

SHIM = capture.SHIM_DIR / "cadwatch_capture.py"
KEYS = {"kind", "name", "label", "file", "color", "text"}


@pytest.fixture
def shim():
    spec = importlib.util.spec_from_file_location("cadwatch_capture", SHIM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def out(tmp_path, monkeypatch):
    directory = tmp_path / "capture"
    directory.mkdir()
    monkeypatch.setenv("CADWATCH_CAPTURE_DIR", str(directory))
    return directory


def line(kind, file=None, **fields):
    """A manifest line as the shim should write it."""
    blank = dict.fromkeys(("name", "label", "color", "text"))
    return {**blank, "kind": kind, "file": file, **fields}


def manifest(directory):
    lines = [json.loads(line) for line in (directory / "manifest.jsonl").read_text().splitlines()]
    assert all(set(line) == KEYS for line in lines)
    return lines


def stl_triangles(path):
    """The vertices of every facet of a binary STL, checking its layout on the way."""
    data = path.read_bytes()
    assert not data.startswith(b"solid")
    (count,) = struct.unpack_from("<I", data, 80)
    assert len(data) == 84 + 50 * count
    facets = [struct.unpack_from("<12fH", data, 84 + 50 * i) for i in range(count)]
    return [tuple(f[3:12]) for f in facets]


def box(extents=(10, 20, 30), at=(5, 10, 15)):
    mesh = trimesh.creation.box(extents=extents)
    mesh.apply_translation(at)
    return mesh


# Fakes shaped like the real objects: CAD objects have vertices() and faces() *methods*, and the
# angular tolerance keyword differs between build123d and CadQuery.


class _Selectors:
    def vertices(self):
        return []

    def faces(self):
        return []


class B3dVector:
    def __init__(self, x, y, z):
        self.X, self.Y, self.Z = x, y, z


class CqVector:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


TRIANGLE = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 20.0, 5.5)]


class B3dShape(_Selectors):
    def __init__(self, points=TRIANGLE, vector=B3dVector):
        self.points, self.vector, self.calls = points, vector, []

    def tessellate(self, tolerance, angular_tolerance=0.1):
        self.calls.append((tolerance, angular_tolerance))
        vertices = [self.vector(*p) if self.vector else p for p in self.points]
        return vertices, [(0, 1, 2)] if self.points else []


class CqShape(_Selectors):
    def __init__(self, offset):
        self.points = [(x + offset, y, z) for x, y, z in TRIANGLE]

    def tessellate(self, tolerance, angularTolerance=0.1):  # CadQuery's keyword
        return [CqVector(*p) for p in self.points], [(0, 1, 2)]


class Workplane(_Selectors):
    def __init__(self, *objects):
        self.objects = list(objects)

    def vals(self):
        return self.objects

    def val(self):
        return self.objects[0]


class BuildPart(_Selectors):
    def __init__(self, part):
        self.part = part


def test_does_nothing_without_capture_dir(shim, tmp_path, monkeypatch):
    class Untouchable:
        def __getattribute__(self, name):
            raise AssertionError(f"touched .{name}")

    monkeypatch.chdir(tmp_path)
    for value in (None, ""):
        if value is None:
            monkeypatch.delenv("CADWATCH_CAPTURE_DIR", raising=False)
        else:
            monkeypatch.setenv("CADWATCH_CAPTURE_DIR", value)
        assert shim.show(Untouchable(), name="x", color="#ffffff") is None
        assert shim.step("label", Untouchable()) is None
        assert shim.note(Untouchable()) is None
    assert list(tmp_path.iterdir()) == []


def test_manifest_lines_in_call_order(shim, out):
    assert shim.show(box(), name="bracket", color="#D9A441") is None
    assert shim.step("base plate", box()) is None
    assert shim.note("  Adding M3 holes \n") is None
    shim.note("   ")  # ignored
    shim.show(box())
    shim.step(3, box(), name=7)
    shim.note(42)
    assert manifest(out) == [
        line("part", "0001.stl", name="bracket", color="#d9a441"),
        line("step", "0002.stl", label="base plate"),
        line("note", text="Adding M3 holes"),
        line("part", "0003.stl", name="part"),
        line("step", "0004.stl", name="7", label="3"),
        line("note", text="42"),
    ]
    files = sorted(p.name for p in out.iterdir())
    assert files == ["0001.stl", "0002.stl", "0003.stl", "0004.stl", "manifest.jsonl"]


def test_default_part_names_count_unnamed_shows(shim, out):
    shim.show(box())
    shim.show(box(), name="lid")
    shim.step("s", box())
    shim.show(box())
    shim.show(box())
    assert [line["name"] for line in manifest(out)] == ["part", "lid", None, "part-2", "part-3"]


@pytest.mark.parametrize(
    "color, expected",
    [
        ("#D9A441", "#d9a441"),
        ((1.0, 0.5, 0.0), "#ff8000"),
        ([0.2, 0.4, 0.6, 1.0], "#336699"),
        ((255, 128, 0), "#ff8000"),
        ((255, 128, 0, 255), "#ff8000"),
        ((1, 1, 1), "#ffffff"),  # all <= 1 reads as fractions, ints or not
        ((300, -5, 16.4), "#ff0010"),  # clamped, rounded
        (np.array([0.0, 1.0, 0.0], dtype=np.float32), "#00ff00"),
        ("red", "red"),
        ("#abc", "#abc"),
        ((1, 2), "(1, 2)"),
        ((float("nan"), 0, 0), "(nan, 0, 0)"),
        (12, "12"),
        (None, None),
    ],
)
def test_colors(shim, out, color, expected):
    shim.show(box(), color=color)
    assert manifest(out)[0]["color"] == expected


def test_trimesh_mesh_is_written_as_binary_stl(shim, out):
    mesh = box()
    shim.show(mesh)
    path = out / manifest(out)[0]["file"]
    assert len(stl_triangles(path)) == 12  # also checks size == 84 + 50 * 12
    loaded = trimesh.load(path, file_type="stl")
    assert len(loaded.faces) == 12
    np.testing.assert_allclose(loaded.bounds, [[0, 0, 0], [10, 20, 30]])
    np.testing.assert_allclose(loaded.bounds, mesh.bounds)


@pytest.mark.parametrize("suffix", [".stl", ".obj", ".3mf", ".ply", ".glb", ".STL"])
def test_geometry_files_are_copied(shim, out, tmp_path, suffix):
    source = tmp_path / f"model{suffix}"
    source.write_bytes(b"geometry bytes " + suffix.encode())
    shim.show(source)
    shim.step("as str", str(source))
    first, second = manifest(out)
    assert first["file"] == "0001" + suffix.lower()
    assert second["file"] == "0002" + suffix.lower()
    assert (out / first["file"]).read_bytes() == source.read_bytes()


def test_bad_paths(shim, out, tmp_path):
    (tmp_path / "model.step").write_text("x")
    with pytest.raises(ValueError, match=r"\.stl"):
        shim.show(tmp_path / "model.step")
    with pytest.raises(FileNotFoundError, match="missing.stl"):
        shim.show(str(tmp_path / "missing.stl"))
    assert not (out / "manifest.jsonl").exists()


def test_build123d_like_shape(shim, out):
    shape = B3dShape()
    shim.show(shape)
    assert shape.calls == [(shim.LINEAR_TOLERANCE, shim.ANGULAR_TOLERANCE)] == [(0.05, 0.2)]
    assert stl_triangles(out / "0001.stl") == [sum(TRIANGLE, ())]


def test_plain_sequence_vertices(shim, out):
    shim.show(B3dShape(vector=None))
    assert stl_triangles(out / "0001.stl") == [sum(TRIANGLE, ())]


def test_buildpart_uses_its_part(shim, out):
    shim.show(BuildPart(B3dShape()))
    assert stl_triangles(out / "0001.stl") == [sum(TRIANGLE, ())]


def test_cadquery_like_workplane_joins_every_shape(shim, out):
    shim.show(Workplane(CqShape(0), CqVector(1, 2, 3), CqShape(100)))
    first, second = stl_triangles(out / "0001.stl")
    assert first == sum(TRIANGLE, ())
    assert second == (100.0, 0.0, 0.0, 110.0, 0.0, 0.0, 100.0, 20.0, 5.5)


def test_cadquery_like_shape(shim, out):
    shim.show(CqShape(0))
    assert stl_triangles(out / "0001.stl") == [sum(TRIANGLE, ())]


@pytest.mark.parametrize(
    "empty", [B3dShape(points=[]), Workplane(), Workplane(CqVector(0, 0, 0)), BuildPart(None)]
)
def test_empty_objects_are_an_error(shim, out, empty):
    with pytest.raises(ValueError, match="no triangles|empty"):
        shim.show(empty)
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("obj", [42, object(), b"model.stl", _Selectors()])
def test_unsupported_type(shim, out, obj):
    with pytest.raises(TypeError, match=type(obj).__name__):
        shim.show(obj)


def test_shim_output_passes_read_manifest(shim, out, tmp_path):
    (tmp_path / "copy.GLB").write_bytes(b"glb")
    shim.show(box(), name="a")
    shim.step("s", tmp_path / "copy.GLB")
    shim.note("n")
    items = capture.read_manifest(out)
    assert [i["kind"] for i in items] == ["part", "step", "note"]
    assert items[0]["path"].read_bytes() == (out / "0001.stl").read_bytes()
    assert items[1]["path"].name == "0002.glb"


def test_shim_is_python39_and_stdlib_only():
    tree = ast.parse(SHIM.read_text(), feature_version=(3, 9))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= set(sys.stdlib_module_names)


def test_works_in_a_bare_interpreter(tmp_path):
    out = tmp_path / "capture"
    out.mkdir()
    stl = tmp_path / "cube.stl"
    box().export(stl)
    script = tmp_path / "entry.py"
    script.write_text(
        textwrap.dedent(f"""
            import os
            from cadwatch_capture import show, step, note
            note("hello")
            show({str(stl)!r})
            os._exit(3)  # no clean shutdown: the manifest must already be on disk
        """)
    )
    run = subprocess.run(
        [sys.executable, "-S", str(script)],  # -S: no site-packages, so no trimesh or numpy
        env=capture.capture_env("entry.py", out),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 3, run.stderr
    assert [(line["kind"], line["text"], line["file"]) for line in manifest(out)] == [
        ("note", "hello", None),
        ("part", None, "0001.stl"),
    ]
    assert manifest(out)[1]["name"] == "part"
    assert (out / "0001.stl").read_bytes() == stl.read_bytes()
