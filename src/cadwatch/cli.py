"""The cadwatch command line (argparse). See prompts/backend-fable.md, "CLI".

Only the standard library and cadwatch.config are imported at the top, so `--help`, `init`,
`note` and `agent-snippet` start fast; serve, demo and replay-git import the heavy modules
(trimesh, numpy, starlette, uvicorn) when they run.
"""

from __future__ import annotations

import argparse
import ast
import glob
import http.client
import ipaddress
import json
import os
import posixpath
import re
import shutil
import sys
import textwrap
import urllib.error
import urllib.request
import warnings
from pathlib import Path

from . import __version__
from .config import ALWAYS_IGNORE, CONFIG_FILE, ConfigError, load_config

SERVER_FILE = "server.json"  # = server.SERVER_FILE, which can't be imported without starlette
STORE_DIR = ".cadwatch"
REPLAY_DIR = ".cadwatch-replay"
MAX_NOTE = 2000
SKIP_DIRS = {"node_modules", "__pycache__", "build", "dist", "venv", "env", "site-packages"}
# a script: imports build123d, CadQuery or the capture shim (or such a script, see _init)
CAD_IMPORT = re.compile(
    r"^[ \t]*(?:import|from)[ \t]+(?:build123d|cadquery|cadwatch_capture)\b", re.MULTILINE
)
# only for init's "call show()" hint: a text search, so a show( in a comment counts too
CAPTURES = re.compile(r"\b(?:show|step)\(|\bcadwatch_capture\b")  # \b: not export_step(
# never an entry
NOT_ENTRY = re.compile(r"(?:^|/)(?:__init__|conftest|test_[^/]*|[^/]*_test)\.py$")
# shortcut: one use<>/include<> per line, resolved next to the including file only (not
# OPENSCADPATH or library directories); widen if vendored libraries come out as entries
SCAD_USE = re.compile(r"^[ \t]*(?:use|include)[ \t]*<([^>\n]+)>", re.MULTILINE)

TEMPLATE = """\
# cadwatch configuration, written by `cadwatch init`.
# Paths and globs are relative to this directory and use "/" on every OS.

[project]
name = {name}

[watch]
# Saving any of these files triggers a build. A changed entry rebuilds itself; any other
# watched file (a shared module) rebuilds every entry.
paths = {watch}
# Always ignored as well, with the capture.outputs globs:
{always}
ignore = []
debounce_ms = 400  # wait this long after the last change before building

[build]
# Scripts that produce geometry. Each one runs in its own process, from this directory.
# An item starting with "!" excludes what it matches, as in .gitignore: such a file (a shared
# module) is still watched, and saving it rebuilds every entry.
entries = {entries}
# The command for one entry, never run through a shell: {{entry}} is the entry's path,
# {{stem}} its file name without the extension. For Python scripts, the first item must be
# the interpreter that has build123d or CadQuery installed.
command = {command}
timeout_s = 120
jobs = 2  # entries built in parallel

[capture]
# Files a build writes that become parts too (named by file stem), for tools that don't
# call show(), such as OpenSCAD.
outputs = {outputs}

[store]
max_snapshots = 1000  # the oldest snapshots are deleted beyond this

[server]
# Keep this on 127.0.0.1: anyone who can reach the server can see your models and code.
host = "127.0.0.1"
port = 7878
"""

