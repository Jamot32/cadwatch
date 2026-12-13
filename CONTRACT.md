# cadwatch contract, v1

The single source of truth between the backend (Python, `src/`) and the UI (`web/`). Both sides implement exactly this.
If something here looks wrong, implement it as written anyway and add a section titled **Contract change proposal** to your pull request. Never change this file on your own.

## Ownership

- Backend: `src/`, `tests/`, `examples/`, `fixtures/`, `pyproject.toml`, `.github/`, `README.md`
- UI: everything under `web/` (its docs go in `web/README.md`)
- Shared, changed only through a reviewed proposal: `CONTRACT.md`, `prompts/`

## Ports and serving

- The backend serves on `http://127.0.0.1:7878`. The API lives under `/api` and the built UI is served at `/`.
- In a repo checkout the backend serves the UI from `web/dist/`. When installed as a package it serves the copy bundled as `cadwatch/static/`.
- The UI dev server is Vite on port 5173 and proxies `/api` to 7878. Built UI code uses relative URLs only (`/api/...`).

## Units and axes

Millimetres, right-handed, **Z-up**, as authored in CAD. GLB files hold raw millimetre coordinates with no axis conversion. The UI rotates its scene root so +Z points up on screen.

## Capture protocol (user script to backend)

The backend runs each entry script with these environment variables:

- `CADWATCH_CAPTURE_DIR`: an empty directory for this run of this entry
- `CADWATCH_ENTRY`: the entry path, relative to the project root
- `PYTHONPATH` with a directory prepended that holds `cadwatch_capture.py`. That shim uses the standard library only and ships inside the package, so the user installs nothing into their CAD environment.

```python
from cadwatch_capture import show, step, note
show(obj, name=None, color=None)   # a final part; names default to "part", "part-2", ...
step(label, obj, name=None)        # an intermediate state, kept in call order
note(text)                         # a note attached to this build's snapshot
```

- All three do nothing when `CADWATCH_CAPTURE_DIR` is unset, so scripts still run on their own.
- `obj` may be a build123d Shape, Part, Compound or BuildPart (its `.part`), a CadQuery Workplane or Shape, a `trimesh.Trimesh`, or a path to an STL, OBJ, 3MF, PLY or GLB file.
- The shim writes a binary STL, or copies the given file, into the capture directory. It then appends one JSON line to `manifest.jsonl` there: `{"kind": "part"|"step"|"note", "name", "label", "file", "color", "text"}`.
- File capture: files matching the `capture.outputs` globs that were modified during the run also become parts, named by file stem. This lets tools such as OpenSCAD work without the shim.

Recommended import guard for user scripts:

```python
try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None
```

## Data types

### Part

```json
{
  "name": "bracket",
  "entry": "parts/bracket.py",
  "hash": "<64 hex chars>",
  "url": "/api/blobs/<hash>.glb",
  "color": "#d9a441",
  "changed": true,
  "stale": false,
  "stats": {
    "triangles": 12034,
    "bbox_mm": {"min": [0, 0, 0], "max": [60, 40, 12]},
    "volume_mm3": 18342.5,
    "watertight": true
  }
}
```

- `name` is unique within a snapshot. When two entries use the same name, the backend prefixes the entry stem: `bracket/part`.
- `color` may be `null`. The UI then picks a palette colour from a stable hash of `name`.
- `hash` is stable: the same geometry always gives the same hash, and blobs never change once written.
- `changed`: the hash differs from the part of the same name in the previous snapshot, or the part is new.
- `stale`: this entry's build failed, so the part was carried over from the last good build.
- `volume_mm3` is `null` when the mesh is not watertight.

### Step

`{"index": 0, "label": "base plate", "entry": "parts/bracket.py", "parts": [Part]}`. In steps, `changed` and `stale` are always false.

### SnapshotSummary

```json
{
  "seq": 12,
  "created_at": "2026-12-12T14:02:11.120Z",
  "status": "ok",
  "duration_ms": 1840,
  "trigger": {"kind": "file", "files": ["parts/bracket.py"], "commit": null},
  "geometry_changed": true,
  "part_count": 3,
  "changed_parts": ["bracket"],
  "step_count": 4,
  "note": "Adding M3 holes",
  "error_summary": null,
  "diffstat": {"added": 12, "removed": 3}
}
```

- `status`: `ok` or `error`.
- `trigger.kind`: `initial`, `file`, `manual`, `demo` or `git`.
- `trigger.commit` is set only for `git`: `{"sha", "subject", "author", "date"}`.
- `note`: the first note's text, or `null`.
- `error_summary`: one line, such as `NameError: name 'hole_d' is not defined (parts/bracket.py:42)`.

