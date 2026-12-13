"""A pipe flange in CadQuery, recorded at two stages for cadwatch."""

import cadquery as cq

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Dimensions in mm
diameter, thickness = 80, 10
bolts, bolt_circle_d, bolt_d = 6, 60, 6.6  # M6 clearance
hub_d, hub_height = 40, 20
bore_d = 20

flange = cq.Workplane("XY").circle(diameter / 2).extrude(thickness)
step("disc", flange)

flange = flange.faces(">Z").workplane().polarArray(bolt_circle_d / 2, 0, 360, bolts).hole(bolt_d)
step("bolt holes", flange)

flange = flange.faces(">Z").workplane().circle(hub_d / 2).extrude(hub_height)
flange = flange.faces(">Z").workplane().hole(bore_d)

show(flange, name="flange", color="#5b8def")
