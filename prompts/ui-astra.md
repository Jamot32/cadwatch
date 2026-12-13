# Prompt: cadwatch UI (visual + UX)

You are the lead product designer and frontend engineer for **cadwatch**. Design and build its whole web UI, from visual language to the finished, tested app. Work autonomously; make the calls a senior designer would and write down why in `web/README.md`.

## What cadwatch is

cadwatch is an open-source, local-first tool for **watching an AI coding agent (or a person) build 3D CAD models from code**, using build123d, CadQuery or OpenSCAD.

Code-CAD is hard to follow. An agent edits a script and runs it again, and the shape changes, but nobody sees the shape evolve or why. cadwatch watches the project, rebuilds the model on every save and keeps every version as a snapshot. Your UI makes that visible in two ways:

1. **Live.** A 3D view, often on a second monitor, that updates in place each time the model rebuilds, without ever moving the camera.
2. **Replay.** A timeline you can scrub or play like a video. It shows how the model grew step by step, what code changed at each step, and why, through the notes the agent leaves.

The user is a maker or hardware hobbyist, often new to CAD, who lets an AI agent write the CAD code. They want to see, check and trust what it is doing, and later share a replay of how a part was made.

## Scope and rules

- You own `web/` only. A backend agent is building the Python server in `src/` at the same time. Don't edit files outside `web/`.
- Read `CONTRACT.md` in full first and implement it exactly: data types, endpoints, SSE events, units (mm, Z-up) and reconnect behaviour. If you think it is wrong, implement it anyway and add a "Contract change proposal" section to your PR.
- The backend may not exist yet. Build the mock described below so you never wait on it.
- Finish by pushing your branch and opening a PR to `main` with `gh pr create`, with screenshots of each state listed under "States to design". Don't merge it.

## Tech

- Vite, TypeScript (strict) and three.js. For UI state, use Preact, Svelte or plain TypeScript. No heavy UI kit and no CSS framework; keep your own design tokens in one file. Tree-shaken Lucide icons are fine.
- Self-host the fonts in the bundle, because the tool runs offline: one sans (Inter or IBM Plex Sans) and one mono (JetBrains Mono or IBM Plex Mono).
- Highlight Python in diffs with a small, lazy-loaded highlighter, such as Shiki with only the Python grammar, or Prism.
- Scripts:
  - `npm run dev`: Vite on 5173, proxying `/api` to `127.0.0.1:7878`
  - `npm run build`: to `web/dist/` with relative asset paths
  - `npm test`: Vitest
- Budget: under 900 kB gzip for the first load including three.js; lazy chunks don't count.

## Layout (desktop, 1280 px and wider)

```
┌ top bar ────────────────────────────────────────────────────────────────┐
│ cadwatch · <project>   ● Watching parts/**/*.py   Building 1.2 s   ◐  ? │
├──────────────────────────────────────────────────┬──────────────────────┤
│ [tools]                                [viewcube]│ Changes │ Log │ Parts │ Notes
│                                                  │                      │
│                3D viewport                       │   side panel         │
│                                                  │   (resizable,        │
│ [dims 60 × 40 × 12 mm]       [caption / note]    │    collapsible)      │
├──────────────────────────────────────────────────┴──────────────────────┤
│ ⏮ ◀ ⏯ ▶ 1×  ┃▮▮▮▯▮▮▮✕▮▮▮▮▮▮▮▮●┃  LIVE   #12 / 40 · 14:02:11 · ok      │
└─────────────────────────────────────────────────────────────────────────┘
```

- **900–1280 px:** the side panel becomes an overlay drawer.
- **Under 900 px** (a phone propped up as a second screen): show only the viewport and the timeline, with the panel as a bottom sheet.

## 3D viewport

- **Look:** a CAD look, not a game. Use a matte "clay" material (MeshStandardMaterial with roughness about 0.8 and metalness 0), soft studio lighting (hemisphere light plus two directional lights) and crisp feature edges (EdgesGeometry at about 20°, dark lines at about 35% opacity). No bloom.
- **Scene:** an XY grid at Z = 0 that adapts to zoom (minor/major lines, for example 1/10 mm or 10/50 mm). Add an axis triad (X red, Y green, Z blue, labelled) and a clickable view cube. The scene root is rotated so CAD +Z is up.
- **Camera never jumps.** Keep the camera across snapshots. Auto-fit only on the first model of a session, or when the user presses F. Save the camera per project in localStorage.
- **When a new snapshot arrives:** swap the geometry in place. Outline parts whose `changed` is true in the accent colour, fading over about 1.2 s. Draw `stale` parts at 40% opacity with a dashed outline. With `prefers-reduced-motion`, skip the fade and show a static outline for 2 s.
- **Tools** (each with a tooltip and a shortcut):
  - Fit: `F`
  - Standard views, front/back/left/right/top/bottom/iso: `1`–`7`
  - Perspective or orthographic: `O`
  - Edges and wireframe: `E` / `W`
  - **Ghost previous snapshot**, translucent grey, to see what changed: `D`
  - **Section plane**, X/Y/Z axis with an offset slider: `X`
  - Grid: `G`
- **Readouts:**
  - Bottom left: the bounding box of the visible parts, W × D × H mm, in the mono font.
  - Hover a part: its name, size and triangle count.
  - Click a part: select it in the Parts tab.
- **Performance:**
  - Cache geometry by part `hash`; blobs are immutable.
  - Load GLBs lazily and prefetch ±3 snapshots around the playhead.
  - Evict with an LRU of about 250 MB of GPU memory and dispose everything you drop.
  - Scrubbing through 40 preloaded snapshots stays at 60 fps on an M1.

## Timeline (the heart of the product)

