# OpenSCAD example: a control knob

`parts/knob.scad` models a knob with finger grooves and a D-shaped hole for a 6 mm shaft.

OpenSCAD does not call `show()`. On every save, cadwatch runs `openscad -o out/knob.stl parts/knob.scad`, and the STL file it writes becomes the part `knob` (see `capture.outputs` in `cadwatch.toml`). You need `openscad` on your `PATH`, or its full path in `command`.

Run it from this directory:

```sh
cadwatch serve
```

Open http://127.0.0.1:7878, change `height` in `parts/knob.scad` and save: a new snapshot appears.
