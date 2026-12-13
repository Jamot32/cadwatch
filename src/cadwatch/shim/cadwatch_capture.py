"""cadwatch capture shim: show(), step() and note() for CAD scripts.

Usage, with the import guard CONTRACT.md recommends so the script still runs on its own::

    try:
        from cadwatch_capture import show, step
    except ImportError:  # running without cadwatch
        show = step = lambda *a, **k: None

    show(bracket, name="bracket", color="#d9a441")  # a final part
    step("base plate", plate)                       # an intermediate state, kept in call order

note(text) attaches a note to this build's snapshot; import and guard it the same way.

show() and step() accept a build123d Shape, Part, Compound or BuildPart, a CadQuery Workplane or
Shape, a trimesh.Trimesh, or a path to an STL, OBJ, 3MF, PLY or GLB file. Without the
CADWATCH_CAPTURE_DIR environment variable (the script runs on its own) all three do nothing.

Standard library only, and Python 3.9 compatible: cadwatch puts this file's directory on PYTHONPATH
when it runs a script, so nothing has to be installed into the CAD environment. CAD objects are
recognised by duck typing, never imported. See CONTRACT.md, "Capture protocol".
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct

LINEAR_TOLERANCE = 0.05  # mm, chordal deviation when tessellating CAD shapes
ANGULAR_TOLERANCE = 0.2  # rad
FILE_SUFFIXES = (".stl", ".obj", ".3mf", ".ply", ".glb")
MANIFEST = "manifest.jsonl"

_FACET = struct.Struct("<12fH")  # normal, three vertices, attribute byte count: 50 bytes
_HEADER = b"binary STL from cadwatch_capture".ljust(80, b" ")  # must not start with "solid"
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_files = 0  # files written by this process
_unnamed = 0  # unnamed show() calls


def show(obj, name=None, color=None):
    """Capture a final part. Names default to "part", "part-2", ..."""
    directory = os.environ.get("CADWATCH_CAPTURE_DIR")
    if not directory:
        return None
    file = _write(directory, obj)
    if name is None:
        global _unnamed
        _unnamed += 1
        name = "part" if _unnamed == 1 else f"part-{_unnamed}"
    _record(directory, "part", name=str(name), file=file, color=_color(color))
    return None


def step(label, obj, name=None):
    """Capture an intermediate state, kept in call order."""
    directory = os.environ.get("CADWATCH_CAPTURE_DIR")
    if not directory:
        return None
    file = _write(directory, obj)
    name = None if name is None else str(name)
    _record(directory, "step", name=name, label=str(label), file=file)
    return None


def note(text):
    """Attach a note to this build's snapshot. Empty text is ignored."""
    directory = os.environ.get("CADWATCH_CAPTURE_DIR")
    if not directory:
        return None
    text = str(text).strip()
    if text:
        _record(directory, "note", text=text)
    return None


def _record(directory, kind, name=None, label=None, file=None, color=None, text=None):
    line = json.dumps(
        {"kind": kind, "name": name, "label": label, "file": file, "color": color, "text": text}
    )
    # one open, write and close per call, so a script that crashes later leaves complete lines
    with open(os.path.join(directory, MANIFEST), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _write(directory, obj):
    """Write obj into the capture directory as a new file and return its bare name."""
    if isinstance(obj, (str, os.PathLike)):
        path = os.fsdecode(obj)
        suffix = os.path.splitext(path)[1].lower()
        if suffix not in FILE_SUFFIXES:
            raise ValueError(
                f"cadwatch: cannot capture {path!r}: a geometry file must end in "
                + ", ".join(FILE_SUFFIXES)
            )
        if not os.path.isfile(path):
            raise FileNotFoundError(f"cadwatch: no such geometry file: {path!r}")
        with open(path, "rb") as src:
            name, dst = _new_file(directory, suffix)
            with dst:
                shutil.copyfileobj(src, dst)
        return name
    facets = _facets(obj)
    if not facets:
        raise ValueError(f"cadwatch: the {type(obj).__name__} has no triangles to capture")
    name, dst = _new_file(directory, ".stl")
    with dst:
        dst.write(_HEADER + struct.pack("<I", len(facets) // _FACET.size) + facets)
    return name


def _new_file(directory, suffix):
    """Open a new numbered file ("0001.stl") for writing; never overwrite one."""
    global _files
    while True:
        _files += 1
        name = f"{_files:04d}{suffix}"
        try:
            return name, open(os.path.join(directory, name), "xb")
        except FileExistsError:  # another process shares the directory, e.g. multiprocessing
            continue


def _facets(obj):
    """The binary STL facet records of obj, as bytes."""
    # CAD objects have vertices() and faces() methods; a mesh has them as data
    mesh = getattr(obj, "vertices", None), getattr(obj, "faces", None)
    if all(a is not None and not callable(a) for a in mesh):
        return _indexed(_tolist(mesh[0]), _tolist(mesh[1]))
    if hasattr(obj, "part") and not hasattr(obj, "tessellate"):  # a build123d BuildPart
        if obj.part is None:
            raise ValueError(f"cadwatch: the {type(obj).__name__} is empty: it has no part yet")
        obj = obj.part
    if callable(getattr(obj, "vals", None)) and callable(getattr(obj, "val", None)):
        # a CadQuery Workplane: every shape on its stack, each with its own vertex indices
        return b"".join(_tessellate(o) for o in obj.vals() if hasattr(o, "tessellate"))
    if callable(getattr(obj, "tessellate", None)):
        return _tessellate(obj)
    raise TypeError(
        f"cadwatch: cannot capture a {type(obj).__name__}. show() and step() accept a build123d "
        "Shape, Part, Compound or BuildPart, a CadQuery Workplane or Shape, a mesh with vertices "
        "and faces (trimesh.Trimesh), or a path to a file ending in " + ", ".join(FILE_SUFFIXES)
    )


def _tessellate(shape):
    # positional: the keyword is angular_tolerance in build123d but angularTolerance in CadQuery
    vertices, triangles = shape.tessellate(LINEAR_TOLERANCE, ANGULAR_TOLERANCE)
    return _indexed([_xyz(v) for v in vertices], triangles)


def _xyz(v):
    if hasattr(v, "X"):  # build123d Vector
        return (v.X, v.Y, v.Z)
    if hasattr(v, "x"):  # CadQuery Vector
        return (v.x, v.y, v.z)
    x, y, z = v
    return (x, y, z)


def _tolist(array):
    return array.tolist() if hasattr(array, "tolist") else list(array)  # numpy converts in C


def _indexed(vertices, faces):
    out = bytearray()
    for a, b, c in faces:
        out += _FACET.pack(0.0, 0.0, 0.0, *vertices[a], *vertices[b], *vertices[c], 0)
    return bytes(out)


def _color(color):
    """'#rrggbb' for a hex string or 3 or 4 numbers; anything else str()-ed for the backend."""
    if color is None:
        return None
    if isinstance(color, str):
        return color.lower() if _HEX_COLOR.fullmatch(color) else color
    try:
        values = [float(v) for v in color]
        if len(values) in (3, 4):
            scale = 255 if all(v <= 1 for v in values) else 1  # 0..1 fractions, else 0..255
            return "#" + "".join(f"{max(0, min(255, round(v * scale))):02x}" for v in values[:3])
    except (TypeError, ValueError, OverflowError):  # not numbers, NaN or infinite
        pass
    return str(color)
