# Prompt: cadwatch backend, builds and logic

You are the lead backend engineer for **cadwatch**. Build the Python package, CLI, file watcher, build runner, snapshot store and local server, and make it a solid open-source release. Work autonomously and leave the repo in a state a stranger can `pipx install` and use.

## What cadwatch is

cadwatch is an open-source, local-first tool for **watching an AI coding agent (or a person) build 3D CAD models from code**, using build123d, CadQuery or OpenSCAD.

It watches a project's CAD scripts and rebuilds them on every save. It turns each result into a **snapshot**: meshes, source files, diff, log, errors and the agent's notes. It streams snapshots live to a web UI, so a viewer sees the model grow in real time and can replay its whole history like a video.

A separate UI agent is building `web/` at the same time.

## Scope and rules

- You own `src/`, `tests/`, `examples/`, `fixtures/`, `pyproject.toml`, `.github/` and `README.md`. Don't edit `web/`.
- Read `CONTRACT.md` in full first. It fixes the API, the events, the data types, the capture protocol and the build semantics. Implement it exactly. If it is wrong, implement it anyway and add a "Contract change proposal" section to your PR.
- Finish by pushing your branch and opening a PR to `main` with `gh pr create`. Don't merge it.
- Prefer the standard library and few dependencies. Every dependency must earn its place.

## Tech

- Python 3.10 or newer, built with hatchling, installed as the console script `cadwatch = cadwatch.cli:main`.
- Dependencies:
  - `starlette` and `uvicorn` for HTTP and SSE (FastAPI is not needed)
  - `watchfiles`
  - `trimesh` and `numpy` for mesh conversion and stats
  - `tomli` only on Python 3.10, otherwise `tomllib`
  - `argparse` for the CLI
- The UI build at `web/dist/` is force-included into the wheel as `cadwatch/static/`. When neither exists, `/` serves a small "UI not built yet" page.
- A suggested module layout; change it if you find a cleaner one:
  - `cli`, `config`, `watcher`, `builder`
  - `capture` and `shim/cadwatch_capture.py`
  - `mesh`, `store`, `diffing`, `server`, `events`, `demo`, `gitreplay`

## Configuration: `cadwatch.toml` at the project root

```toml
[project]
name = "my-parts"

[watch]
paths = ["parts/**/*.py"]
ignore = ["**/out/**"]          # added automatically, always: .cadwatch/**, .git/**, __pycache__, *.pyc, editor swap files (*.swp, *~, .#*), capture.outputs
debounce_ms = 400

[build]
entries = ["parts/*.py"]                 # scripts that produce geometry
command = ["python", "{entry}"]         # argv template; {entry} = path relative to root, {stem} = file stem; never run through a shell
timeout_s = 120
jobs = 2                                 # entries built in parallel

[capture]
outputs = []                             # e.g. ["out/**/*.stl"] for OpenSCAD: command = ["openscad", "-o", "out/{stem}.stl", "{entry}"]

[store]
max_snapshots = 1000

[server]
host = "127.0.0.1"
port = 7878
```

- `cadwatch init` writes this file by detection: `*.py` files importing build123d or cadquery become entries, and `*.scad` files get an OpenSCAD command. It never overwrites an existing file.
- `python` in `command` should be the user's CAD environment. `init` picks the active venv's interpreter when there is one, and the README explains how to point it elsewhere.

## Build logic

1. **Watch.** Collect file events until `debounce_ms` passes with no new event. Editors save atomically (write a temp file, then rename), so key on the final paths and drop ignored ones.
2. **Choose what to build.** A changed entry rebuilds only itself. A changed non-entry watched file (a shared module) rebuilds all entries. A `POST /api/rebuild` builds the requested entries, or all of them.
3. **Coalesce, don't cancel.** While a build runs, record new changes. When it finishes, run exactly one follow-up build for all of them. Every completed build becomes a snapshot, so the replay shows each state the agent produced.
4. **Freeze the sources.** At build start, read every watched file and store it as a content-addressed blob. That defines the snapshot's `files` and its diff, even if files change during the build.
5. **Run each entry.**
   - Run it in its own subprocess with the capture environment from `CONTRACT.md`, the project root as cwd and no shell.
   - Start it in a new process group; on timeout, kill the whole group (on Windows, `CREATE_NEW_PROCESS_GROUP` plus `taskkill /T /F`).
   - Stream stdout and stderr line by line as `build_log` events and to the stored log.
6. **Collect the geometry.**
   - Read `manifest.jsonl`, then add files matching `capture.outputs` whose mtime is at or after the build start.
   - Convert each file with trimesh to a GLB in raw millimetres, Z-up, with no axis change.
   - Compute the stats: triangles, bbox, volume (only when watertight), watertight.
   - Hash for stability: the same geometry must give the same hash on every rebuild. Hash the canonical exported bytes and **test that exporting twice gives identical bytes**. If it doesn't, hash something deterministic, such as sorted vertices and faces.
7. **Handle errors.**
   - Non-zero exit: parse the Python traceback, including SyntaxError's format and errors raised in imported modules. Report the deepest frame inside the project root as a relative `file`/`line`.
   - Timeout: `type: Timeout`.
   - Exit 0 with no geometry: `type: NoGeometry`, with a message saying to call `show()` or set `capture.outputs`.
   - The failed entry's last good parts carry over as `stale`.
8. **Write the snapshot.** Assign the next `seq`. Compute `changed`, `changed_parts`, `geometry_changed` and `diffstat`. Attach pending notes. Write atomically (temp file, then rename). Emit `snapshot` and `status`.
9. **On startup**, build all entries once (`trigger.kind: initial`), unless the newest stored snapshot's sources match the disk.

