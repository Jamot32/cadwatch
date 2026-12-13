"""Mesh conversion: canonical GLB bytes, stable hashes and stats."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import subprocess
import sys
import warnings

import numpy as np
import pytest
import trimesh

from cadwatch.mesh import MeshError, convert


def box(lo=(0, 0, 0), hi=(10, 10, 10)) -> trimesh.Trimesh:
    return trimesh.creation.box(bounds=[lo, hi])


def save(geometry, path, **kwargs):
    geometry.export(path, **kwargs)
    return path


def test_cube_stats(tmp_path):
    stats = convert(save(box(), tmp_path / "cube.stl")).stats
    assert stats["triangles"] == 12
    assert stats["watertight"] is True
    assert stats["volume_mm3"] == pytest.approx(1000)
    assert stats["bbox_mm"] == {"min": [0, 0, 0], "max": [10, 10, 10]}


def test_axes_stay_where_they_were(tmp_path):
    stats = convert(save(box((1, 2, 3), (11, 22, 33)), tmp_path / "box.stl")).stats
    assert stats["bbox_mm"] == {"min": [1, 2, 3], "max": [11, 22, 33]}
    assert stats["volume_mm3"] == pytest.approx(10 * 20 * 30)


def test_glb_layout(tmp_path):
    glb = convert(save(box(), tmp_path / "cube.stl")).glb
    magic, version, length = struct.unpack_from("<4sII", glb)
    assert (magic, version, length) == (b"glTF", 2, len(glb))
    json_len, json_type = struct.unpack_from("<I4s", glb, 12)
    bin_len, bin_type = struct.unpack_from("<I4s", glb, 20 + json_len)
    assert (json_type, bin_type) == (b"JSON", b"BIN\0")
    assert json_len % 4 == 0 and bin_len % 4 == 0
    assert 12 + 8 + json_len + 8 + bin_len == len(glb)

    doc = json.loads(glb[20 : 20 + json_len])
    assert doc["asset"] == {"version": "2.0"}  # no generator or version string
    assert "materials" not in doc and "extras" not in json.dumps(doc)
    (primitive,) = doc["meshes"][0]["primitives"]
    assert primitive["attributes"] == {"POSITION": 0}
    positions, indices = doc["accessors"]
    assert (positions["componentType"], positions["type"]) == (5126, "VEC3")
    assert (positions["min"], positions["max"]) == ([0, 0, 0], [10, 10, 10])
    assert (indices["componentType"], indices["count"]) == (5125, 36)
    assert doc["buffers"] == [{"byteLength": bin_len}]

    back = trimesh.load(io.BytesIO(glb), file_type="glb", force="mesh")
    assert np.allclose(back.bounds, [[0, 0, 0], [10, 10, 10]])
    assert len(back.faces) == 12


def test_hash_is_stable(tmp_path):
    path = save(box((1, 2, 3), (11, 22, 33)), tmp_path / "box.stl")
    first, second = convert(path), convert(path)
    assert first.glb == second.glb
    assert first.hash == second.hash == hashlib.sha256(first.glb).hexdigest()
    code = (
        "import sys, pathlib, cadwatch.mesh as m\nprint(m.convert(pathlib.Path(sys.argv[1])).hash)"
    )
    fresh = subprocess.run(
        [sys.executable, "-c", code, str(path)], capture_output=True, text=True, check=True
    )
    assert fresh.stdout.strip() == first.hash


def test_same_geometry_in_any_order_has_one_hash(tmp_path):
    sphere = trimesh.creation.icosphere(subdivisions=2)
    v, f = sphere.vertices, sphere.faces
    names = iter(range(100))

    def hash_of(vertices, faces):
        mesh = trimesh.Trimesh(vertices, faces, process=False)
        return convert(save(mesh, tmp_path / f"{next(names)}.ply")).hash

    base = hash_of(v, f)
    rng = np.random.default_rng(0)
    order = rng.permutation(len(v))
    assert hash_of(v[order], np.argsort(order)[f][rng.permutation(len(f))]) == base
    shift = (np.arange(3) + rng.integers(0, 3, len(f))[:, None]) % 3
    assert hash_of(v, np.take_along_axis(f, shift, axis=1)) == base
    assert hash_of(np.where(v == 0, -0.0, v), f) == base
    # a duplicate face, and a degenerate one whose third corner is used nowhere else
    assert hash_of(np.vstack([v, [[5, 5, 5]]]), np.vstack([f, f[:1], [[0, 0, len(v)]]])) == base

    assert hash_of(v, f[:, ::-1]) != base
    moved = v.copy()
    moved[0] += 0.5
    assert hash_of(moved, f) != base


def test_every_format_gives_the_same_hash(tmp_path):
    cube = box()
    paths = [
        save(cube, tmp_path / "binary.stl"),
        save(cube, tmp_path / "ascii.stl", file_type="stl_ascii"),
        save(cube, tmp_path / "cube.obj"),
        save(cube, tmp_path / "cube.ply"),
        save(cube, tmp_path / "cube.glb"),
    ]
    assert (tmp_path / "ascii.stl").read_bytes().startswith(b"solid")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        hashes = {p.name: convert(p).hash for p in paths}
    assert len(set(hashes.values())) == 1, hashes


def test_scene_nodes_are_merged_with_their_transforms(tmp_path):
    scene = trimesh.Scene()
    scene.add_geometry(box(), node_name="a")
    shifted = trimesh.transformations.translation_matrix([20, 0, 0])
    scene.add_geometry(box(), node_name="b", transform=shifted)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        stats = convert(save(scene, tmp_path / "two.glb")).stats
    assert stats["bbox_mm"] == {"min": [0, 0, 0], "max": [30, 10, 10]}
    assert stats["triangles"] == 24
    assert stats["watertight"] is True  # two disjoint closed shells
    assert stats["volume_mm3"] == pytest.approx(2000)


def test_3mf(tmp_path):
    pytest.importorskip("networkx")
    pytest.importorskip("lxml")
    expected = convert(save(box(), tmp_path / "cube.stl")).hash
    assert convert(save(box(), tmp_path / "cube.3mf")).hash == expected


def test_3mf_without_its_extras_says_what_to_install(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "networkx", None)
    monkeypatch.setitem(sys.modules, "lxml", None)
    path = tmp_path / "cube.3mf"
    path.write_bytes(b"PK")
    with pytest.raises(MeshError, match=r"cadwatch\[3mf\]"):
        convert(path)


@pytest.mark.parametrize("broken", ["one face missing", "one face flipped"])
def test_unclosed_mesh_has_no_volume(tmp_path, broken):
    faces = box().faces.copy()
    if broken == "one face missing":
        faces = faces[1:]
    else:
        faces[0] = faces[0][::-1]
    stats = convert(save(trimesh.Trimesh(box().vertices, faces), tmp_path / "bad.stl")).stats
    assert stats["triangles"] == len(faces)
    assert stats["watertight"] is False
    assert stats["volume_mm3"] is None


@pytest.mark.parametrize(
    "name, content",
    [("empty.stl", b""), ("notes.stl", b"just some text\n"), ("missing.stl", None)],
)
def test_unreadable_files_raise(tmp_path, name, content):
    path = tmp_path / name
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(MeshError, match=name):
        convert(path)


def plain(value) -> bool:
    if isinstance(value, dict):
        return all(isinstance(k, str) and plain(v) for k, v in value.items())
    if isinstance(value, list):
        return all(plain(v) for v in value)
    return value is None or type(value) in (int, float, bool)  # not numpy scalars


def test_stats_are_plain_json(tmp_path):
    cube = box()
    open_box = trimesh.Trimesh(cube.vertices, cube.faces[1:], process=False)
    for mesh, name in [(cube, "closed.stl"), (open_box, "open.stl")]:
        stats = convert(save(mesh, tmp_path / name)).stats
        json.dumps(stats, allow_nan=False)
        assert plain(stats), stats
