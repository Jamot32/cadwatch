"""The entry runner (real subprocesses run with this interpreter) and error parsing."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import time
from pathlib import Path

import pytest

from cadwatch import builder
from cadwatch.builder import RunResult, parse_error, summarize_error

ENTRY = "parts/a.py"

# The entry starts a grandchild that appends to "beat" every 50 ms (for 30 s at most, so a failed
# test leaves nothing running for long), waits for its first beat, then sleeps.
SPAWNER = """
    import os, subprocess, sys, time
    loop = "import time\\nfor _ in range(600): open('beat', 'a').write('x'); time.sleep(0.05)"
    subprocess.Popen([sys.executable, "-c", loop])
    while not os.path.exists("beat"):
        time.sleep(0.01)
    print("spawned")
    time.sleep(60)
"""
# The same grandchild, off the entry's pipes, left running when the entry exits normally.
LEAVER = """
    import os, subprocess, sys, time
    loop = "import time\\nfor _ in range(600): open('beat', 'a').write('x'); time.sleep(0.05)"
    null = subprocess.DEVNULL
    subprocess.Popen([sys.executable, "-c", loop], stdout=null, stderr=null)
    while not os.path.exists("beat"):
        time.sleep(0.01)
"""


def run(cfg, entry=ENTRY, **changes):
    """Run an entry of a "project" fixture project; returns (RunResult, on_line calls)."""
    cfg = dataclasses.replace(cfg, **changes)
    capture_dir = cfg.root.parent / "capture"
    capture_dir.mkdir(exist_ok=True)
    lines = []
    on_line = lambda stream, line: lines.append((stream, line))  # noqa: E731
    result = asyncio.run(builder.run_entry(cfg, entry, capture_dir, on_line))
    return result, lines


def failure(project, files: dict[str, str]) -> dict:
    cfg = project(files)
    result, _ = run(cfg)
    assert result.exit_code not in (0, None)
    return parse_error(result, cfg.root)


def assert_stops_growing(path: Path) -> None:
    size = path.stat().st_size
    time.sleep(0.3)
    assert path.stat().st_size == size


# ---- run_entry -----------------------------------------------------------------------------


def test_streams_environment_cwd_and_argv(project):
    cfg = project(
        {
            ENTRY: """
                import json, os, sys
                import cadwatch_capture
                print("out 1")
                print("err 1", file=sys.stderr)
                print("out 2")
                print("err 2", file=sys.stderr)
                seen = {k: os.environ[k] for k in ("CADWATCH_CAPTURE_DIR", "CADWATCH_ENTRY")}
                print(json.dumps({**seen, "cwd": os.getcwd(), "argv": sys.argv}))
            """
        }
    )
    result, lines = run(cfg, command=(sys.executable, "{entry}", "{stem}", "out/{stem}.stl"))

    assert (result.exit_code, result.timed_out, result.start_error) == (0, False, None)
    out = [line for stream, line in lines if stream == "stdout"]
    err = [line for stream, line in lines if stream == "stderr"]
    assert out[:2] == ["out 1", "out 2"] and err == ["err 1", "err 2"]
    assert sorted(result.log.splitlines()) == sorted(line for _, line in lines)
    assert result.stderr == "err 1\nerr 2\n"

    seen = json.loads(out[2])
    assert Path(seen["CADWATCH_CAPTURE_DIR"]).resolve() == (cfg.root.parent / "capture").resolve()
    assert seen["CADWATCH_ENTRY"] == ENTRY
    assert Path(seen["cwd"]).resolve() == cfg.root.resolve()
    assert seen["argv"] == [ENTRY, "a", "out/a.stl"]


@pytest.mark.parametrize("limit", [builder.LINE_LIMIT, 50_000])
def test_a_very_long_line_is_delivered(project, monkeypatch, limit):
    monkeypatch.setattr(builder, "LINE_LIMIT", limit)
    cfg = project({ENTRY: "print('x' * 300_000)\nprint('after')"})
    result, lines = run(cfg)

    assert result.exit_code == 0
    *pieces, last = [line for _, line in lines]
    assert last == "after"
    assert "".join(pieces) == "x" * 300_000
    assert (len(pieces) > 1) == (limit < 300_000)


def test_exit_code_and_a_command_that_does_not_exist(project):
    cfg = project({ENTRY: "import sys\nsys.exit(3)"})
    result, _ = run(cfg)
    assert (result.exit_code, result.timed_out, result.start_error) == (3, False, None)

    missing, _ = run(cfg, command=("cadwatch-no-such-command", "{entry}"))
    assert missing.exit_code is None and not missing.timed_out
    assert missing.start_error == "command not found: cadwatch-no-such-command"


@pytest.mark.slow
def test_timeout_kills_the_process_group(project):
    cfg = project({ENTRY: SPAWNER})
    started = time.monotonic()
    result, lines = run(cfg, timeout_s=1)

    assert time.monotonic() - started < 4
    assert result.timed_out and result.exit_code is None
    assert ("stdout", "spawned") in lines  # output from before the kill is kept
    assert_stops_growing(cfg.root / "beat")
    assert parse_error(result, cfg.root)["type"] == "Timeout"


def test_cancelling_kills_the_process_group(project):
    cfg = project({ENTRY: SPAWNER})
    beat = cfg.root / "beat"

    async def main():
        ignore = lambda stream, line: None  # noqa: E731
        task = asyncio.ensure_future(builder.run_entry(cfg, ENTRY, cfg.root.parent, ignore))
        for _ in range(500):
            if beat.exists():
                break
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert_stops_growing(beat)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX only, see run_entry")
def test_a_helper_left_running_after_a_normal_exit_is_killed(project):
    cfg = project({ENTRY: LEAVER})
    result, _ = run(cfg)
    assert (result.exit_code, result.timed_out) == (0, False)
    assert_stops_growing(cfg.root / "beat")


def test_an_entry_named_like_an_option_runs_as_a_file(project):
    injected = "-cprint('INJECTED')#.py"
    cfg = project(
        {injected: "print('the file ran')", "-foo.py": "x = 1\nraise ValueError('boom')\n"}
    )
    assert builder.command_argv(cfg, "-foo.py") == [sys.executable, "./-foo.py"]

    result, lines = run(cfg, entry=injected)
    assert result.exit_code == 0 and lines == [("stdout", "the file ran")]

    result, _ = run(cfg, entry="-foo.py")
    err = parse_error(result, cfg.root)
    assert (err["type"], err["entry"], err["file"], err["line"]) == (
        "ValueError",
        "-foo.py",
        "-foo.py",
        2,
    )


def test_the_outputs_directory_exists_before_the_command_runs(project):
    cfg = project({ENTRY: "import os, sys\nsys.exit(0 if os.path.isdir('out/stl') else 1)"})
    result, _ = run(cfg, outputs=("out/stl/**/*.stl",))
    assert result.exit_code == 0


# ---- parse_error on real failures of this interpreter ----------------------------------------


def test_name_error_in_the_entry(project):
    err = failure(project, {ENTRY: "width = 10\nhole = hole_d / 2\n"})
    assert (err["type"], err["entry"], err["file"], err["line"]) == ("NameError", ENTRY, ENTRY, 2)
    assert err["message"].startswith("name 'hole_d' is not defined")
    assert err["traceback"].startswith("Traceback (most recent call last):")


def test_error_inside_an_imported_project_module(project):
    err = failure(
        project,
        {
            ENTRY: "import sys\nsys.path.insert(0, 'lib')\nimport holes\nholes.depth()\n",
            "lib/holes.py": "def depth():\n    raise ValueError('too deep')\n",
        },
    )
    assert (err["type"], err["message"], err["file"], err["line"]) == (
        "ValueError",
        "too deep",
        "lib/holes.py",
        2,
    )


def test_syntax_error_in_the_entry(project):
    err = failure(project, {ENTRY: "x = 1\ny = (\n"})
    assert (err["type"], err["file"], err["line"]) == ("SyntaxError", ENTRY, 2)


def test_syntax_error_in_an_imported_module(project):
    err = failure(
        project,
        {
            ENTRY: "import sys\nsys.path.insert(0, 'lib')\nimport broken\n",
            "lib/broken.py": "ok = 1\ndef f(:\n    pass\n",
        },
    )
    assert (err["type"], err["file"], err["line"]) == ("SyntaxError", "lib/broken.py", 2)


def test_chained_exceptions_report_the_last(project):
    err = failure(
        project,
        {ENTRY: "try:\n    {}['k']\nexcept KeyError as e:\n    raise ValueError('a\\nb') from e\n"},
    )
    assert (err["type"], err["message"], err["line"]) == ("ValueError", "a\nb", 4)
    assert "KeyError" in err["traceback"]  # the whole chain is kept for reading


def test_error_inside_the_standard_library_reports_the_entry_frame(project):
    err = failure(project, {ENTRY: "import json\n\njson.loads('{')\n"})
    assert err["type"].endswith("JSONDecodeError")
    assert (err["file"], err["line"]) == (ENTRY, 3)


def test_project_reached_through_a_symlink(project):
    cfg = project({ENTRY: "x = 1\nraise RuntimeError('boom')\n"})
    link = cfg.root.parent / "link"
    link.symlink_to(cfg.root, target_is_directory=True)
    result, _ = run(cfg, root=link)  # the child's cwd, and so its tracebacks, use the real path
    for root in (link, cfg.root):
        err = parse_error(result, root)
        assert (err["type"], err["file"], err["line"]) == ("RuntimeError", ENTRY, 2)


# ---- parse_error on canned output --------------------------------------------------------------


def canned(stderr: str, exit_code: int | None = 1, **fields) -> RunResult:
    return RunResult(ENTRY, exit_code, False, 50, stderr, stderr, **fields)


def test_python_310_traceback(tmp_path):
    stderr = f'''Traceback (most recent call last):
  File "{tmp_path}/parts/a.py", line 5, in <module>
    make()
  File "lib/shapes.py", line 9, in make
    return box(w)
NameError: name 'w' is not defined
'''
    err = parse_error(canned(stderr), tmp_path)
    assert (err["type"], err["message"]) == ("NameError", "name 'w' is not defined")
    assert (err["file"], err["line"]) == ("lib/shapes.py", 9)
    assert err["traceback"] == stderr.rstrip()


def test_python_312_traceback_in_a_project_under_a_hidden_directory(tmp_path):
    root = tmp_path / ".cache" / "proj"
    stderr = f"""Traceback (most recent call last):
  File "{root}/parts/a.py", line 5, in <module>
    make()
    ~~~~^^
  File "{root}/parts/a.py", line 3, in make
    return 1 / 0
           ~~^~~