## Storage: `.cadwatch/` in the project root

- `snapshots/000012.json`: the full Snapshot
- `logs/000012.log`
- `blobs/<sha256>.glb` and `blobs/<sha256>.src`, content-addressed and immutable
- `server.json`: `{pid, host, port}`, written on start and removed on exit, so the CLI can find a running server
- One writer only: all store mutations go through the asyncio loop.
- Retention: beyond `max_snapshots`, delete the oldest snapshots, then garbage-collect unreferenced blobs.
- `cadwatch init` adds `.cadwatch/` to `.gitignore` when the project is a git repo, after asking with a printed y/N prompt; `--yes` skips the prompt.

## Server

- Starlette app implementing every endpoint and event in `CONTRACT.md`. Each SSE client has its own queue, the server sends keep-alive comments every 15 s, and closed clients are cleaned up.
- **Security:** this runs local code, so bind `127.0.0.1` by default.
  - `--host 0.0.0.0` prints a clear warning that anyone on the network can see the models and code.
  - Never read the filesystem from a request path. The source endpoint looks the path up in the snapshot's `files`, and the blob endpoint accepts only `[0-9a-f]{64}`.
  - Limit request bodies to 16 kB.
- `--no-watch` serves an existing store read-only (`read_only: true`).
- `--open` opens the browser.

## CLI

- `cadwatch init [--yes]`
- `cadwatch serve [--host] [--port] [--no-watch] [--store DIR] [--open]`
- `cadwatch note "text" [--author agent]`: POSTs to the running server, found through `server.json`, and exits non-zero with a clear message when no server runs.
- `cadwatch demo [--speed 1.0] [--export-fixtures DIR]`: see below.
- `cadwatch replay-git [REV_RANGE] [--max N] [--store DIR]`: see below.
- `cadwatch agent-snippet`: prints a short block for the user to paste into `AGENTS.md` or `CLAUDE.md`. It tells coding agents to run `cadwatch note "<what I'm about to change and why>"` before each edit of a CAD file. This makes the agent's reasoning visible in the replay, so make the wording good.

## Demo (used for README GIFs, UI development and CI)

- `cadwatch demo` creates a temporary project and starts the server. A scripted "agent" then rewrites one part script in about 12 steps, about 2 s apart at `--speed 1`: plate, mounting holes, slot, ribs, chamfers, and so on. It posts a note before each step.
- Along the way it includes one deliberate error that the next step fixes, one refactor that leaves the geometry the same, and `step()` calls in at least two versions.
- It must run with **only cadwatch's own dependencies**: use trimesh primitives and the `sys.executable` interpreter. When build123d can be imported, use a build123d version of the script instead.
- `--export-fixtures DIR` runs the demo headless as fast as possible and writes the fixture layout from `CONTRACT.md`. Commit the output to `fixtures/` so the UI can test against real data.

## Git replay (see how a model was built in the past)

- `cadwatch replay-git main~30..main` takes the commits in that range that touched watched paths, oldest first.
- For each commit, export the tree with `git archive` into a temporary directory, or use `git worktree add` and remove it after. Never check out or touch the user's working tree.
- Run the entries there and store the snapshots in a separate store (default `.cadwatch-replay/`) with `trigger.kind: git` and `trigger.commit` set. The commit subject becomes the snapshot's note.
- When it finishes, print the command to view it: `cadwatch serve --store .cadwatch-replay --no-watch`.

## Tests (pytest) and CI

- Tests cover:
  - config defaults and validation
  - debounce and coalescing (one follow-up build, never cancellation)
  - entry versus shared-module rebuild selection
  - timeout kills the process group
  - traceback parsing for runtime errors, SyntaxError and errors in imported modules
  - the shim: a no-op without the env var, and a correct manifest with it
  - mesh conversion: a 10 mm cube has volume 1000 and bbox [0,0,0]–[10,10,10], with no axis flip
  - hash stability across rebuilds
  - store retention and blob garbage collection
  - every endpoint through Starlette's TestClient, including 404s and path traversal attempts (`../`, absolute paths, bad hashes)
  - an end-to-end run of the demo that asserts the event order and the snapshot shapes against `CONTRACT.md`
- Keep the suite under 60 s; mark slow tests.
- GitHub Actions: ubuntu-latest and macos-latest, Python 3.10 and 3.12, running ruff and pytest. A separate job runs `npm ci && npm run build` in `web/` only when `web/package.json` exists.

## README

- What it is, in two sentences, with a demo GIF placeholder.
- Install (`pipx install cadwatch` and from source).
- Quickstart: `init`, then `serve`, then save a file.
- Examples for build123d with `show()` and `step()`, CadQuery, and OpenSCAD through `capture.outputs`.
- Using it with AI agents (`agent-snippet` and `note`), and git replay.
- Security notes, the contract link and an MIT licence badge.

## Non-goals for v1

- No code editor, no cloud, no accounts.
- No LLM calls inside the tool.
- No server-side boolean or geometry diffing; the UI's ghost overlay covers that.
- No mesh decimation; warn above 2 M triangles.

## Done criteria

- `pipx install .` followed by `cadwatch demo --open` works on a clean machine. It shows the live build in the UI if `web/dist` exists, otherwise the placeholder page plus a working API.
- All tests pass and CI is green.
- `fixtures/` is committed.
- The PR is open as described in "Scope and rules", listing any contract proposals.
