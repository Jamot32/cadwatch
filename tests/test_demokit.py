"""demokit: plates meshed around their cutouts, and the solids the demo stacks into parts."""

from __future__ import annotations

import math

import numpy as np
import pytest

from cadwatch import demo, mesh
from cadwatch.demokit import box, combine, gusset, hole, place, plate, rod, slot, upright


def round_hole(x, y, d):
    return hole(x, y, d), math.pi * d * d / 4


def long_slot(x, y, length, width):
    return slot(x, y, length, width), (length - width) * width + math.pi * width * width / 4


def polygon_area(outline):
    x, y = outline[:, 0], outline[:, 1]
    return abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2


PLATES = {
    "plain": (80, 60, 5, []),
    "one hole near a corner": (80, 60, 5, [round_hole(8, 8, 5.5)]),
    "demo base": (
        80,
        60,
        5,
        [round_hole(x, y, 5.5) for x in (8, 72) for y in (8, 52)] + [long_slot(40, 30, 24, 8)],
    ),
    "demo wall": (
        50,
        54,
        5,
        [round_hole(25, 31, 22.5)]
        + [round_hole(25 + dx, 31 + dy, 3.4) for dx in (-15.5, 15.5) for dy in (-15.5, 15.5)],
    ),
    "slot nearly as long as the plate": (30, 12, 2, [long_slot(15, 6, 28, 4)]),
    "row of holes": (100, 20, 3, [round_hole(10 + 20 * i, 10, 6) for i in range(5)]),
}


@pytest.mark.parametrize("length, width, thickness, cutouts", PLATES.values(), ids=PLATES)
def test_plate_is_a_closed_solid_around_its_cutouts(length, width, thickness, cutouts):
    m = plate(length, width, thickness, [c for c, _ in cutouts])
    assert m.is_watertight and m.is_winding_consistent
    assert m.bounds.tolist() == [[0, 0, 0], [length, width, thickness]]
    solid = length * width - sum(area for _, area in cutouts)
    assert m.volume == pytest.approx(solid * thickness, rel=0.01)  # circles are polygons
    # The top face covers exactly the plate minus the cutout polygons, facing up: a triangle
    # folded back across a cutout would add area or face down.
    top = (m.vertices[m.faces][:, :, 2] == thickness).all(axis=1)
    assert (m.face_normals[top][:, 2] > 0.999).all()
    polygons = length * width - sum(polygon_area(c) for c, _ in cutouts)
    assert m.area_faces[top].sum() == pytest.approx(polygons, rel=1e-9)


@pytest.mark.parametrize(
    "cutouts",
    [
        [hole(10, 10, 6), hole(14, 10, 6)],  # overlapping
        [hole(2, 20, 6)],  # past the left edge
        [hole(37, 20, 6)],  # past the right edge
        [slot(20, 38, 10, 6)],  # past the far edge
        [
            hole(5, 5, 4),
            hole(7, 25, 4),
            hole(25, 15, 26),
        ],  # apart, but no grid line between 1 and 2
    ],
)
def test_plate_rejects_cutouts_it_cannot_mesh(cutouts):
    with pytest.raises(ValueError):
        plate(40, 40, 5, cutouts)


def test_slot_must_be_longer_than_wide():
    with pytest.raises(ValueError):
        slot(10, 10, 6, 6)


def test_solids_sit_where_they_are_placed():
    rib = gusset(4, 20, 30)
    assert rib.is_watertight and rib.is_winding_consistent
    assert rib.volume == pytest.approx(4 * 20 * 30 / 2)
    assert rib.bounds.tolist() == [[0, 0, 0], [4, 20, 30]]
    corners = rib.vertices.tolist()
    assert [0, 20, 30] in corners and [0, 0, 30] not in corners  # upright face at y = depth

    bar = rod(5, 24)
    assert bar.is_watertight and bar.volume == pytest.approx(math.pi * 2.5**2 * 24, rel=0.01)
    assert bar.bounds.tolist() == [[-2.5, 0, -2.5], [2.5, 24, 2.5]]

    wall = upright(plate(50, 54, 5, [hole(25, 31, 22)]))
    assert wall.is_watertight and wall.is_winding_consistent
    assert wall.bounds.tolist() == [[0, 0, 0], [50, 5, 54]]
    assert [36, 0, 31] in wall.vertices.tolist()  # the hole now runs along Y

    assert place(box(1, 2, 3), 4, 5, 6).bounds.tolist() == [[4, 5, 6], [5, 7, 9]]
    assert combine(box(1, 1, 1), place(box(1, 1, 1), 2)).volume == pytest.approx(2)


@pytest.mark.parametrize("name", ["bracket", "motor"])
def test_final_demo_parts_convert_watertight(tmp_path, name):
    scope: dict = {}
    exec(demo.TRIMESH[-1], scope)  # the script's import guard makes show() and step() no-ops
    part = scope[name]
    part.export(tmp_path / f"{name}.stl")
    stats = mesh.convert(tmp_path / f"{name}.stl").stats
    assert stats["watertight"] is True
    assert stats["volume_mm3"] == pytest.approx(part.volume, rel=1e-4)