ZeroDivisionError: division by zero
"""
    err = parse_error(canned(stderr), root)
    assert (err["type"], err["message"], err["file"], err["line"]) == (
        "ZeroDivisionError",
        "division by zero",
        ENTRY,
        3,
    )


def test_python_313_traceback_in_colour(tmp_path):
    # what 3.13 prints with FORCE_COLOR=1, even into a pipe
    stderr = (
        "Traceback (most recent call last):\n"
        f'  File \x1b[35m"{tmp_path}/parts/a.py"\x1b[0m, line \x1b[35m2\x1b[0m,'
        " in \x1b[35m<module>\x1b[0m\n"
        "    \x1b[1;31mhole_d\x1b[0m\n"
        "\x1b[1;35mNameError\x1b[0m: \x1b[35mname 'hole_d' is not defined\x1b[0m\n"
    )
    err = parse_error(canned(stderr), tmp_path)
    assert (err["type"], err["message"], err["file"], err["line"]) == (
        "NameError",
        "name 'hole_d' is not defined",
        ENTRY,
        2,
    )


def test_frames_in_site_packages_under_the_root_are_skipped(tmp_path):
    stderr = f"""Traceback (most recent call last):
  File "{tmp_path}/parts/a.py", line 4, in <module>
    x.go()
  File "{tmp_path}/.venv/lib/python3.12/site-packages/x.py", line 7, in go
    raise TypeError("nope")
