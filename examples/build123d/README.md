# build123d example: a motor bracket

`parts/bracket.py` models an L-shaped motor bracket in build123d. It records three stages with `step()` (base plate, mounting holes, upright wall) and shows the finished part with `show()`.

Run it from this directory, in a shell where `python` is the interpreter that has build123d installed (an activated virtualenv or conda environment), or put that interpreter's full path in `command` in `cadwatch.toml`:

```sh
cadwatch serve
```

Open http://127.0.0.1:7878, change `wall_height` in `parts/bracket.py` and save: a new snapshot appears. The script still runs on its own with `python parts/bracket.py`.