AGENT_SNIPPET = """\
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
"""


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return the exit status (the console script passes it to sys.exit)."""
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # --help, --version and usage errors
        return e.code if isinstance(e.code, int) else 0
    if not args.command:
        parser.print_help(sys.stderr)
        return 2
    try:
        return args.func(args)
    except (ConfigError, OSError) as e:  # OSError: a taken port, an unwritable directory
        return _fail(str(e))
    except KeyboardInterrupt:
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cadwatch",
        description="Watch code-CAD models being built, live, and replay how they grew.",
    )
    parser.add_argument("--version", action="version", version=f"cadwatch {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def command(name, func, help):
        cmd = sub.add_parser(name, help=help, description=help)
        cmd.set_defaults(func=func)
        return cmd

    cmd = command("init", _init, "write cadwatch.toml for the project in this directory")
    cmd.add_argument("--yes", action="store_true", help="add .cadwatch/ to .gitignore, no prompt")

    cmd = command("serve", _serve, "watch, build and serve the UI")
    cmd.add_argument("--host", help="address to listen on (default: [server].host)")
    cmd.add_argument("--port", type=_PORT, help="port (default: [server].port)")
    cmd.add_argument("--no-watch", action="store_true", help="only serve stored snapshots")
    cmd.add_argument("--store", type=Path, help=f"snapshot store (default: <root>/{STORE_DIR})")
    cmd.add_argument("--open", action="store_true", help="open the UI in a browser")

    cmd = command("note", _note, "attach a note to the next build of the running server")
    cmd.add_argument("text")
    cmd.add_argument("--author", default="agent", help="default: agent")
    cmd.add_argument(
        "--store", type=Path, help=f"the server's --store, if any (default: <root>/{STORE_DIR})"
    )

    cmd = command("demo", _demo, "watch a scripted agent build a bracket")
    cmd.add_argument("--speed", type=_SPEED, default=1.0, help="time scale (default: 1.0)")
    cmd.add_argument("--export-fixtures", type=Path, metavar="DIR", help="write UI fixtures")
    cmd.add_argument("--host", default="127.0.0.1", help="default: 127.0.0.1")
    cmd.add_argument("--port", type=_PORT, default=7878, help="default: 7878")
    cmd.add_argument("--open", action="store_true", help="open the UI in a browser")

    cmd = command("replay-git", _replay, "rebuild the git history into a separate store")
    cmd.add_argument("rev_range", nargs="?", metavar="REV_RANGE", help="such as main~30..main")
    cmd.add_argument("--max", type=_MAX, default=50, help="most commits to build (default: 50)")
    cmd.add_argument("--store", type=Path, help=f"default: <root>/{REPLAY_DIR}")

    command("agent-snippet", _agent_snippet, "print instructions for AGENTS.md or CLAUDE.md")
    return parser


def _checked(cast, ok, what: str):
    """An argparse type: cast, then check, with a message naming the expected value."""

    def convert(text: str):
        try:
            value = cast(text)
        except ValueError:
            value = None
        if value is None or not ok(value):
            raise argparse.ArgumentTypeError(f"must be {what}, not {text!r}")
        return value

    return convert


_PORT = _checked(int, lambda v: 1 <= v <= 65535, "an integer from 1 to 65535")
_SPEED = _checked(float, lambda v: v > 0, "a number greater than 0")  # nan > 0 is False
_MAX = _checked(int, lambda v: v >= 1, "an integer of at least 1")


def _fail(message: str) -> int:
    print(f"cadwatch: {message}", file=sys.stderr)
    return 1


def _printable(text: str) -> str:
    """text with control characters, such as terminal escape sequences, replaced by "?"."""
    return "".join(c if c.isprintable() else "?" for c in text)


def find_root() -> Path:
    """The nearest directory, from the current one upwards, holding cadwatch.toml; else the cwd.

    On POSIX a parent's cadwatch.toml counts only when you own it, so one that someone else put in
    a shared directory such as /tmp never has its command run as you (like git's safe.directory).
    """
    cwd = Path.cwd().resolve()
    for d in (cwd, *cwd.parents):
        config = d / CONFIG_FILE
        if config.is_file() and (
            d == cwd or os.name != "posix" or config.stat().st_uid == os.getuid()
        ):
            return d
    return cwd


# ---- init -------------------------------------------------------------------------------------


def _init(args) -> int:
    root = Path.cwd().resolve()
    path = root / CONFIG_FILE
    if path.exists():
        return _fail(_printable(f"{path} already exists; not overwriting it"))

    files = _scan(root)
    scripts = {f for f, text in files.items() if f.endswith(".py") and CAD_IMPORT.search(text)}
    scad = [f for f in files if f.endswith(".scad")]
    outputs: list[str] = []
    hints = []
    if scripts:
        found, ext = "build123d/CadQuery script(s)", "py"
        # tests and the like import parts to check them, so they make nothing a shared module
        uses = {f: deps for f, deps in _imports(files).items() if not NOT_ENTRY.search(f)}
        # a file that gets build123d only through a helper beside it ("from common import *") is
        # a script; a tool elsewhere that imports a part is not, or the part would become its module
        while more := {
            f
            for f, deps in uses.items()
            if f not in scripts
            and any(posixpath.dirname(d) == posixpath.dirname(f) for d in deps & scripts)
        }:
            scripts |= more
        sources = sorted(scripts)
        if not any(CAPTURES.search(files[f]) for f in sources):
            hints.append(
                "None of these scripts calls show() or step() yet: add show(part) to each script "
                "that makes a part, or its builds find no geometry (see `cadwatch agent-snippet`)."
            )
        command = [_python(), "{entry}"]
    elif scad:
        found, ext, sources = "OpenSCAD file(s)", "scad", scad
        # OpenSCAD looks for use<>/include<> paths next to the including file first
        uses = {
            f: {
                posixpath.normpath(posixpath.join(posixpath.dirname(f), name))
                for name in SCAD_USE.findall(files[f])
            }
            for f in scad
        }
        command = ["openscad", "-o", "out/{stem}.stl", "{entry}"]
        outputs = ["out/**/*.stl"]
        (root / "out").mkdir(exist_ok=True)  # openscad does not create the output directory
    else:
        found = ""
        entries, watch = ["parts/*.py"], ["parts/**/*.py"]
        command = [_python(), "{entry}"]
    if found:
        found = f"{len(sources)} {found}"
        # shortcut: one level, so a helper's own helper in another top directory is not watched;
        # follow the imports down if that shows up
        used = {p for f in sources for p in uses.get(f, ()) if p in files}
        eligible = [f for f in sources if not NOT_ENTRY.search(f)] or sources
        # an import cycle leaves no entry: build them all rather than nothing
        chosen = [f for f in eligible if f not in used] or eligible
        dirs = {posixpath.dirname(f) for f in chosen}
        same = [f for f in files if f.endswith("." + ext) and posixpath.dirname(f) in dirs]
        excluded = [f for f in same if f not in chosen]
        if excluded:
            hints.insert(
                0,
                "Shared modules, listed with ! in [build].entries (watched, not built on their "
                f"own; saving one rebuilds every entry): {', '.join(excluded)}",
            )
        entries, watch = _globs(chosen, excluded, [*chosen, *sorted(used)], ext)
    if command[0] in ("python", "python3"):
        hints.append(
            f"No virtualenv or conda environment is active, so [build].command runs "
            f"`{command[0]}`: make it the interpreter that has build123d or CadQuery."
        )

    def toml(value) -> str:
        return json.dumps(value, ensure_ascii=False)  # also a valid TOML string or array

    text = TEMPLATE.format(
        name=toml(root.name),
        watch=toml(watch),
        entries=toml(entries),
        command=toml(command),
        outputs=toml(outputs),
        always=textwrap.fill(
            ", ".join(ALWAYS_IGNORE),
            100,
            initial_indent="# ",
            subsequent_indent="# ",
            break_on_hyphens=False,
        ),
    )
    created = False
    try:
        with path.open("x", encoding="utf-8") as f:  # "x": never replaces an existing file
            created = True
            f.write(text)
        load_config(root)
    except (OSError, ValueError) as e:  # ConfigError and UnicodeEncodeError are ValueErrors
        if created:
            path.unlink(missing_ok=True)
        return _fail(f"could not write a valid {CONFIG_FILE}: {e}")

    if found:
        print(f"Found {found}.")
    else:
        print("Found no build123d, CadQuery or OpenSCAD scripts here, so these are the defaults.")
    print(f"Wrote {CONFIG_FILE}:")
    print(_printable(f"  entries  {', '.join(entries)}"))
    print(_printable(f"  watch    {', '.join(watch)}"))
    print(_printable(f"  command  {' '.join(command)}"))
    for hint in hints:
        print(_printable(hint))
    if not found:
        print(f"Edit [build] and [watch] in {CONFIG_FILE} to point at your CAD scripts.")
    _gitignore(root, args.yes)
    print("Next: run `cadwatch serve` and save one of your scripts.")
    return 0


def _scan(root: Path) -> dict[str, str]:
    """Every .py and .scad file by relative path, sorted, with its text ("" when unreadable)."""
    found = {}
    for top, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        base = Path(top).relative_to(root).as_posix()
        prefix = "" if base == "." else base + "/"
        for name in names:
            if name.endswith((".py", ".scad")):
                try:
                    text = Path(top, name).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                found[prefix + name] = text
    return dict(sorted(found.items()))


def _imports(files: dict[str, str]) -> dict[str, set[str]]:
    """The files of `files` each .py file imports, by module name, looked up in the importer's
    directory (where Python finds it when the script runs) and the root. A file that does not
    parse imports nothing."""
    # shortcut: no src/ layouts or sys.path edits; add their directories if helpers in them
    # come out as entries
    graph = {}
    for f, text in files.items():
        if not f.endswith(".py"):
            continue
        here = posixpath.dirname(f)
        try:
            with warnings.catch_warnings():  # a "\d" in the user's code must not print a warning
                warnings.simplefilter("ignore")
                nodes = list(ast.walk(ast.parse(text)))
        except (SyntaxError, ValueError, RecursionError):  # ValueError: a NUL byte (3.10, 3.11)
            nodes = []
        paths = set()
        for node in nodes:
            if isinstance(node, ast.Import):
                bases, mods = (here, ""), [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                up = here.split("/") if here else []
                if node.level - 1 > len(up):
                    continue
                # "from . import x": x may be a module of the package, like "from pkg import x"
                bases = (
                    (here, "") if not node.level else ("/".join(up[: len(up) + 1 - node.level]),)
                )
                mod = node.module or ""
                mods = [mod, *(f"{mod}.{a.name}".lstrip(".") for a in node.names)]
            else:
                continue
            paths |= {
                posixpath.join(b, m.replace(".", "/") + ".py") for b in bases for m in mods if m
            }
        graph[f] = {p for p in paths if p in files and p != f}
    return graph


def _globs(
    entries: list[str], excluded: list[str], watched: list[str], ext: str
) -> tuple[list[str], list[str]]:
    """Entry globs and watch globs.

    Each directory holding entries gets "dir/*.ext", followed by "!dir/file.ext" for each of the
    `excluded` files in it, so a script added there later is an entry without editing the config.
    The watch globs are one "top/**/*.ext" per top directory of `watched` (the entries and the
    shared modules).
    """
    globs = []
    # shortcut: glob.escape leaves a leading "!" alone, so a directory named "!x" reads as an
    # exclusion; fnmatch has no exact escape for it, so handle it only if such a project shows up
    for d in sorted({posixpath.dirname(f) for f in entries}):
        globs.append(f"{glob.escape(d)}/*.{ext}" if d else f"*.{ext}")
        globs += ["!" + glob.escape(f) for f in excluded if posixpath.dirname(f) == d]
    tops = sorted({f.rpartition("/")[0].partition("/")[0] for f in watched})
    watch = [f"{glob.escape(t)}/**/*.{ext}" if t else f"*.{ext}" for t in tops]
    return globs, watch


def _python() -> str:
    """The active virtualenv's or conda env's interpreter, else "python", or "python3" when there
    is no "python" on PATH (as on stock macOS, Debian and Ubuntu)."""
    exes = ("Scripts/python.exe", "python.exe") if os.name == "nt" else ("bin/python",)
    for prefix in filter(None, (os.environ.get("VIRTUAL_ENV"), os.environ.get("CONDA_PREFIX"))):
        for exe in exes:
            python = Path(prefix) / exe
            if python.is_file():  # not resolved: following the symlink would leave the env
                return str(python)
    return "python" if shutil.which("python") else "python3"


def _gitignore(root: Path, yes: bool) -> None:
    """Offer to add .cadwatch/ (and .cadwatch-replay/) to .gitignore in a git work tree."""
    if not any((d / ".git").exists() for d in (root, *root.parents)):
        return
    path = root / ".gitignore"
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    lines = {line.strip() for line in text.splitlines()}
    missing = [
        d + "/" for d in (STORE_DIR, REPLAY_DIR) if not {d, d + "/", "/" + d, "/" + d + "/"} & lines
    ]
    if STORE_DIR + "/" not in missing:
        return
    if not yes:
        print("Add .cadwatch/ to .gitignore? [y/N] ", end="", flush=True)
        answer = sys.stdin.readline()
        if not answer.endswith("\n"):  # EOF: end the prompt line
            print()
        if answer.strip().lower() not in ("y", "yes"):
            return
    with path.open("a", encoding="utf-8") as f:
        f.write(("\n" if text and not text.endswith("\n") else "") + "\n".join(missing) + "\n")
    print(f"Added {' and '.join(missing)} to .gitignore.")


# ---- serve, demo, replay-git ------------------------------------------------------------------


def _serve(args) -> int:
    root = find_root()
    config = load_config(root, required=not args.no_watch)
    store_dir = args.store or root / STORE_DIR
    if args.no_watch and not store_dir.is_dir():
        return _fail(f"no snapshot store at {store_dir}")

    import asyncio

    from . import server
    from .engine import Engine
    from .store import Store

    engine = Engine(config, Store(store_dir), read_only=args.no_watch)
    try:
        asyncio.run(
            server.serve(
                engine,
                args.host or config.host,
                args.port or config.port,
                watch=not args.no_watch,
                open_browser=args.open,
            )
        )
    except KeyboardInterrupt:
        pass
    return 0


def _demo(args) -> int:
    from . import demo

    # no KeyboardInterrupt handler: the live demo handles its own, and an interrupted export
    # must reach main() and exit 130, not 0
    return demo.run(
        speed=args.speed,
        export=args.export_fixtures,
        host=args.host,
        port=args.port,
        open_browser=args.open,
    )


def _replay(args) -> int:
    from . import gitreplay

    root = find_root()
    return gitreplay.run(
        root=root,
        rev_range=args.rev_range,
        max_commits=args.max,
        store_dir=args.store or root / REPLAY_DIR,
    )


# ---- note, agent-snippet ----------------------------------------------------------------------


def _note(args) -> int:
    text = args.text.strip()
    if not text:
        return _fail("the note is empty")
    if len(text) > MAX_NOTE:
        return _fail(f"the note is {len(text)} characters long; the limit is {MAX_NOTE}")

    root = find_root()
    path = (args.store or root / STORE_DIR) / SERVER_FILE
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        host, port = info["host"], info["port"]
        if not isinstance(host, str) or type(port) is not int or not 1 <= port <= 65535:
            raise TypeError("host must be a string and port an integer from 1 to 65535")
    except FileNotFoundError:  # a --no-watch server writes no server.json
        return _fail(
            f"no cadwatch server that builds is running for {root} (a --no-watch server takes no "
            "notes); start one with: cadwatch serve (for a server started with --store DIR, pass "
            "the same --store DIR to note)"
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as e:
        return _fail(f"cannot read {path}: {e!r}")
    # listening everywhere, so reachable locally; the server binds "::" IPv6-only
    host = {"": "127.0.0.1", "0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    # server.json can be stale, committed or planted: never send a note to a host name
    if host != "localhost":
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return _fail(
                f"{path} names the host {host!r}; cadwatch note only sends to localhost or an "
                "IP address"
            )
    if ":" in host:  # IPv6
        host = f"[{host}]"
    url = f"http://{host}:{port}/api/notes"

    request = urllib.request.Request(
        url,
        data=json.dumps({"text": text, "author": args.author}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    # never through a proxy: http_proxy would send a note meant for a local server elsewhere
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            response.read()
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read())["message"]
        except (OSError, ValueError, KeyError, TypeError, RecursionError):  # not cadwatch's JSON
            message = f"HTTP {e.code} {e.reason}"
        return _fail(_printable(f"the server at {url} refused the note: {message}"))
    except http.client.HTTPException as e:  # something other than cadwatch holds the port
        return _fail(f"{url} did not answer like a cadwatch server ({e!r}); {path} may be stale")
    except OSError as e:  # URLError, timeouts
        reason = getattr(e, "reason", e)
        if isinstance(reason, ConnectionRefusedError):
            return _fail(
                f"no cadwatch server answers at {url}, so {path} is stale "
                "(the server stopped without removing it); start one with: cadwatch serve"
            )
        return _fail(f"cannot reach the cadwatch server at {url}: {reason}")
    return 0


def _agent_snippet(args) -> int:
    print(AGENT_SNIPPET, end="")
    return 0
