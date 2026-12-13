"""The built-in demo: a scripted "agent" builds a NEMA 17 motor bracket in a dozen saves.

Before each save the agent posts a note saying what it is about to change and why. On the way it
makes one mistake that the next save fixes, and does one refactor that leaves the geometry alone.
The scripts model with cadwatch.demokit, so the demo needs nothing beyond cadwatch's own
dependencies; when build123d is installed, the live demo tells the same story in build123d.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import diffing, server
from .config import load_config
from .engine import Engine
from .store import Store

ENTRY = "parts/bracket.py"
PAUSE_S = 2.0  # between saves, at speed 1
BUILD_WAIT_S = 120.0  # longest wait for one build: then the live demo goes on, an export fails
ERROR_VERSION = 4  # the version with the deliberate NameError, counting from 1
START = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)  # when an exported recording begins
PUBLIC_ROOT = "/home/user/cadwatch-demo"  # stands in for the temporary project in exports
# every file an export writes under api/, so a replaced api/ directory holds nothing else
EXPORTED = re.compile(
    r"session\.json|snapshots\.json|snapshots/\d+(\.json|/diff\.json|/log\.txt)|blobs/[0-9a-f]{64}\.glb"
    r"|(.+/)?(\.DS_Store|Thumbs\.db|desktop\.ini)"  # what a file manager leaves behind
)


def run(
    speed: float = 1.0,
    export: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 7878,
    open_browser: bool = False,
) -> int:
    """`cadwatch demo`. With `export`, run headless as fast as possible and write the fixture
    layout of CONTRACT.md there; otherwise serve the live demo until interrupted. Returns the
    exit status."""
    if export is not None:
        return _export(Path(export))
    if not speed > 0:  # also false for NaN
        print("cadwatch demo: --speed must be greater than 0", file=sys.stderr)
        return 2
    flavour = "build123d" if importlib.util.find_spec("build123d") else "trimesh"
    scripts = BUILD123D if flavour == "build123d" else TRIMESH
    root = _project(scripts[0])
    try:
        engine = Engine(load_config(root), Store(root / ".cadwatch"), file_trigger="demo")
        engine.add_note(NOTES[0], "agent")
        print(
            f"cadwatch demo: an agent builds a motor bracket in {len(NOTES)} saves ({flavour})",
            file=sys.stderr,
        )
        asyncio.run(
            server.serve(
                engine,
                host,
                port,
                watch=True,
                open_browser=open_browser,
                extra=lambda engine: _play(engine, scripts, speed),
            )
        )
    except KeyboardInterrupt:
        pass
    except OSError as e:  # the port is taken, say
        print(f"cadwatch demo: {e}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return 0


async def _play(engine: Engine, scripts: list[str], speed: float) -> None:
    """The scripted agent: waits for the initial build, then posts a note and saves each version."""
    _progress(0)
    await _built(engine, 0)
    for i in range(1, len(scripts)):
        await asyncio.sleep(PAUSE_S / speed)
        seq = engine.store.latest_seq
        engine.add_note(NOTES[i], "agent")
        _save(engine.config.root / ENTRY, scripts[i])
        _progress(i)
        await _built(engine, seq)
    print("cadwatch demo: the agent is done; press Ctrl-C to stop the server", file=sys.stderr)


async def _built(engine: Engine, seq: int) -> None:
    """Wait until a snapshot after `seq` exists, or give up after BUILD_WAIT_S."""
    deadline = time.monotonic() + BUILD_WAIT_S
    while engine.store.latest_seq <= seq:
        if time.monotonic() > deadline:
            print(f"cadwatch demo: no build after {BUILD_WAIT_S:g} s, going on", file=sys.stderr)
            return
        await asyncio.sleep(0.05)


def _progress(i: int) -> None:
    print(f"cadwatch demo [{i + 1}/{len(NOTES)}] {NOTES[i]}", file=sys.stderr)


def _project(script: str) -> Path:
    """A temporary project: cadwatch.toml and the first version of parts/bracket.py."""
    root = Path(tempfile.mkdtemp(prefix="cadwatch-demo-"))
    command = json.dumps([sys.executable, "{entry}"], ensure_ascii=False)  # JSON here is TOML too
    (root / "cadwatch.toml").write_text(
        '[project]\nname = "cadwatch-demo"\n\n'
        '[watch]\npaths = ["parts/**/*.py"]\ndebounce_ms = 100\n\n'
        f'[build]\nentries = ["parts/*.py"]\ncommand = {command}\n',
        encoding="utf-8",
    )
    (root / "parts").mkdir()
    (root / ENTRY).write_text(script, encoding="utf-8")
    return root


def _save(path: Path, text: str) -> None:
    """Save the way an editor does: write a temp file beside the old one, then rename it over."""
    temp = path.with_name(path.name + ".tmp")  # not a .py file, so never watched
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _export(out: Path) -> int:
    """Record the demo headless and write it to `out` in the fixture layout of CONTRACT.md."""
    api = out / "api"
    if api.exists() and (
        api.is_symlink()
        or not api.is_dir()
        or not all(
            EXPORTED.fullmatch(p.relative_to(api).as_posix())
            for p in api.rglob("*")
            if not p.is_dir()
        )
    ):
        print(
            f"cadwatch demo: {api} is not a cadwatch fixture export; not replacing it",
            file=sys.stderr,
        )
        return 1
    root = _project(TRIMESH[0])  # always trimesh, so the fixtures come out the same anywhere
    try:
        texts, blobs = asyncio.run(_record(root))
    finally:
        shutil.rmtree(root, ignore_errors=True)

    # The fixtures are public: no path may say where they were made, written plainly or escaped
    # in JSON (backslashes, quotes). The resolved root goes first, as macOS's /private/var/...
    # contains the unresolved /var/... .
    def forms(*paths: str) -> list[str]:
        both = {f for p in paths for f in (p, json.dumps(p, ensure_ascii=False)[1:-1])}
        return sorted(both, key=len, reverse=True)

    local = forms(str(root), str(root.resolve()))
    home, temp = str(Path.home()), tempfile.gettempdir()
    forbidden = local + forms(temp, str(Path(temp).resolve()), *([home] if len(home) > 1 else []))
    for name, text in texts.items():
        for path in local:
            text = text.replace(path, PUBLIC_ROOT)
        if any(path in text.replace(PUBLIC_ROOT, "") for path in forbidden):
            raise RuntimeError(f"{name} would reveal a local path; nothing was written")
        texts[name] = text

    out.mkdir(parents=True, exist_ok=True)
    if api.exists():  # a previous export (checked above); nothing else in `out` is touched
        shutil.rmtree(api)
    (out / "events.jsonl").unlink(missing_ok=True)
    files = {**{name: text.encode("utf-8") for name, text in texts.items()}, **blobs}
    for name, data in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
    print(f"cadwatch demo: wrote {len(files)} fixture files to {out}")
    return 0


async def _record(root: Path) -> tuple[dict[str, str], dict[str, bytes]]:
    """Build every version through an engine and return the fixture files: texts and GLB blobs."""
    # The recording's clock: each version starts PAUSE_S after the one before, as in the live
    # demo, and runs in real time from there. It never goes back, even when a build overruns.
    step_start, mark, last = START, time.monotonic(), START

    def clock() -> datetime:
        nonlocal last
        last = max(last, step_start + timedelta(seconds=time.monotonic() - mark))
        return last

    events: list[str] = []
    times: list[datetime] = []

    def record(event_id: int, name: str, data: dict) -> None:
        times.append(clock())
        t_ms = round((times[-1] - times[0]) / timedelta(milliseconds=1))
        line = {"t_ms": t_ms, "id": event_id, "event": name, "data": data}
        events.append(json.dumps(line, ensure_ascii=False))  # raw text, so the path check sees it

    store = Store(root / ".cadwatch")
    engine = Engine(load_config(root), store, file_trigger="demo", now=clock)
    engine.bus.listeners.append(record)
    record(engine.bus.next_id(), "hello", engine.session())
    worker = asyncio.create_task(engine.run())
    try:
        for i, (note, script) in enumerate(zip(NOTES, TRIMESH, strict=True)):
            step_start = max(last, START + i * timedelta(seconds=PAUSE_S))
            mark = time.monotonic()
            engine.add_note(note, "agent")
            if i == 0:
                engine.start()
            else:
                _save(root / ENTRY, script)
                engine.files_changed([ENTRY])
            await asyncio.wait_for(engine.wait_idle(), BUILD_WAIT_S)
            if store.latest_seq != i + 1:  # the engine logs a crashed build and carries on
                raise RuntimeError(f"demo version {i + 1} did not produce a snapshot")
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker
    failed = [s for s in store.summaries() if s["status"] == "error"]
    if [s["seq"] for s in failed] != [ERROR_VERSION]:
        problems = [f"{s['seq']}: {s['error_summary']}" for s in failed]
        raise RuntimeError(f"the demo did not build as scripted; failed builds: {problems}")

    def dump(value) -> str:
        return json.dumps(value, indent=2, ensure_ascii=False) + "\n"

    texts = {
        "api/session.json": dump(engine.session()),
        "api/snapshots.json": dump(
            {"snapshots": store.summaries(), "latest_seq": store.latest_seq}
        ),
        "events.jsonl": "".join(line + "\n" for line in events),
    }
    glbs = set()
    for seq in range(1, store.latest_seq + 1):
        snapshot = store.snapshot(seq)
        texts[f"api/snapshots/{seq}.json"] = dump(snapshot)
        texts[f"api/snapshots/{seq}/diff.json"] = dump(diffing.snapshot_diff(store, seq))
        texts[f"api/snapshots/{seq}/log.txt"] = store.log(seq)
        steps = [part for step in snapshot["steps"] for part in step["parts"]]
        glbs.update(part["hash"] for part in snapshot["parts"] + steps)
    return texts, {f"api/blobs/{h}.glb": store.read_blob(h, "glb") for h in sorted(glbs)}


# What the agent says before each version: what it is about to change, and why.
NOTES = [
    (
        "Starting a motor bracket that holds a NEMA 17 stepper on 2020 extrusion. First, the "
        "80 x 60 x 5 mm base plate that everything else sits on."
    ),
    "Adding four M4 clearance holes 8 mm in from each corner so the bracket can be bolted down.",
    (
        "Cutting a 24 x 8 mm slot in the middle of the plate so the motor cable can pass through "
        "it, clear of the belt."
    ),
    (
        "Opening the corner holes up to 5.5 mm for M5 bolts: the frame is 2020 extrusion, and its "
        "T-nuts are M5."
    ),
    (
        "That build failed with a NameError: I used hole_d without defining it. Adding "
        "hole_d = 5.5 next to the other dimensions."
    ),
    (
        "Adding the 50 x 48 mm upright wall that the motor bolts to, and recording each stage with "
        "step() so the viewer shows the build order."
    ),
    (
        "Bracing the wall with two 4 mm ribs: belt tension pulls the motor forward, and a 48 mm "
        "wall on its own would flex."
    ),
    (
        "Refactor only: moving the remaining numbers into named dimensions and a four_holes() "
        "helper. The geometry should not change at all."
    ),
    (
        "Cutting the NEMA 17 face into the wall: a 22 mm bore for the motor's centring boss and "
        "four 3.2 mm holes on its 31 mm bolt square."
    ),
    (
        "Adding a dummy NEMA 17 as a separate grey part, to check that its body clears the plate "
        "and its shaft clears the ribs."
    ),
    (
        "Raising the motor axis from 25 to 31 mm so the belt lines up with the idler at the other "
        "end. The wall grows to 54 mm to keep the bolt square on it."
    ),
    (
        "Final touches: opening the bore to 22.5 mm and the motor holes to 3.4 mm so the motor "
        "drops in without force, and thickening the ribs to 5 mm."
    ),
]

# parts/bracket.py, version by version, modelled with cadwatch.demokit.
TRIMESH = [
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import plate

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = plate(length, width, thickness)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import hole, plate

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M4 clearance holes, 8 mm in from each corner
        hole(8, 8, 4.5),
        hole(length - 8, 8, 4.5),
        hole(8, width - 8, 4.5),
        hole(length - 8, width - 8, 4.5),
    ],
)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import hole, plate, slot

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M4 clearance holes, 8 mm in from each corner
        hole(8, 8, 4.5),
        hole(length - 8, 8, 4.5),
        hole(8, width - 8, 4.5),
        hole(length - 8, width - 8, 4.5),
        # cable slot for the motor lead
        slot(length / 2, width / 2, 24, 8),
    ],
)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import hole, plate, slot

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M5 clearance holes, 8 mm in from each corner
        hole(8, 8, hole_d),
        hole(length - 8, 8, hole_d),
        hole(8, width - 8, hole_d),
        hole(length - 8, width - 8, hole_d),
        # cable slot for the motor lead
        slot(length / 2, width / 2, 24, 8),
    ],
)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import hole, plate, slot

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M5 clearance holes, 8 mm in from each corner
        hole(8, 8, hole_d),
        hole(length - 8, 8, hole_d),
        hole(8, width - 8, hole_d),
        hole(length - 8, width - 8, hole_d),
        # cable slot for the motor lead
        slot(length / 2, width / 2, 24, 8),
    ],
)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import combine, hole, place, plate, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M5 clearance holes, 8 mm in from each corner
        hole(8, 8, hole_d),
        hole(length - 8, 8, hole_d),
        hole(8, width - 8, hole_d),
        hole(length - 8, width - 8, hole_d),
        # cable slot for the motor lead
        slot(length / 2, width / 2, 24, 8),
    ],
)
# modelled flat like the plate, then stood up on it
wall = place(upright(plate(wall_width, wall_height, wall_thickness)), wall_x, wall_y, thickness)
bracket = combine(base, wall)

step("base plate", blank)
step("mounting holes", base)
step("upright", bracket)
show(bracket, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import combine, gusset, hole, place, plate, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30

blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        # M5 clearance holes, 8 mm in from each corner
        hole(8, 8, hole_d),
        hole(length - 8, 8, hole_d),
        hole(8, width - 8, hole_d),
        hole(length - 8, width - 8, hole_d),
        # cable slot for the motor lead
        slot(length / 2, width / 2, 24, 8),
    ],
)
# modelled flat like the plate, then stood up on it
wall = place(upright(plate(wall_width, wall_height, wall_thickness)), wall_x, wall_y, thickness)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, wall_x + 1, wall_y - rib_depth, thickness),
    place(rib, wall_x + wall_width - 1 - rib_thickness, wall_y - rib_depth, thickness),
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
""",
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import combine, gusset, hole, place, plate, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1


