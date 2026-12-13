"""Tiny solid-modelling helpers for the built-in demo, on trimesh alone.

trimesh needs an extra engine (manifold3d or Blender) for booleans, and cadwatch must not depend
on one just for its demo. So holes are never cut: a plate is meshed directly around its cutouts,
and solids are only ever placed side by side. Sizes are in mm, Z is up.

Solids combined into one part must touch face to face only. Two solids that share a whole edge
(same two end points) make the part non-watertight, so cadwatch reports no volume for it, and
solids that overlap are counted twice.
"""

from __future__ import annotations

from bisect import bisect_right

import numpy as np
import trimesh

SEGMENTS = 48  # straight segments per full circle

# Exact quarter turns: trig would leave 1e-16 noise in the bounds.
_STAND_UP = np.array([[1, 0, 0, 0], [0, 0, -1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=float)
_Z_TO_Y = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]], dtype=float)
_YZ_PLANE = np.array([[0, 0, 1, 0], [1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype=float)


def hole(x: float, y: float, diameter: float) -> np.ndarray:
    """A round through-hole centred at (x, y), as an outline for plate()."""
    angles = np.linspace(0, 2 * np.pi, SEGMENTS, endpoint=False)
    return np.column_stack([x + diameter / 2 * np.cos(angles), y + diameter / 2 * np.sin(angles)])


def slot(x: float, y: float, length: float, width: float) -> np.ndarray:
    """A round-ended slot along X centred at (x, y), `length` overall, as an outline for plate()."""
    if length <= width:
        raise ValueError(f"a slot must be longer than it is wide, got {length} x {width}")
    half = np.linspace(-np.pi / 2, np.pi / 2, SEGMENTS // 2 + 1)
    right = np.column_stack(
        [x + (length - width) / 2 + width / 2 * np.cos(half), y + width / 2 * np.sin(half)]
    )
    return np.vstack([right, [2 * x, 2 * y] - right])  # the left end is the right one turned 180°


def plate(length: float, width: float, thickness: float, cutouts=()) -> trimesh.Trimesh:
    """A plate from (0, 0, 0) to (length, width, thickness) with hole() and slot() cutouts.

    Grid lines run across the plate between the cutouts, so that each cutout sits alone in a
    rectangular cell. ValueError when a cutout leaves the plate, or two overlap or cannot be
    separated that way.
    """
    outlines = [np.asarray(c, dtype=float) for c in cutouts]
    for c in outlines:
        if c.min() <= 0 or c[:, 0].max() >= length or c[:, 1].max() >= width:
            raise ValueError(f"the cutout at {_at(c)} leaves the {length} x {width} mm plate")
    xs = _grid_lines(length, [c[:, 0] for c in outlines])
    ys = _grid_lines(width, [c[:, 1] for c in outlines])
    cells: dict[tuple[int, int], np.ndarray] = {}
    for c in outlines:
        cell = (bisect_right(xs, c[:, 0].min()) - 1, bisect_right(ys, c[:, 1].min()) - 1)
        if cell in cells:
            raise ValueError(
                f"the cutouts at {_at(cells[cell])} and {_at(c)} overlap, or no straight line "
                "across the plate separates them"
            )
        cells[cell] = c

    # Grid corners are shared between cells, so neighbouring cells share whole edges and the
    # extrusion finds only the plate's rim and the cutouts as its boundary.
    n = len(xs)
    vertices = [(x, y) for y in ys for x in xs]
    faces = []
    for j in range(len(ys) - 1):
        for i in range(n - 1):
            # top right, top left, bottom left, bottom right: counter-clockwise
            corners = [(j + 1) * n + i + 1, (j + 1) * n + i, j * n + i, j * n + i + 1]
            outline = cells.get((i, j))
            if outline is None:
                faces += [corners[:3], [corners[2], corners[3], corners[0]]]
            else:
                faces += _ring(corners, len(vertices), outline)
                vertices += outline.tolist()
    return trimesh.creation.extrude_triangulation(vertices, faces, thickness)


def box(length: float, width: float, height: float) -> trimesh.Trimesh:
    """A box from (0, 0, 0) to (length, width, height)."""
    return trimesh.creation.box(bounds=[[0, 0, 0], [length, width, height]])


def gusset(thickness: float, depth: float, height: float) -> trimesh.Trimesh:
    """A right-angled triangular rib from (0, 0, 0) to (thickness, depth, height): its upright
    face is at y = depth and it slopes down to y = 0."""
    triangle = [[0, 0], [depth, 0], [depth, height]]
    return trimesh.creation.extrude_triangulation(triangle, [[0, 1, 2]], thickness, _YZ_PLANE)


def rod(diameter: float, length: float) -> trimesh.Trimesh:
    """A round bar along +Y from y = 0 to y = length, centred on the Y axis."""
    bar = trimesh.creation.cylinder(radius=diameter / 2, height=length, sections=SEGMENTS)
    return bar.apply_transform(_Z_TO_Y).apply_translation([0, length / 2, 0])


def upright(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Stand a flat part up: its Y becomes Z and its thickness runs along +Y. A plate's cutouts
    then read the same seen from the front (-Y) as from above. Lower corner at the origin."""
    stood = mesh.copy().apply_transform(_STAND_UP)
    return stood.apply_translation(-stood.bounds[0])


def place(mesh: trimesh.Trimesh, x: float = 0, y: float = 0, z: float = 0) -> trimesh.Trimesh:
    """A copy of mesh moved by (x, y, z)."""
    return mesh.copy().apply_translation([x, y, z])


def combine(*meshes: trimesh.Trimesh) -> trimesh.Trimesh:
    """One part made of several solids (no boolean union: see the module docstring)."""
    return trimesh.util.concatenate(meshes)


def _grid_lines(size: float, extents: list[np.ndarray]) -> list[float]:
    """0, a line in the middle of each gap between the cutouts along one axis, and size."""
    lines, reach = [0.0], None
    for lo, hi in sorted((e.min(), e.max()) for e in extents):
        if reach is not None and lo > reach:
            lines.append((reach + lo) / 2)
        reach = hi if reach is None else max(reach, hi)
    return [*lines, float(size)]


def _ring(corners: list[int], base: int, outline: np.ndarray) -> list[list[int]]:
    """Triangles between a cell's corners and a convex, counter-clockwise outline inside it.

    Each outline edge fans to the corner its outward normal faces; where the normal turns past an
    axis, the cell side between two corners closes on that extreme point of the outline. So the
    corners are the only vertices on the cell's border, and no triangle crosses the cutout.
    """
    count = len(outline)
    edge = np.roll(outline, -1, axis=0) - outline
    # quadrant of the outward normal (dy, -dx): 0 faces the top right corner, 1 the top left, ...
    quadrant = (np.arctan2(-edge[:, 0], edge[:, 1]) // (np.pi / 2)).astype(int) % 4
    faces = []
    for i in range(count):
        a, b = base + i, base + (i + 1) % count
        q, after = quadrant[i], quadrant[(i + 1) % count]
        faces.append([b, a, corners[q]])
        while q != after:
            faces.append([corners[q], corners[(q + 1) % 4], b])
            q = (q + 1) % 4
    return faces


def _at(outline: np.ndarray) -> list[float]:
    return outline.mean(axis=0).round(2).tolist()  # hole() and slot() are symmetric
