# cadwatch

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

cadwatch rebuilds your code-CAD scripts (build123d, CadQuery or OpenSCAD) every time a file is saved and shows the result live in a browser. Every build is kept as a snapshot with its sources, diff, log and notes, so you can replay how a model grew, step by step, whether an AI agent wrote it or you did.

<!-- Demo GIF: a recording of `cadwatch demo` goes here. -->
*A recording of the demo is coming.*

## Try it in one minute

```sh
pipx install cadwatch
cadwatch demo --open
```

Until the first release is on PyPI, install from a checkout instead: see [Install](#install).

Your browser opens on a scripted agent building a NEMA 17 motor bracket in 12 saves, about 2 seconds apart: base plate, mounting holes, cable slot, upright wall, ribs, motor face. Before each save the agent posts a note saying what it is about to change and why. Save 4 fails with a `NameError`, which save 5 fixes, and save 8 is a refactor that leaves the shape unchanged. The demo project lives in a temporary directory that is deleted when you stop the server with Ctrl-C.

## Install

cadwatch needs Python 3.10 or newer and is tested on macOS and Linux.

```sh
pipx install cadwatch
```

From source:

```sh
git clone https://github.com/Jamot32/cadwatch
cd cadwatch
pipx install .
```

For development, use `pip install -e ".[dev]"` in a virtualenv instead (see [Development](#development)).

Reading `.3mf` files needs an optional extra: `pipx install "cadwatch[3mf]"`, or `pipx inject cadwatch networkx lxml` for an existing install. STL, OBJ, PLY, GLB and the shapes you pass to `show()` work without it.

The browser UI is built separately. In a source checkout, run `cd web && npm ci && npm run build` before `pipx install .` so the UI is bundled into the package. Without it, the server shows a placeholder page at `/` and the API still works.

## Quickstart

```sh
cd my-cad-project
cadwatch init
cadwatch serve
```

Open http://127.0.0.1:7878 and save one of your scripts.

`cadwatch init` looks for `*.py` files that import build123d or cadquery. The scripts that no other script imports become the build entries. Helper modules they import are watched but not built on their own (the `!` items under [Configuration](#configuration)), and test files are left out. If there are no such scripts, it looks for `*.scad` files and sets up the OpenSCAD command, with files pulled in by `use <...>` or `include <...>` as the helpers. It writes `cadwatch.toml` and never overwrites an existing one. Check the `entries` line it prints: a part that an assembly script imports counts as a helper, and deleting its `!` item makes it build on its own again. In a git repository it offers to add `.cadwatch/` and `.cadwatch-replay/` to `.gitignore` (`--yes` skips the question).

The one thing people get wrong: `command` in `cadwatch.toml` must run the Python that has build123d or CadQuery installed. `init` writes the interpreter of the active virtualenv or conda environment when there is one. Otherwise it writes `python` (`python3` when there is no `python` on your `PATH`) and reminds you to change it. If that is the wrong Python, builds fail with `ModuleNotFoundError: No module named 'build123d'`: set `command` to the full path of the right interpreter, such as `command = ["/home/you/cad-env/bin/python", "{entry}"]`. Nothing needs to be installed into the CAD environment: cadwatch puts its capture shim on `PYTHONPATH` when it runs your script.

## In your script

cadwatch only sees what your script hands it. Import the capture functions with this guard, so the script still runs on its own:

```python
try:
    from cadwatch_capture import note, show, step
except ImportError:  # running without cadwatch
    show = step = note = lambda *a, **k: None
```

- `show(obj, name=None, color=None)` records a finished part. Names default to `part`, `part-2`, ...; `color` is a `"#rrggbb"` string, or `None` to let the UI pick one.
- `step(label, obj, name=None)` records an intermediate state. The UI shows the steps in call order, so you can see how the part was built.
- `note(text)` attaches a note to this build's snapshot.
- `obj` can be a build123d `Shape`, `Part`, `Compound` or `BuildPart`, a CadQuery `Workplane` or `Shape`, a `trimesh.Trimesh`, or the path of an STL, OBJ, 3MF, PLY or GLB file.
- When the script runs outside cadwatch, all three do nothing.

build123d:

```python
from build123d import Align, Box, BuildPart, Cylinder, Locations, Mode

try:
    from cadwatch_capture import note, show, step
except ImportError:  # running without cadwatch
    show = step = note = lambda *a, **k: None

with BuildPart() as plate:
    Box(80, 60, 5, align=Align.MIN)
    step("blank", plate)
    with Locations((8, 8), (72, 8), (8, 52), (72, 52)):
        Cylinder(2.75, 15, mode=Mode.SUBTRACT)

note("M5 clearance holes, 8 mm in from the corners")
show(plate, name="plate", color="#d9a441")
```

CadQuery:

```python
import cadquery as cq

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

disc = cq.Workplane("XY").circle(40).extrude(10)
step("disc", disc)
flange = disc.faces(">Z").workplane().polarArray(30, 0, 360, 6).hole(6.6)
show(flange, name="flange", color="#5b8def")
```

OpenSCAD does not call `show()`. Instead, cadwatch runs `openscad` and picks up the STL files it writes, named by file stem (`out/knob.stl` becomes the part `knob`). `cadwatch init` writes lines like these when it finds `.scad` files:

```toml
[watch]
paths = ["parts/**/*.scad"]

[build]
entries = ["parts/*.scad"]
command = ["openscad", "-o", "out/{stem}.stl", "{entry}"]

[capture]
outputs = ["out/**/*.stl"]
```

cadwatch creates `out/` before each run, and files matching `capture.outputs` never trigger a build themselves.

[`examples/`](examples/) has a small project for each tool, ready to copy: [build123d](examples/build123d/), [CadQuery](examples/cadquery/) and [OpenSCAD](examples/openscad/).

## Configuration

`cadwatch.toml` sits at the project root. Every key is optional; apart from `name`, `paths` and `ignore`, the values shown are the defaults:

```toml
[project]
name = "my-parts"                # shown in the UI; default: the directory name

[watch]
paths = ["parts/**/*.py"]        # saving a matching file starts a build; default: the entries
ignore = ["**/out/**"]           # skipped on top of the always-ignored files below
debounce_ms = 400                # wait this long after the last save before building

[build]
entries = ["parts/*.py"]         # the scripts that produce geometry, each run on its own
command = ["python", "{entry}"]  # no shell; {entry} = the entry's path, {stem} = its name without extension
timeout_s = 120                  # a build running longer is killed and reported as a Timeout
jobs = 2                         # entries built in parallel

[capture]
outputs = []                     # files a build writes that become parts, e.g. ["out/**/*.stl"]

[store]
max_snapshots = 1000             # beyond this, the oldest snapshots are deleted

[server]
host = "127.0.0.1"
port = 7878
```

Paths and globs are relative to the project root and use `/` on every OS. `*` stays within one directory and `**` matches any number of them. An item of `entries` that starts with `!` excludes the files it matches, as in `.gitignore`: `entries = ["parts/*.py", "!parts/common.py"]`. An excluded file is still watched, so saving it rebuilds every entry: this is how a helper module can sit next to the part scripts. At least one item must be a plain glob, and `!` has this meaning only in `entries`.

These are always ignored: `.cadwatch/`, `.cadwatch-replay/`, `.git/`, `__pycache__`, `*.pyc`, editor swap files (`*.swp`, `*~`, `.#*`), `.venv`, `node_modules`, `site-packages` and the `capture.outputs` globs. Unknown keys are errors, so a typo does not pass silently.

## How a build works

- Saves are debounced: cadwatch waits until `debounce_ms` passes with no new change, so an editor's atomic save, a file written in several chunks or an agent writing several files starts one build. Moving, renaming or deleting a directory counts as a change to the files in it.
- A changed entry rebuilds only itself. A changed watched file that is not an entry, such as a shared module, rebuilds every entry. A save that changes no bytes builds nothing, unless the last build failed: then it is a retry.
- Builds are never cancelled for new changes, only for the timeout. Changes made during a build queue exactly one follow-up build. When an entry's run ends, cadwatch stops every process it left behind.
- On start, `cadwatch serve` builds every entry once, unless the newest snapshot built without error from the same sources with the same entries, `command`, `timeout_s` and `capture.outputs`.
- Every completed build, failed or not, becomes a numbered snapshot in `.cadwatch/`: the sources as they were when the build started, the diff against the previous snapshot, the log, the notes and the meshes (GLB, stored by content hash, so the same geometry always gets the same hash).
- When an entry fails, its last good parts carry over marked stale, and the snapshot records the error with the file and line it points at. Parts of other entries carry over unchanged.
- One `cadwatch serve` writes to a store at a time: a second one for the same project is refused (except on Windows and on file systems without file locks, where nothing guards this yet). `serve --no-watch` only reads, so it can run beside it.
- Past `max_snapshots` (default 1000), the oldest snapshots are deleted, along with any meshes and sources that no remaining snapshot uses.

## Using it with AI agents

Print the agent instructions and paste them into your project's `AGENTS.md` or `CLAUDE.md`:

```sh
cadwatch agent-snippet >> AGENTS.md
```

<details>
<summary>What <code>cadwatch agent-snippet</code> prints</summary>

````markdown
## cadwatch: note each CAD edit before you make it

cadwatch rebuilds this project's CAD scripts on every save and records each result, so people
can watch the model grow and replay how it was built, with your notes next to each shape.

Before each edit of a CAD file, run one note that says what you are about to change and why:

```sh
# good: what changes, with the numbers, and why
cadwatch note "Adding four M3 holes (3.4 mm) 5 mm in from the corners so the plate can be bolted"
cadwatch note "Rib fillet from 2 to 1 mm: the last build failed because 2 mm can't fit a 3 mm rib"
# bad: says nothing about what changes or why
cadwatch note "Updating bracket.py"
```

- One note per edit, sent before you save the file. One or two sentences.
- Notes are cheap and never block. If no cadwatch server is running, the command fails
  harmlessly: ignore the error and carry on.
- In the script, call show() for each final part and step() for intermediate states worth
  seeing. Keep the import guard, so the script still runs without cadwatch:

```python
try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

step("base plate", plate)
show(bracket, name="bracket")
```

- Failed builds are recorded too, and their error (with file and line) shows in the cadwatch
  UI. Fix the script and save again.
````

</details>

With it, the agent runs `cadwatch note "..."` before each edit of a CAD file. The note attaches to the next snapshot, so the replay shows the agent's reasoning next to the shape it produced, including the failed attempts and their fixes. `cadwatch note` finds the running server from anywhere in the project, and exits with an error when no server is running. A note sent while a build runs, or just before the server restarts, attaches to the next build.

## Replaying git history

To see how a model was built in the past, rebuild its git history:

```sh
cadwatch replay-git main~30..main
cadwatch serve --store .cadwatch-replay --no-watch
```

`replay-git` takes the commits in the range that changed a watched file, oldest first. It exports each one with `git archive` into a temporary directory and builds it there, so your working tree, index and `HEAD` are never touched. The snapshots go to `.cadwatch-replay/`, with each commit's subject as the note. When it finishes, it prints the `serve` command to run, with the store path as seen from the current directory. `--max N` keeps only the newest N commits (default 50). The store must be empty: delete it, or pass another `--store`, to replay again.

## Commands

| Command | What it does |
| --- | --- |
| `cadwatch init [--yes]` | Write `cadwatch.toml` for the project in this directory. `--yes`: add `.cadwatch/` to `.gitignore` without asking. |
| `cadwatch serve [--host HOST] [--port PORT] [--no-watch] [--store STORE] [--open]` | Watch, build and serve the UI. `--host` and `--port` default to `[server]` in `cadwatch.toml`. `--no-watch`: only serve stored snapshots, read-only. `--store`: default `<root>/.cadwatch`. `--open`: open the UI in a browser. |
| `cadwatch note [--author AUTHOR] [--store STORE] TEXT` | Attach a note (up to 2000 characters) to the next build of the running server. `--author`: default `agent`. `--store`: the same directory as `serve --store`, when that was used. |
| `cadwatch demo [--speed SPEED] [--export-fixtures DIR] [--host HOST] [--port PORT] [--open]` | Watch a scripted agent build a bracket. `--speed 2` runs it twice as fast. `--export-fixtures DIR`: record it headless into `DIR` instead of serving it. Default address `127.0.0.1:7878`. |
| `cadwatch replay-git [--max MAX] [--store STORE] [REV_RANGE]` | Rebuild the git history into a separate store. `REV_RANGE` (such as `main~30..main`) defaults to the whole history of `HEAD`. `--max`: most commits to build, default 50. `--store`: default `<root>/.cadwatch-replay`. |
| `cadwatch agent-snippet` | Print instructions for `AGENTS.md` or `CLAUDE.md`. |
| `cadwatch --version` | Print the version. |

`serve`, `note` and `replay-git` find the project root by looking for `cadwatch.toml` in the current directory and its parents. A parent's file counts only when you own it.

## HTTP API and fixtures

The server's API lives under `/api`: the session, the snapshot list, each snapshot with its diff, sources and log, meshes as GLB, `POST /api/rebuild`, `POST /api/notes` and a Server-Sent Events stream at `/api/events`.
Every endpoint, event and data type is defined in [CONTRACT.md](CONTRACT.md), which both the backend and the UI implement.
Units are millimetres, Z up.

[`fixtures/`](fixtures/) is a static copy of that API, recorded from the demo: the session, every snapshot with its diff and log, the GLB meshes, and the event stream with timings in `events.jsonl`. The UI is developed and tested against it. To regenerate it, run this from the repository root:

```sh
cadwatch demo --export-fixtures fixtures
```

## Security

- The server binds `127.0.0.1` by default, so only your machine can reach it.
- cadwatch runs your project's scripts, with your permissions, on every save. Only serve projects you trust. That includes `replay-git`, which runs the code of old commits.
- `--host 0.0.0.0` exposes your models and source code to everyone on the network, with no authentication. cadwatch prints a warning when you do this.
- Requests with a foreign `Host` header are refused, which blocks DNS rebinding: on a loopback address only `localhost` and loopback IPs are answered, and with `--host 0.0.0.0` only IP addresses and this machine's own name (so not a VPN or reverse-proxy name). Cross-site POSTs are always refused.
- cadwatch has no telemetry, and the tool itself makes no network requests: the only traffic is between your browser (or `cadwatch note`) and the local server.

## Troubleshooting

- **`NoGeometry: parts/x.py ran but produced no geometry`**: the script ran but did not call `show()`. For OpenSCAD and other tools that write files, set `capture.outputs` to match the files they write. If the file is a helper module and not a part, exclude it from `entries` with a `!` item.
- **`ModuleNotFoundError: No module named 'build123d'`** (or `'cadquery'`): `command` runs a Python without your CAD library. Set it to the full path of the right interpreter (see [Quickstart](#quickstart)).
- **`CommandError: command not found: python`** (or `openscad`): the program is not on the `PATH` cadwatch was started with. Put its full path in `command`.
- **`Timeout: timed out after ... s`**: the build took longer than `build.timeout_s` (default 120), so cadwatch killed it and every process it started. Raise `timeout_s` for slow models.
- **Saving does nothing**: the file does not match `watch.paths` or `build.entries`, or it is ignored. `cadwatch serve` prints what it watches when it starts. Globs are relative to the project root, and `parts/*.py` does not match files in subdirectories: use `parts/**/*.py` for that.
- **`MeshError: ... reading .3mf files needs networkx and lxml`**: install the extra with `pipx install "cadwatch[3mf]"`, or `pipx inject cadwatch networkx lxml`.
- **`port 7878 is already in use`**: another program holds the port. If it is cadwatch serving another project, use `cadwatch serve --port 7879` here; otherwise stop it.
- **`another cadwatch server is already using ...`**: this project already has a server, at the address shown. Use that one, or stop it first.

## Development

```sh
git clone https://github.com/Jamot32/cadwatch
cd cadwatch
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                      # about 30 s; pytest -m "not slow" skips the slowest tests
ruff check . && ruff format --check .
```

- `src/cadwatch/`: the Python backend (CLI, watcher, builder, snapshot store, server). `shim/cadwatch_capture.py` is the capture shim that user scripts import.
- `tests/`: the pytest suite. `tests/contract.py` checks data shapes against `CONTRACT.md`.
- `web/`: the browser UI, built with npm and documented in its own README.
- `CONTRACT.md`: the API and data contract between the backend and the UI. Don't change it on your own: implement it as written, and propose changes in a **Contract change proposal** section of your pull request.

CI runs ruff and pytest on Ubuntu and macOS with Python 3.10 and 3.12, and checks that the wheel bundles a built UI.

## Licence

MIT, see [LICENSE](LICENSE).