def four_holes(x, y, x_pitch, y_pitch, diameter):
    """Four holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        hole(x + dx * x_pitch / 2, y + dy * y_pitch / 2, diameter)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        *four_holes(
            length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d
        ),
        slot(length / 2, width / 2, slot_length, slot_width),
    ],
)
# modelled flat like the plate, then stood up on it
wall = place(upright(plate(wall_width, wall_height, wall_thickness)), wall_x, wall_y, thickness)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, x, wall_y - rib_depth, thickness)
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import combine, gusset, hole, place, plate, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 25  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1


def four_holes(x, y, x_pitch, y_pitch, diameter):
    """Four holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        hole(x + dx * x_pitch / 2, y + dy * y_pitch / 2, diameter)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        *four_holes(
            length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d
        ),
        slot(length / 2, width / 2, slot_length, slot_width),
    ],
)
wall_holes = [
    hole(wall_width / 2, motor_z, bore_d),
    *four_holes(wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d),
]
# modelled flat like the plate, then stood up on it
wall = place(
    upright(plate(wall_width, wall_height, wall_thickness, cutouts=wall_holes)),
    wall_x,
    wall_y,
    thickness,
)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, x, wall_y - rib_depth, thickness)
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import box, combine, gusset, hole, place, plate, rod, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 25  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter):
    """Four holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        hole(x + dx * x_pitch / 2, y + dy * y_pitch / 2, diameter)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        *four_holes(
            length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d
        ),
        slot(length / 2, width / 2, slot_length, slot_width),
    ],
)
wall_holes = [
    hole(wall_width / 2, motor_z, bore_d),
    *four_holes(wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d),
]
# modelled flat like the plate, then stood up on it
wall = place(
    upright(plate(wall_width, wall_height, wall_thickness, cutouts=wall_holes)),
    wall_x,
    wall_y,
    thickness,
)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, x, wall_y - rib_depth, thickness)
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
body = box(motor_size, motor_length, motor_size)
motor = combine(
    place(body, axis_x - motor_size / 2, motor_y, axis_z - motor_size / 2),
    place(rod(boss_d, 2), axis_x, motor_y - 2, axis_z),
    place(rod(shaft_d, shaft_length), axis_x, motor_y - 2 - shaft_length, axis_z),
)
show(motor, name="motor", color="#5b6270")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import box, combine, gusset, hole, place, plate, rod, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 54
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 31  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter):
    """Four holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        hole(x + dx * x_pitch / 2, y + dy * y_pitch / 2, diameter)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        *four_holes(
            length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d
        ),
        slot(length / 2, width / 2, slot_length, slot_width),
    ],
)
wall_holes = [
    hole(wall_width / 2, motor_z, bore_d),
    *four_holes(wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d),
]
# modelled flat like the plate, then stood up on it
wall = place(
    upright(plate(wall_width, wall_height, wall_thickness, cutouts=wall_holes)),
    wall_x,
    wall_y,
    thickness,
)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, x, wall_y - rib_depth, thickness)
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
body = box(motor_size, motor_length, motor_size)
motor = combine(
    place(body, axis_x - motor_size / 2, motor_y, axis_z - motor_size / 2),
    place(rod(boss_d, 2), axis_x, motor_y - 2, axis_z),
    place(rod(shaft_d, shaft_length), axis_x, motor_y - 2 - shaft_length, axis_z),
)
show(motor, name="motor", color="#5b6270")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from cadwatch.demokit import box, combine, gusset, hole, place, plate, rod, slot, upright

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 54
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 31  # motor axis, above the plate
bore_d = 22.5
motor_hole_d = 3.4
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 5
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter):
    """Four holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        hole(x + dx * x_pitch / 2, y + dy * y_pitch / 2, diameter)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = plate(length, width, thickness)
base = plate(
    length,
    width,
    thickness,
    cutouts=[
        *four_holes(
            length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d
        ),
        slot(length / 2, width / 2, slot_length, slot_width),
    ],
)
wall_holes = [
    hole(wall_width / 2, motor_z, bore_d),
    *four_holes(wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d),
]
# modelled flat like the plate, then stood up on it
wall = place(
    upright(plate(wall_width, wall_height, wall_thickness, cutouts=wall_holes)),
    wall_x,
    wall_y,
    thickness,
)
rib = gusset(rib_thickness, rib_depth, rib_height)
ribs = [
    place(rib, x, wall_y - rib_depth, thickness)
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = combine(base, wall, *ribs)

step("base plate", blank)
step("mounting holes", base)
step("upright", combine(base, wall))
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
body = box(motor_size, motor_length, motor_size)
motor = combine(
    place(body, axis_x - motor_size / 2, motor_y, axis_z - motor_size / 2),
    place(rod(boss_d, 2), axis_x, motor_y - 2, axis_z),
    place(rod(shaft_d, shaft_length), axis_x, motor_y - 2 - shaft_length, axis_z),
)
show(motor, name="motor", color="#5b6270")
''',
]

# The same versions in build123d, for the live demo when build123d is installed.
BUILD123D = [
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = Box(length, width, thickness, align=Align.MIN)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Pos

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = Box(length, width, thickness, align=Align.MIN)
# M4 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(4.5 / 2, 3 * thickness)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Pos, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = Box(length, width, thickness, align=Align.MIN)
# M4 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(4.5 / 2, 3 * thickness)
# cable slot for the motor lead
base -= extrude(Pos(length / 2, width / 2, -thickness) * SlotOverall(24, 8), 3 * thickness)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Pos, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5

base = Box(length, width, thickness, align=Align.MIN)
# M5 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(hole_d / 2, 3 * thickness)
# cable slot for the motor lead
base -= extrude(Pos(length / 2, width / 2, -thickness) * SlotOverall(24, 8), 3 * thickness)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Pos, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

base = Box(length, width, thickness, align=Align.MIN)
# M5 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(hole_d / 2, 3 * thickness)
# cable slot for the motor lead
base -= extrude(Pos(length / 2, width / 2, -thickness) * SlotOverall(24, 8), 3 * thickness)

show(base, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

blank = Box(length, width, thickness, align=Align.MIN)
base = blank
# M5 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(hole_d / 2, 3 * thickness)
# cable slot for the motor lead
base -= extrude(Pos(length / 2, width / 2, -thickness) * SlotOverall(24, 8), 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
bracket = base + wall

step("base plate", blank)
step("mounting holes", base)
step("upright", bracket)
show(bracket, name="bracket", color="#d9a441")
""",
    """\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30

blank = Box(length, width, thickness, align=Align.MIN)
base = blank
# M5 clearance holes, 8 mm in from each corner
for x, y in [(8, 8), (length - 8, 8), (8, width - 8), (length - 8, width - 8)]:
    base -= Pos(x, y) * Cylinder(hole_d / 2, 3 * thickness)
# cable slot for the motor lead
base -= extrude(Pos(length / 2, width / 2, -thickness) * SlotOverall(24, 8), 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(wall_x + 1, wall_y - rib_depth, thickness) * rib,
    Pos(wall_x + wall_width - 1 - rib_thickness, wall_y - rib_depth, thickness) * rib,
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
""",
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1