### Snapshot (full)

SnapshotSummary plus:

```json
{
  "parts": [Part],
  "steps": [Step],
  "files": [{"path": "parts/bracket.py", "status": "modified", "hash": "<hex>"}],
  "notes": [{"at": "2026-12-12T14:02:09.000Z", "author": "agent", "text": "Adding M3 holes"}],
  "error": null
}
```

- `files` lists every watched file at this snapshot. `status` is `added`, `modified`, `deleted` or `unchanged`, compared with the previous snapshot.
- `error` is `{"type", "message", "entry", "file", "line", "traceback"}`. `file` and `line` point at the deepest frame inside the project, or are `null`.
- Special `type` values: `Timeout`, and `NoGeometry` (the script ran but produced nothing).

## HTTP API

Errors are always `{"error": "<code>", "message": "..."}` with a fitting status code.

- **`GET /api/session`**: `{"contract": 1, "app_version", "project", "root", "read_only", "status": "idle"|"building", "build": null | {"build_id", "started_at", "entries", "files"}, "watching": [globs], "entries": [paths], "latest_seq", "units": "mm", "up_axis": "+Z"}`. `read_only` is true when the server only serves stored snapshots (`--no-watch`, git replays); the UI then hides rebuild.
- **`GET /api/snapshots?after=0&limit=500`**: `{"snapshots": [SnapshotSummary], "latest_seq"}`, ascending by `seq`.
- **`GET /api/snapshots/{seq}`**: the full Snapshot. Returns 404 for an unknown `seq`.
- **`GET /api/snapshots/{seq}/diff?against={seq2}`**: `against` defaults to the previous snapshot, or to an empty tree for the first one. Returns `{"from", "to", "files": [{"path", "status", "added", "removed", "unified"}]}`, changed files only, where `unified` is the text of a unified diff.
- **`GET /api/snapshots/{seq}/source?path=...`**: `text/plain` file content at that snapshot. Returns 404 unless `path` is listed in that snapshot's `files`.
- **`GET /api/snapshots/{seq}/log`**: `text/plain` stdout and stderr of every entry built in that cycle, each section headed `=== <entry> ===`.
- **`GET /api/blobs/{hash}.glb`**: `model/gltf-binary` with `Cache-Control: public, max-age=31536000, immutable`.
- **`POST /api/rebuild`**: body `{}` or `{"entries": [...]}`. Returns 202 `{"queued": true}`, or 409 when `read_only`.
- **`POST /api/notes`**: `{"text": "...", "author": "agent"}`. Returns 201 `{"attached_to": "next"}`. `text` is 1 to 2000 characters, otherwise 400.

## Events: `GET /api/events` (Server-Sent Events)

Each event has an `event:` name, a JSON `data:` line and an increasing `id:`.

- `hello`: the session object, sent on connect
- `status`: `{"status", "build"}`, whenever either changes
- `file_changed`: `{"files": [...], "at"}`
- `build_started`: `{"build_id", "entries", "files", "at"}`
- `build_log`: `{"build_id", "entry", "stream": "stdout"|"stderr", "line"}`
- `snapshot`: a SnapshotSummary, sent for both `ok` and `error`
- `note`: a note plus `{"attached_to": "next"}`

The server sends a `: ping` comment every 15 s. It does not replay missed events: after a reconnect the client fetches `/api/session` and `/api/snapshots?after=<last seq it has>`.

## Build semantics the UI can rely on

- `seq` starts at 1 and goes up by exactly 1 per completed build. It is never reused.
- Every completed build becomes a snapshot, both `ok` and `error`. Builds are never cancelled for new changes, only for a timeout. Changes made during a build queue exactly one follow-up build.
- In an error snapshot, the failed entry's parts are the last good ones, marked `stale: true`. Parts of entries that were not rebuilt carry over unchanged.
- `geometry_changed` is false when every part hash and the set of part names match the previous snapshot, as with a refactor that leaves the shape the same.
- Notes posted between builds attach to the next completed snapshot.

## Fixtures

`cadwatch demo --export-fixtures fixtures/` writes a static copy of the API for UI tests:

- `fixtures/api/session.json`
- `fixtures/api/snapshots.json`
- `fixtures/api/snapshots/<seq>.json`
- `fixtures/api/snapshots/<seq>/diff.json`
- `fixtures/api/snapshots/<seq>/log.txt`
- `fixtures/api/blobs/<hash>.glb`
- `fixtures/events.jsonl`, the recorded event stream with a relative `t_ms` field per event
