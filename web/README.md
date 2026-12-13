# cadwatch viewer

Watch the current build, open a past version to inspect it, or play the sequence from the beginning. The viewer runs locally in a WebGL 2 browser. The [live history screenshot](docs/screenshots/live.png) shows a new build arriving while the viewer stays on build 15.

## Run from a checkout

Use Node.js 22.12+ and npm. These commands start in the repository root.

```sh
cd web
npm ci
npm run dev
```

Open [the procedural demo](http://127.0.0.1:5173/?mock=1) for a self-contained example. To make the demo the default, run `VITE_MOCK=1 npm run dev`. Use `?mock=0` to override it.

[The regular viewer](http://127.0.0.1:5173/) uses Vite's proxy from `/api` to `http://127.0.0.1:7878`. Run `cadwatch demo` in a second terminal when the Python package is available. The app uses the [v1 contract](../CONTRACT.md), including the named events on `/api/events`.

```sh
npm test
npm run build
npm run preview
```

The build type-checks the project and writes relative assets to `web/dist/`. The Python server can serve that directory directly at `/`. For a standalone production check, open [the preview demo](http://127.0.0.1:4173/?mock=1). The bundle includes Inter, JetBrains Mono and their licenses. The mock and Python grammar load on demand. No CDN or external font service is required.

## Try a build history

The demo generates a motor bracket from profiles, bores, gussets and brass inserts, then exports the meshes with Three.js GLTFExporter. It starts with 15 builds. Inspect #8 for a missing drill diameter and #10 for a refactor with no geometry change. Click **Rebuild** to append a build. Refreshing starts over.

| Demo | What to look for |
| --- | --- |
| [Empty](http://127.0.0.1:5173/?mock=1&state=empty) | Watched paths and entries before the first save |
| [Building](http://127.0.0.1:5173/?mock=1&state=building) | A 15-second build with streaming output in Log |
| [Failure](http://127.0.0.1:5173/?mock=1&state=error) | The last good part and the failing Python line |
| [Disconnected](http://127.0.0.1:5173/?mock=1&state=disconnected) | A dropped connection that recovers after about 19 seconds |
| [Read-only](http://127.0.0.1:5173/?mock=1&state=replay) | Git commit captions and no rebuild button |
| [Live](http://127.0.0.1:5173/?mock=1&state=live) | Step back, wait for the new build counter, then press L |
| [40 builds](http://127.0.0.1:5173/?mock=1&state=stress) | Play through once to warm the cache, then drag across the ruler |

When a backend fixture export is available, place it in the repository's `fixtures/` directory using `cadwatch demo --export-fixtures fixtures/` from the repository root. Open [fixture replay](http://127.0.0.1:5173/?fixtures=1) on the dev server. Vite serves the exported files without copying project data into the production bundle. The adapter reads the recorded event times and exposes only builds reached so far. Fixture exports omit source files, so an error outside a diff may show “Source unavailable”.

## Inspect and replay

Drag to orbit, right-drag to pan and scroll to zoom. Hover for mesh statistics. Click a model to find its row in **Parts**. The eye toggles visibility. Double-click a row or use its isolate button to solo a part, then repeat to restore the assembly. Dimensions follow the visible parts. A warning beside an open mesh means it may cause trouble in a slicer.

Drag the timeline to scrub. Tall bars mark geometry changes, short bars mark unchanged geometry and an outlined × marks a failure. Flags indicate notes and commit symbols indicate Git snapshots. Switch **By index** to **By time** to expose gaps between edits. For builds with steps, use the strip above the ruler to see intermediate states and **Final** to return.

At the newest build, Play starts again at the beginning. Elsewhere it starts at the playhead. Playback holds each build for 900 ms at 1×, 450 ms at 2× and 3.6 seconds at 0.25×. **Compare snapshots** pins a reference on the right while the timeline controls the left. Orbit either view to move both. **Record WebM** starts playback and downloads a captioned clip when playback finishes, pauses or recording stops. Recording uses the primary viewport and requires canvas capture and WebM support in MediaRecorder.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| ← / → | Previous or next build |
| Home / End | First or last build |
| L | Return to live |
| I | Open or close the inspector |
| F | Fit visible geometry |
| 1 / 2, 3 / 4, 5 / 6, 7 | Front / back, left / right, top / bottom, isometric |
| O | Perspective or orthographic |
| E / W | Feature edges / wireframe |
| D | Ghost the previous build |
| X | Section plane with axis and offset in mm |
| G | Grid |
| Shift + arrows, Shift + W A S D, + / − | Orbit, pan and zoom when the canvas has focus |
| ? / Escape | Shortcut guide / dismiss |

## Design decisions

- **Keep the workpiece still.** A moving camera can look like a geometry change. Each project remembers its pose locally. The first mesh gets a fit if there is no saved pose. Later builds inherit that view. A single scene rotation maps authored Z-up millimetres to the camera's vertical axis.
- **Use the model as the main source of detail.** Matte surfaces, two directional lights, ambient sky light, fine feature lines and a fading adaptive grid make shallow recesses legible. Amber connects live status, selection and changed geometry. Status shapes, text and focus rings provide additional cues. Reduced motion replaces the change fade with a timed outline.
- **Keep the timeline in reach.** The ruler stays full width as the inspector resizes. The inspector docks at 1280 px, slides over the model on smaller screens and opens as a bottom sheet below 900 px. The phone sheet also holds project controls. The graphite theme follows the system preference unless the user selects Dark or Light. Theme tokens live in `src/tokens.css`.
- **Give inspection time priority.** Moving off the latest build stops automatic advancement. On reconnect the client reads the session and pages forward from its last contiguous sequence number. It buffers events during catch-up, ignores duplicates and retries gaps with delays of 1, 2, 5 and 10 seconds.
- **Pay for geometry when it is useful.** The viewer decodes GLBs by immutable hash and prefetches three builds in either direction. The per-viewer LRU estimates about 250 MiB of geometry and edge buffers. Displayed and fading meshes stay pinned until their last use. Idle canvases redraw only on demand.