def four_holes(x, y, x_pitch, y_pitch, diameter, depth):
    """Cutters for four through holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        Pos(x + dx * x_pitch / 2, y + dy * y_pitch / 2) * Cylinder(diameter / 2, depth)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = Box(length, width, thickness, align=Align.MIN)
base = blank
for cutter in four_holes(
    length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d, 3 * thickness
):
    base -= cutter
slot_shape = Pos(length / 2, width / 2, -thickness) * SlotOverall(slot_length, slot_width)
base -= extrude(slot_shape, 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(x, wall_y - rib_depth, thickness) * rib
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 25  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1


def four_holes(x, y, x_pitch, y_pitch, diameter, depth):
    """Cutters for four through holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        Pos(x + dx * x_pitch / 2, y + dy * y_pitch / 2) * Cylinder(diameter / 2, depth)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = Box(length, width, thickness, align=Align.MIN)
base = blank
for cutter in four_holes(
    length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d, 3 * thickness
):
    base -= cutter
slot_shape = Pos(length / 2, width / 2, -thickness) * SlotOverall(slot_length, slot_width)
base -= extrude(slot_shape, 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall -= Pos(wall_width / 2, motor_z) * Cylinder(bore_d / 2, 3 * wall_thickness)
for cutter in four_holes(
    wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d, 3 * wall_thickness
):
    wall -= cutter
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(x, wall_y - rib_depth, thickness) * rib
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 48
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 25  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter, depth):
    """Cutters for four through holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        Pos(x + dx * x_pitch / 2, y + dy * y_pitch / 2) * Cylinder(diameter / 2, depth)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = Box(length, width, thickness, align=Align.MIN)
base = blank
for cutter in four_holes(
    length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d, 3 * thickness
):
    base -= cutter
slot_shape = Pos(length / 2, width / 2, -thickness) * SlotOverall(slot_length, slot_width)
base -= extrude(slot_shape, 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall -= Pos(wall_width / 2, motor_z) * Cylinder(bore_d / 2, 3 * wall_thickness)
for cutter in four_holes(
    wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d, 3 * wall_thickness
):
    wall -= cutter
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(x, wall_y - rib_depth, thickness) * rib
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
along_y = Rot(90, 0, 0)  # turns a cylinder's axis from Z to Y
body = Box(motor_size, motor_length, motor_size, align=(Align.CENTER, Align.MIN, Align.CENTER))
boss = Pos(axis_x, motor_y - 1, axis_z) * along_y * Cylinder(boss_d / 2, 2)
shaft_y = motor_y - 2 - shaft_length / 2  # centre of the shaft
shaft = Pos(axis_x, shaft_y, axis_z) * along_y * Cylinder(shaft_d / 2, shaft_length)
motor = Pos(axis_x, motor_y, axis_z) * body + boss + shaft
show(motor, name="motor", color="#5b6270")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 54
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 31  # motor axis, above the plate
bore_d = 22
motor_hole_d = 3.2
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 4
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter, depth):
    """Cutters for four through holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        Pos(x + dx * x_pitch / 2, y + dy * y_pitch / 2) * Cylinder(diameter / 2, depth)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = Box(length, width, thickness, align=Align.MIN)