TypeError: nope
"""
    err = parse_error(canned(stderr), tmp_path)
    assert (err["type"], err["file"], err["line"]) == ("TypeError", ENTRY, 4)


def test_no_frame_inside_the_project(tmp_path):
    stderr = """Traceback (most recent call last):
  File "/elsewhere/tool.py", line 1, in <module>
AssertionError
"""
    err = parse_error(canned(stderr), tmp_path)
    assert (err["type"], err["message"], err["file"], err["line"]) == (
        "AssertionError",
        "",
        None,
        None,
    )


@pytest.mark.parametrize(
    "stderr",
    [
        "ERROR: Parser error: syntax error in file parts/a.scad, line 12\n",
        'WARNING: x\nERROR: Parser error in file "{root}/parts/a.scad", line 12: syntax error\n'
        "Can't parse file 'parts/a.scad'!\n",
        "WARNING: unknown variable in file parts/a.scad, line 3\n"
        "ERROR: Assertion 'false' failed in file parts/a.scad, line 12\n"
        "TRACE: called by 'bracket' in file parts/a.scad, line 40\n"
        "Execution aborted\n",
    ],
)
def test_openscad_error(tmp_path, stderr):
    stderr = stderr.replace("{root}", str(tmp_path))
    err = parse_error(canned(stderr), tmp_path)
    assert (err["type"], err["file"], err["line"]) == ("BuildError", "parts/a.scad", 12)
    assert err["message"] == stderr.strip().splitlines()[-1]


TRACEBACK_HEAD = 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>\n'


@pytest.mark.parametrize(
    "stderr",
    [
        "in file " * (1 << 17),  # SCAD_LOCATION, which was quadratic on this line
        TRACEBACK_HEAD + '  File "' + '", line x' * (1 << 17),  # FRAME
        TRACEBACK_HEAD + " " * (1 << 20) + "x",  # FRAME's leading whitespace
        TRACEBACK_HEAD + "E" * (1 << 20) + "!",  # EXCEPTION
        "\x1b[" + "1;" * (1 << 19),  # ANSI
    ],
    ids=["scad", "frame", "indent", "exception", "ansi"],
)
def test_parse_error_is_fast_on_a_1_mib_line(tmp_path, stderr):
    started = time.monotonic()
    parse_error(canned(stderr), tmp_path)
    assert time.monotonic() - started < 2  # generous: about 10 ms each here


def test_empty_stderr_timeout_and_start_error(tmp_path):
    err = parse_error(canned("", exit_code=3), tmp_path)
    assert (err["type"], err["message"], err["file"], err["traceback"]) == (
        "BuildError",
        "exited with code 3",
        None,
        None,
    )

    timeout = RunResult(ENTRY, None, True, 1500, "", "")
    err = parse_error(timeout, tmp_path)
    assert (err["type"], err["file"], err["line"]) == ("Timeout", None, None)
    assert "1.5 s" in err["message"]

    err = parse_error(canned("", None, start_error="command not found: openscad"), tmp_path)
    assert (err["type"], err["message"]) == ("CommandError", "command not found: openscad")


def test_summarize_error():
    error = {"type": "NameError", "message": "name 'hole_d' is not defined", "file": None}
    assert summarize_error(error) == "NameError: name 'hole_d' is not defined"
    error.update(file="parts/bracket.py", line=42)
    assert summarize_error(error) == (
        "NameError: name 'hole_d' is not defined (parts/bracket.py:42)"
    )
    error.update(message="first line\nsecond line")
    assert summarize_error(error) == "NameError: first line (parts/bracket.py:42)"
