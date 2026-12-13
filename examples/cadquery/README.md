# CadQuery example: a pipe flange

`parts/flange.py` models a pipe flange in CadQuery. It records two stages with `step()` (disc, bolt holes) and shows the finished part with `show()`.

Run it from this directory, in a shell where `python` is the interpreter that has CadQuery installed (an activated virtualenv or conda environment), or put that interpreter's full path in `command` in `cadwatch.toml`:

```sh
cadwatch serve
```

Open http://127.0.0.1:7878, change `bolts` in `parts/flange.py` and save: a new snapshot appears. The script still runs on its own with `python parts/flange.py`.