base = blank
for cutter in four_holes(
    length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d, 3 * thickness
):
    base -= cutter
slot_shape = Pos(length / 2, width / 2, -thickness) * SlotOverall(slot_length, slot_width)
base -= extrude(slot_shape, 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall -= Pos(wall_width / 2, motor_z) * Cylinder(bore_d / 2, 3 * wall_thickness)
for cutter in four_holes(
    wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d, 3 * wall_thickness
):
    wall -= cutter
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(x, wall_y - rib_depth, thickness) * rib
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
along_y = Rot(90, 0, 0)  # turns a cylinder's axis from Z to Y
body = Box(motor_size, motor_length, motor_size, align=(Align.CENTER, Align.MIN, Align.CENTER))
boss = Pos(axis_x, motor_y - 1, axis_z) * along_y * Cylinder(boss_d / 2, 2)
shaft_y = motor_y - 2 - shaft_length / 2  # centre of the shaft
shaft = Pos(axis_x, shaft_y, axis_z) * along_y * Cylinder(shaft_d / 2, shaft_length)
motor = Pos(axis_x, motor_y, axis_z) * body + boss + shaft
show(motor, name="motor", color="#5b6270")
''',
    '''\
# Motor bracket: holds a NEMA 17 stepper motor on 2020 aluminium extrusion.
from build123d import Align, Box, Cylinder, Plane, Polygon, Pos, Rot, SlotOverall, extrude

try:
    from cadwatch_capture import show, step
except ImportError:  # running without cadwatch
    show = step = lambda *a, **k: None

# Base plate, in mm
length = 80
width = 60
thickness = 5
hole_d = 5.5  # M5 clearance: 2020 extrusion takes M5 T-nuts
hole_inset = 8  # from each edge
slot_length = 24  # cable slot for the motor lead
slot_width = 8

# Upright wall the motor bolts to, 1 mm in from the back edge
wall_width = 50
wall_height = 54
wall_thickness = 5
wall_x = (length - wall_width) / 2
wall_y = width - 1 - wall_thickness

# NEMA 17 face on the wall: a bore for the centring boss, M3 holes on a 31 mm square
motor_z = 31  # motor axis, above the plate
bore_d = 22.5
motor_hole_d = 3.4
motor_hole_pitch = 31

# Ribs bracing the wall, 1 mm in from its ends
rib_thickness = 5
rib_depth = 20
rib_height = 30
rib_inset = 1

# Dummy NEMA 17 to check clearances, flat against the back of the wall
motor_size = 42
motor_length = 40
boss_d = 22
shaft_d = 5
shaft_length = 24


def four_holes(x, y, x_pitch, y_pitch, diameter, depth):
    """Cutters for four through holes on an x_pitch by y_pitch rectangle centred at (x, y)."""
    return [
        Pos(x + dx * x_pitch / 2, y + dy * y_pitch / 2) * Cylinder(diameter / 2, depth)
        for dy in (-1, 1)
        for dx in (-1, 1)
    ]


blank = Box(length, width, thickness, align=Align.MIN)
base = blank
for cutter in four_holes(
    length / 2, width / 2, length - 2 * hole_inset, width - 2 * hole_inset, hole_d, 3 * thickness
):
    base -= cutter
slot_shape = Pos(length / 2, width / 2, -thickness) * SlotOverall(slot_length, slot_width)
base -= extrude(slot_shape, 3 * thickness)
# modelled flat like the plate, then stood up on it
wall = Box(wall_width, wall_height, wall_thickness, align=Align.MIN)
wall -= Pos(wall_width / 2, motor_z) * Cylinder(bore_d / 2, 3 * wall_thickness)
for cutter in four_holes(
    wall_width / 2, motor_z, motor_hole_pitch, motor_hole_pitch, motor_hole_d, 3 * wall_thickness
):
    wall -= cutter
wall = Pos(wall_x, wall_y + wall_thickness, thickness) * Rot(90, 0, 0) * wall
# a right-angled triangle on the YZ plane, extruded along X
rib_shape = Plane.YZ * Polygon((0, 0), (rib_depth, 0), (rib_depth, rib_height), align=None)
rib = extrude(rib_shape, rib_thickness)
ribs = [
    Pos(x, wall_y - rib_depth, thickness) * rib
    for x in (wall_x + rib_inset, wall_x + wall_width - rib_inset - rib_thickness)
]
bracket = base + wall + ribs[0] + ribs[1]

step("base plate", blank)
step("mounting holes", base)
step("upright", base + wall)
step("ribs", bracket)
show(bracket, name="bracket", color="#d9a441")

axis_x, axis_z = length / 2, thickness + motor_z
motor_y = wall_y + wall_thickness
along_y = Rot(90, 0, 0)  # turns a cylinder's axis from Z to Y
body = Box(motor_size, motor_length, motor_size, align=(Align.CENTER, Align.MIN, Align.CENTER))
boss = Pos(axis_x, motor_y - 1, axis_z) * along_y * Cylinder(boss_d / 2, 2)
shaft_y = motor_y - 2 - shaft_length / 2  # centre of the shaft
shaft = Pos(axis_x, shaft_y, axis_z) * along_y * Cylinder(shaft_d / 2, shaft_length)
motor = Pos(axis_x, motor_y, axis_z) * body + boss + shaft
show(motor, name="motor", color="#5b6270")
''',
]
