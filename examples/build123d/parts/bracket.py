"""An L-shaped motor bracket in build123d, recorded at three stages for cadwatch."""

from build123d import Align, Box, BuildPart, Cylinder, Locations, Mode

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Dimensions in mm
length, width, thickness = 80, 60, 5
hole_d = 5.5  # M5 clearance, 8 mm in from each corner
wall_height, wall_thickness = 45, 5
bore_d = 22  # NEMA 17 centring boss

with BuildPart() as bracket:
    Box(length, width, thickness, align=Align.MIN)
    step("base plate", bracket)

    corners = [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]
    with Locations(*corners):
        Cylinder(hole_d / 2, 3 * thickness, mode=Mode.SUBTRACT)
    step("mounting holes", bracket)

    with Locations((0, width - wall_thickness, 0)):
        Box(length, wall_thickness, wall_height, align=Align.MIN)
    step("upright wall", bracket)

    # the motor bore, through the wall along Y
    with Locations((length / 2, width - wall_thickness / 2, (wall_height + thickness) / 2)):
        Cylinder(bore_d / 2, 3 * wall_thickness, rotation=(90, 0, 0), mode=Mode.SUBTRACT)

show(bracket, name="bracket", color="#d9a441")
