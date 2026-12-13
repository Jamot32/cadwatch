"""Mesh conversion: any captured geometry file to a canonical GLB, its hash and its stats."""

from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import trimesh

TRIANGLE_WARN = 2_000_000  # the engine warns above this; cadwatch never decimates


class MeshError(Exception):
    """The file could not be read as a mesh, or holds no triangles. str(e) is shown to the user."""


@dataclass(frozen=True)
class Mesh:
    glb: bytes
    hash: str  # sha256 hex of `glb`, 64 chars
    stats: dict  # {"triangles", "bbox_mm": {"min", "max"}, "volume_mm3", "watertight"}


def convert(path: Path) -> Mesh:
    """Load an STL, OBJ, 3MF, PLY or GLB file and return its canonical GLB.

    - Coordinates are kept exactly as stored: raw millimetres, Z-up, no axis change, no scaling,
      no recentring. A file with several meshes or a scene graph becomes one mesh with the node
      transforms applied.
    - The GLB holds positions (float32) and triangle indices only: no normals, colours, materials
      or names, so a part's colour never changes its hash.
    - Canonical form, so that the same geometry always gives the same bytes whatever order the CAD
      kernel emitted it in: vertices as float32, duplicates merged, sorted lexicographically;
      each face rotated (winding kept) to start at its lowest index; degenerate and duplicate
      faces dropped; faces sorted. Exporting the same mesh twice must give identical bytes.
    - stats: triangles; bbox_mm from the vertices; watertight (every edge shared by exactly two
      faces, consistently wound); volume_mm3 as a positive float when watertight, else None.
      All numbers are plain Python int/float so the dict goes straight into JSON.
    - .3mf needs networkx and lxml: when they are missing, raise MeshError saying to install
      "cadwatch[3mf]" (pipx inject cadwatch networkx lxml).
    - Anything unreadable or with zero triangles raises MeshError naming the file. Never return a
      NaN or infinite number.
    """
    path = Path(path)
    if path.suffix.lower() == ".3mf":
        try:
            import lxml  # noqa: F401
            import networkx  # noqa: F401
        except ImportError:
            raise MeshError(
                f"{path.name}: reading .3mf files needs networkx and lxml; install cadwatch[3mf] "
                "(pipx inject cadwatch networkx lxml)"
            ) from None
    try:
        loaded = trimesh.load_mesh(path, process=False)
        if isinstance(loaded, trimesh.Scene):  # trimesh 4.4 returns scene files unmerged
            meshes = [g for g in loaded.dump() if isinstance(g, trimesh.Trimesh)]
            loaded = trimesh.util.concatenate(meshes)
        vertices = np.asarray(loaded.vertices, dtype=np.float64).reshape(-1, 3)
        faces = np.asarray(loaded.faces, dtype=np.int64).reshape(-1, 3)
    except Exception as e:
        raise MeshError(f"{path.name}: could not read it as a mesh ({e})") from e
    if len(faces) and (faces.min() < 0 or faces.max() >= len(vertices)):
        raise MeshError(f"{path.name}: a face points at a vertex that does not exist")

    # One float32 corner triple per face; adding 0 turns -0.0 into 0.0 so merging is order-free.
    tri = vertices.astype(np.float32)[faces] + np.float32(0)
    if not np.isfinite(tri).all():
        raise MeshError(f"{path.name}: has coordinates that are not finite numbers")
    same = [(tri[:, a] == tri[:, b]).all(axis=1) for a, b in ((0, 1), (1, 2), (0, 2))]
    tri = tri[~(same[0] | same[1] | same[2])]  # degenerate: two corners at one point
    if not len(tri):
        raise MeshError(f"{path.name}: holds no triangles")
    vertices, inverse = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    start = faces.argmin(axis=1)[:, None]
    faces = np.unique(np.take_along_axis(faces, (start + np.arange(3)) % 3, axis=1), axis=0)

    glb = _glb(vertices, faces)
    mesh = trimesh.Trimesh(vertices, faces, process=False)
    watertight = bool(mesh.is_watertight and mesh.is_winding_consistent)
    stats = {
        "triangles": len(faces),
        "bbox_mm": {"min": vertices.min(axis=0).tolist(), "max": vertices.max(axis=0).tolist()},
        # finite: float32 coordinates cubed stay far inside float64's range
        "volume_mm3": abs(float(mesh.volume)) if watertight else None,
        "watertight": watertight,
    }
    return Mesh(glb=glb, hash=hashlib.sha256(glb).hexdigest(), stats=stats)


def _glb(vertices: np.ndarray, faces: np.ndarray) -> bytes:
    """A minimal glTF 2.0 binary: one buffer, two buffer views, two accessors, one node.

    Written here instead of with trimesh's exporter, whose JSON (node tree, names, extras) differs
    between trimesh releases and would change every hash on an upgrade.
    """
    positions = vertices.astype("<f4").tobytes()
    indices = faces.astype("<u4").tobytes()
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,  # float32
                "count": len(vertices),
                "type": "VEC3",
                "min": vertices.min(axis=0).tolist(),
                "max": vertices.max(axis=0).tolist(),
            },
            {"bufferView": 1, "componentType": 5125, "count": faces.size, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(positions), "target": 34962},
            {
                "buffer": 0,
                "byteOffset": len(positions),
                "byteLength": len(indices),
                "target": 34963,
            },
        ],
        "buffers": [{"byteLength": len(positions) + len(indices)}],
    }
    text = json.dumps(gltf, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    binary = positions + indices  # 12 bytes per vertex and per face, so already 4-byte aligned
    return b"".join(
        [
            struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(text) + 8 + len(binary)),
            struct.pack("<I4s", len(text), b"JSON"),
            text,
            struct.pack("<I4s", len(binary), b"BIN\0"),
            binary,
        ]
    )