- **Ticks:** one per snapshot, spaced by index; a toggle switches to spacing by time.
  - Encode status by shape and colour, never colour alone: `ok` is a filled bar, `error` is a hollow red bar with ×, and `geometry_changed: false` is a short grey bar.
  - A small flag above a tick means it has a note. A commit icon means `trigger.kind` is `git`.
- **Hover a tick:** a card showing `#seq`, time, changed files with the diffstat, the note, status and, for git snapshots, the commit subject.
- **Live mode:** while the playhead is on the latest snapshot, the LIVE pill is filled and new snapshots advance the playhead automatically. Once the user scrubs back, LIVE becomes hollow: "Go live · 3 new" (`L`).
- **Playback:** `Space` plays from the playhead. Each snapshot holds for 900 ms × speed, with speeds 0.25× to 4×, and a 250 ms crossfade between snapshots.
  - During playback, show a **caption** over the viewport like a subtitle. Use the note text, or else "edited bracket.py · +12 −3".
  - Error snapshots play with a brief red edge flash and the error as the caption.
- **Keys:** `←`/`→` step one snapshot, `Home`/`End` jump to the first/last.
- **Steps:** when the selected snapshot has `steps`, show a secondary step strip above the timeline ("base plate → holes → fillets"). Scrubbing it shows each intermediate state.
- **Stretch, after everything else works:**
  - Record the playback as WebM (`canvas.captureStream` plus MediaRecorder, with captions burned in).
  - A/B compare: two snapshots side by side with synced cameras.

## Side panel tabs

- **Changes.** Diffs of the selected snapshot against the previous one, one file per section, collapsed when large.
  - Show the `+/−` counts and a unified or split toggle.
  - Use Python syntax highlighting and line numbers.
  - If the snapshot has an error with a `file`/`line`, mark that line and scroll to it.
- **Log.** Monospace and streamed live from `build_log` during a build, with stderr tinted.
  - Stick to the bottom unless the user scrolls up, and offer a copy button.
  - Show the stored log (`/log`) for past snapshots.
- **Parts.** One row per part:
  - colour swatch, name and entry
  - W × D × H mm, volume in cm³ and triangle count
  - a watertight badge, with a warning icon when false, because non-watertight meshes fail 3D printing
  - a changed or stale badge
  - an eye toggle, and isolate (solo) on double-click
- **Notes.** All notes in time order, each linking to its snapshot. This is where the user reads the agent's reasoning, so make it pleasant to read.

## States to design (screenshot each one for the PR)

1. **Empty**, no snapshots yet: the watched globs and the entries, plus "Save a watched file to start, or run `cadwatch demo`".
2. **Building:** a thin indeterminate line at the top edge of the viewport and a timer in the top bar. The UI stays fully usable.
3. **Build failed:** keep the last good model (stale parts dimmed) and show a banner over the viewport, "Build failed · NameError: name 'hole_d' is not defined · bracket.py:42", with "View log" and "View diff".
4. **Disconnected:** "Reconnecting…" with backoff (1, 2, 5, 10 s). On reconnect, resync as `CONTRACT.md` says, with no duplicate ticks.
5. **Read-only replay** (`read_only: true`): no rebuild control. Show git commit subjects as the captions.
6. **Live, with a new snapshot arriving** while the user is scrubbed back in history.

## Visual direction

- Think of a precision instrument or a drafting table, not a SaaS dashboard.
- **Dark theme by default:** graphite background (about `#0f1113`), a slightly lighter viewport, hairline borders and no heavy shadows. Provide a light theme too, and follow the system setting.
- **One accent colour** for "live" and "changed", for example signal amber. Status colours must be colour-blind safe and always paired with a shape or icon.
- Show numbers, dimensions, sequence numbers and code in the mono font with tabular figures.
- Use dense but calm spacing on a 4 px grid. Motion is short (120–250 ms) and purposeful only.
- **Don't:** purple gradients, glassmorphism, emoji as icons, hero text, cards inside cards, spinners where a progress line works, or layout shift when data arrives.

## Accessibility

- Everything works by keyboard, with visible focus rings and a `?` overlay listing the shortcuts.
- The timeline is a `role="slider"` with `aria-valuetext` such as "Build 12 of 40, 14:02, ok, note: Adding M3 holes".
- Announce new snapshots and build failures politely through an `aria-live` region.
- Contrast meets WCAG AA in both themes. Respect `prefers-reduced-motion`.

## Mock backend (so you can work before the real one exists)

- Put a mock in `web/src/mock/` that implements the contract's API and event stream in the browser. Turn it on with `VITE_MOCK=1` or `?mock=1`.
- Generate its geometry procedurally with three.js and `GLTFExporter`: about 15 snapshots of a bracket gaining features (plate, then holes, ribs, fillets).
- Include one error snapshot, one geometry-unchanged refactor, steps on a few snapshots, notes, realistic Python diffs, and a live mode that emits a new snapshot every few seconds.
- Once the backend's `fixtures/` folder exists on `main`, add a mode that replays it (`?fixtures=1`). Keep the procedural mock for tests.

## Tests and done criteria

- Vitest covers:
  - the timeline state machine: live, scrubbed, playing, new arrival while scrubbed
  - SSE reconnect and resync without duplicates
  - the geometry cache LRU and disposal
  - diff parsing and rendering
  - a `seq`-ordering guard
- `npm run build` succeeds with no type errors and stays under the bundle budget.
- Run `npm run dev` in mock mode and check every state above by eye. Then check against the real backend (`cadwatch demo`) if it exists on `main` by then.
- `web/README.md` covers how to run it, the mock, the shortcuts and your design decisions.
- Open the PR as described in "Scope and rules", with the screenshots.
