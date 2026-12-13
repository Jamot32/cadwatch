"""Run one entry script in its own process group, stream its output, and explain its failure."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import capture
from .config import Config

LINE_LIMIT = 1 << 20  # bytes; a line that runs on past this is delivered in pieces
DRAIN_S = 2.0  # after a kill, how long the pipes may take to hand over what they hold
TRACEBACK_LINES = 200
SYNTAX_KIN = ("SyntaxError", "IndentationError", "TabError")

FRAME = re.compile(r'\s+File "(.+)", line (\d+)')
# "NameError: name 'x' is not defined", or a bare "AssertionError"
EXCEPTION = re.compile(r"([\w.<>]+)(?:: (.*))?")
# the lookahead stops each try at the next "in file ": linear on a long line, not quadratic
SCAD_LOCATION = re.compile(r'in file "?((?:(?!in file )[^",])+?)"?, line (\d+)')
# FORCE_COLOR makes Python 3.13 colour its tracebacks even in a pipe
ANSI = re.compile(r"\x1b\[[0-9;]*m")

if sys.platform == "win32":
    _NEW_GROUP: dict = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
else:
    _NEW_GROUP = {"start_new_session": True}


@dataclass
class RunResult:
    entry: str
    exit_code: int | None  # None when it timed out or could not be started
    timed_out: bool
    duration_ms: int
    log: str  # stdout and stderr interleaved in arrival order, one line each
    stderr: str  # stderr alone, for parse_error
    start_error: str | None = None  # e.g. "command not found: openscad"


def command_argv(config: Config, entry: str) -> list[str]:
    """config.command with "{entry}" and "{stem}" filled in. Plain replacement, never a shell.

    An entry that starts with "-" becomes "./-name", so the command cannot take it for an option.
    """
    fill = {
        "{entry}": "./" + entry if entry.startswith("-") else entry,
        "{stem}": PurePosixPath(entry).stem,
    }
    # one pass, so an entry path that itself contains "{stem}" is left alone
    return [re.sub(r"\{entry\}|\{stem\}", lambda m: fill[m[0]], arg) for arg in config.command]


async def run_entry(
    config: Config, entry: str, capture_dir: Path, on_line: Callable[[str, str], None]
) -> RunResult:
    """Run the entry and wait for it.

    - argv from command_argv, cwd = config.root, env = capture.capture_env(entry, capture_dir),
      stdin closed, never through a shell.
    - Before starting, create the literal leading directory of each capture.outputs glob
      ("out/**/*.stl" -> "out/"), so "openscad -o out/{stem}.stl" works in a fresh clone.
    - Its own process group: start_new_session on POSIX; CREATE_NEW_PROCESS_GROUP on Windows.
    - stdout and stderr are read line by line as they arrive; each line (without its newline,
      decoded as UTF-8 with errors="replace") goes to on_line("stdout"|"stderr", line) and into
      the log. A line longer than the stream limit must not crash the reader.
    - After config.timeout_s, kill the whole group (os.killpg SIGKILL; on Windows
      "taskkill /T /F /PID") and return timed_out=True, exit_code=None. Grandchildren die too.
    - If this coroutine is cancelled (server shutdown), kill the group, then re-raise.
    - On POSIX, kill the group after a normal exit too, so a helper the script left running in
      the background does not outlive the build.
    - A command that cannot be started (not found, not executable) is not an exception: return
      start_error set, exit_code=None.
    """
    for pattern in config.outputs:
        lead = itertools.takewhile(lambda s: not set(s) & set("*?["), pattern.split("/")[:-1])
        with contextlib.suppress(OSError):  # the command then reports the path it cannot write
            config.root.joinpath(*lead).mkdir(parents=True, exist_ok=True)

    argv = command_argv(config, entry)
    log: list[str] = []
    stderr: list[str] = []
    started = time.monotonic()

    def result(exit_code: int | None, timed_out: bool = False, start_error: str | None = None):
        ms = round((time.monotonic() - started) * 1000)
        return RunResult(
            entry, exit_code, timed_out, ms, "".join(log), "".join(stderr), start_error
        )

    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=config.root,
            env=capture.capture_env(entry, capture_dir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            **_NEW_GROUP,
        )
    except OSError as e:
        if isinstance(e, FileNotFoundError):
            return result(None, start_error=f"command not found: {argv[0]}")
        return result(None, start_error=f"cannot run {argv[0]}: {e.strerror or e}")

    def emit(stream: str, raw: bytes) -> None:
        line = raw.removesuffix(b"\r").decode("utf-8", "replace")
        log.append(line + "\n")
        if stream == "stderr":
            stderr.append(line + "\n")
        on_line(stream, line)

    async def pump(reader: asyncio.StreamReader, stream: str) -> None:
        rest = b""
        while chunk := await reader.read(LINE_LIMIT):
            *lines, rest = (rest + chunk).split(b"\n")
            while len(rest) > LINE_LIMIT:  # a line that never ends arrives in pieces
                lines.append(rest[:LINE_LIMIT])
                rest = rest[LINE_LIMIT:]
            for line in lines:
                emit(stream, line)
        if rest:
            emit(stream, rest)

    tasks = [
        asyncio.ensure_future(proc.wait()),
        asyncio.ensure_future(pump(proc.stdout, "stdout")),
        asyncio.ensure_future(pump(proc.stderr, "stderr")),
    ]
    pending = tasks
    try:
        # shortcut: a background child that keeps the pipes open after the entry exits holds the
        # result until the timeout; poll proc.returncode for an early end if that ever matters.
        _, pending = await asyncio.wait(tasks, timeout=config.timeout_s)
        timed_out = bool(pending) and proc.returncode is None
    finally:
        # shortcut: on Windows only after a timeout or cancel, since taskkill /T finds no tree
        # under a root that has exited; use a job object if leftover helpers matter there.
        if pending or sys.platform != "win32":
            _kill_group(proc)
        if pending:  # timed out or cancelled: take what the pipes still hold
            _, stuck = await asyncio.wait(tasks, timeout=DRAIN_S)
            for task in stuck:  # a pipe held open by a process that left the group
                task.cancel()
    return result(None if timed_out else proc.returncode, timed_out)


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    if sys.platform == "win32":
        # untested here: no Windows CI
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        with contextlib.suppress(OSError):  # the group is gone already
            os.killpg(proc.pid, signal.SIGKILL)


def parse_error(run: RunResult, root: Path) -> dict:
    """The contract's error object for a run that did not exit 0.

    Returns {"type", "message", "entry", "file", "line", "traceback"}.
    - Timeout: type "Timeout", message naming the timeout in seconds. file/line None.
    - Could not start: type "CommandError", message = start_error.
    - Python traceback in stderr: type and message from its last line ("NameError", "name 'hole_d'
      is not defined"); use the last traceback when exceptions are chained. file and line are the
      deepest frame inside `root` (relative posix path), skipping frames in site-packages or in a
      hidden directory such as .venv; None when no frame is inside the project.
    - SyntaxError and its kin (IndentationError, TabError) print 'File "x", line N' without
      ", in <module>", and print no "Traceback" header when the entry file itself is broken; for
      them the reported file/line is that final File line when it is inside the project.
    - Errors raised inside an imported project module report that module's frame.
    - Anything else (OpenSCAD and other tools): type "BuildError", message = the last non-empty
      stderr line, or "exited with code N". An "in file X, line N" in that output (OpenSCAD's
      format) fills file and line when X is inside the project.
    - traceback: the traceback text, or the tail of stderr, at most 200 lines; None when empty.
    Paths in tracebacks may be absolute or relative to root, and root may be reached through a
    symlink (macOS /var -> /private/var): compare resolved paths.
    """
    root = root.resolve()
    lines = ANSI.sub("", run.stderr).rstrip().splitlines()

    def error(type_: str, message: str, where=None, shown: list[str] = lines) -> dict:
        file, line = where or (None, None)
        tail = "\n".join(shown[-TRACEBACK_LINES:]) or None
        return {
            "type": type_,
            "message": message,
            "entry": run.entry,
            "file": file,
            "line": line,
            "traceback": tail,
        }

    if run.timed_out:
        secs = round(run.duration_ms / 1000, 1)
        return error("Timeout", f"timed out after {secs:g} s (build.timeout_s in cadwatch.toml)")
    if run.start_error:
        return error("CommandError", run.start_error)

    # shortcut: exception groups (indented "| " tracebacks) fall through to BuildError; parse
    # them if CAD scripts ever raise them.
    heads = [i for i, s in enumerate(lines) if s.startswith("Traceback (most recent call last):")]
    begin = heads[-1] if heads else 0
    frames = [(i, m) for i, m in enumerate(map(FRAME.match, lines)) if m and i >= begin]
    if frames:
        # the exception line is the first unindented line after the last frame
        after = range(frames[-1][0] + 1, len(lines))
        at = next((i for i in after if lines[i][:1].strip()), None)
        exc = EXCEPTION.fullmatch(lines[at]) if at is not None else None
        if exc and (heads or exc[1] in SYNTAX_KIN):
            message = "\n".join([exc[2] or "", *lines[at + 1 :]]).strip()
            where = next(filter(None, (_in_project(root, m) for _, m in reversed(frames))), None)
            return error(exc[1], message, where, lines[heads[0] if heads else frames[0][0] :])

    found = [m for m in map(SCAD_LOCATION.search, lines) if m]
    # OpenSCAD: the ERROR line, not the WARNING or "TRACE: called by" lines around it
    ranked = [m for m in found if m.string.startswith("ERROR")] + found[::-1]
    where = next(filter(None, (_in_project(root, m) for m in ranked)), None)
    last = next((s.strip() for s in reversed(lines) if s.strip()), None)
    return error("BuildError", last or f"exited with code {run.exit_code}", where)


def _in_project(root: Path, found: re.Match) -> tuple[str, int] | None:
    """(relative posix path, line) for a (path, line) match inside the project; root is resolved."""
    name = found[1]
    if name.startswith("<"):  # <string>, <frozen importlib._bootstrap>, ...
        return None
    try:
        rel = (root / name).resolve().relative_to(root)
    except (OSError, RuntimeError, ValueError):  # outside root, or a symlink loop
        return None
    if any(p.startswith(".") or p in ("site-packages", "dist-packages") for p in rel.parts[:-1]):
        return None
    return rel.as_posix(), int(found[2])


def summarize_error(error: dict) -> str:
    """One line: "NameError: name 'hole_d' is not defined (parts/bracket.py:42)".

    Uses the first line of the message; leaves out the bracket when file is None.
    """
    message = (error["message"] or "").strip().split("\n")[0]
    text = f"{error['type']}: {message}" if message else error["type"]
    return f"{text} ({error['file']}:{error['line']})" if error["file"] else text
