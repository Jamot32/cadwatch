"""The command line: init detection, argument wiring, note over HTTP, and the light imports."""

from __future__ import annotations

import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from cadwatch import __version__, cli, demo, gitreplay, server
from cadwatch.cli import main
from cadwatch.config import ALWAYS_IGNORE, load_config

BUILD123D = "from build123d import *\n\nshow(Box(10, 10, 10))\n"
CADQUERY = "import cadquery as cq\n\nbox = cq.Workplane().box(1, 2, 3)\n"


@pytest.fixture(autouse=True)
def no_active_env(monkeypatch):
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    # "python" is on PATH in CI but not on stock macOS: pin it for the init tests
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: f"/usr/bin/{name}")


def write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def run_init(tmp_path, monkeypatch, files=None, *args, stdin=""):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    write(root, files or {})
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    return main(["init", *args]), root


# ---- global -----------------------------------------------------------------------------------


def test_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out == f"cadwatch {__version__}\n"


def test_no_command_prints_help_and_returns_2(capsys):
    assert main([]) == 2
    assert "usage: cadwatch" in capsys.readouterr().err


def test_unknown_command_is_a_usage_error(capsys):
    assert main(["bogus"]) == 2
    assert "cadwatch: error:" in capsys.readouterr().err


def test_light_commands_do_not_import_the_heavy_modules(tmp_path):
    code = textwrap.dedent(
        """
        import contextlib, io, sys
        from cadwatch.cli import main
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            for argv in (["--help"], ["agent-snippet"], ["init"], ["note", "hello"]):
                main(argv)
        heavy = {"trimesh", "numpy", "starlette", "uvicorn", "watchfiles"}
        print(sorted(heavy & set(sys.modules)))
        """
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"
    assert (tmp_path / "cadwatch.toml").is_file()


def test_server_file_name_matches_the_server():
    assert cli.SERVER_FILE == server.SERVER_FILE


# ---- init -------------------------------------------------------------------------------------


def test_init_build123d_project(tmp_path, monkeypatch, capsys):
    lid = "import build123d as bd\n\nstep('lid', bd.Box(1, 1, 1))\n"
    files = {"parts/bracket.py": BUILD123D, "parts/lid.py": lid}
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.name == "proj"
    assert cfg.entry_globs == ("parts/*.py",)
    assert cfg.watch_paths == ("parts/**/*.py",)
    assert cfg.command == ("python", "{entry}")
    assert cfg.outputs == ()
    assert (cfg.host, cfg.port) == ("127.0.0.1", 7878)
    assert cfg.entries() == ["parts/bracket.py", "parts/lid.py"]
    out = capsys.readouterr().out
    assert "Found 2 build123d/CadQuery" in out and "cadwatch serve" in out
    assert "Shared modules" not in out and "agent-snippet" not in out
    assert "No virtualenv" in out  # [build].command is a bare "python"
    text = (root / "cadwatch.toml").read_text()
    assert all(pattern in text for pattern in ALWAYS_IGNORE)  # the comment lists them all


def test_init_cadquery_project(tmp_path, monkeypatch, capsys):
    files = {
        "models/box.py": CADQUERY,
        "models/sub/cyl.py": "import os\nfrom cadquery import Workplane\n",
        "lib/notes.py": "# made with cadquery\nx = 'import cadquery'\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("models/*.py", "models/sub/*.py")
    assert cfg.watch_paths == ("models/**/*.py",)
    assert cfg.entries() == ["models/box.py", "models/sub/cyl.py"]
    # no script calls show() yet, so all stay entries and init says what to add
    assert "add show(part)" in capsys.readouterr().out


def test_init_openscad_project(tmp_path, monkeypatch):
    files = {"plate.scad": "cube(10);\n", "parts/arm.scad": "cylinder(5);\n"}
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("*.scad", "parts/*.scad")
    assert cfg.watch_paths == ("*.scad", "parts/**/*.scad")
    assert cfg.command == ("openscad", "-o", "out/{stem}.stl", "{entry}")
    assert cfg.outputs == ("out/**/*.stl",)
    assert cfg.entries() == ["parts/arm.scad", "plate.scad"]
    assert (root / "out").is_dir()


def test_init_mixed_directories_prefers_python_and_skips_environments(tmp_path, monkeypatch):
    skipped = [".venv", "venv", "env", "node_modules", "build", "dist", ".hidden", "__pycache__"]
    files = {
        "box.py": BUILD123D,
        "parts/bracket.py": "try:\n    import cadquery\nexcept ImportError:\n    pass\nshow()\n",
        "parts/sub/lid.py": BUILD123D,
        "lib/util.py": "def mm(x):\n    return x\n",
        "panel.scad": "cube(1);\n",
        "x/lib/python3.12/site-packages/build123d/core.py": BUILD123D,
        **{f"{d}/cad.py": BUILD123D for d in skipped},
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("*.py", "parts/*.py", "parts/sub/*.py")
    assert cfg.watch_paths == ("*.py", "parts/**/*.py")
    assert cfg.command == ("python", "{entry}")
    assert cfg.outputs == ()
    assert cfg.entries() == ["box.py", "parts/bracket.py", "parts/sub/lid.py"]


def test_init_excludes_the_other_modules_of_an_entry_directory(tmp_path, monkeypatch, capsys):
    files = {"parts/a.py": BUILD123D, "parts/common.py": "WALL = 2\n", "parts/__init__.py": ""}
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    assert (
        'entries = ["parts/*.py", "!parts/__init__.py", "!parts/common.py"]'
        in (root / "cadwatch.toml").read_text()
    )
    cfg = load_config(root)
    assert cfg.entries() == ["parts/a.py"]
    assert cfg.is_watched("parts/common.py") and not cfg.is_entry("parts/common.py")
    out = capsys.readouterr().out
    assert (
        "Shared modules, listed with ! in [build].entries (watched, not built on their own; "
        "saving one rebuilds every entry): parts/__init__.py, parts/common.py\n"
    ) in out
    # a part script the agent adds later is built, without editing cadwatch.toml
    write(root, {"parts/hinge.py": BUILD123D})
    assert load_config(root).entries() == ["parts/a.py", "parts/hinge.py"]


def test_init_parts_calling_a_helper_that_wraps_show_are_the_entries(tmp_path, monkeypatch, capsys):
    common = "from build123d import Box\nfrom cadwatch_capture import show\n\n"
    common += "def emit(p, name):\n    show(p, name=name)\n"
    files = {
        "parts/__init__.py": "",
        "parts/common.py": common,
        "parts/bracket.py": "from build123d import Box\nfrom common import emit\nemit(Box(), 'br')",
        "parts/lid.py": "import build123d\nimport common\ncommon.emit(build123d.Box(), 'lid')\n",
        # imported by nobody: an entry, show() or not
        "lib/shapes.py": "import cadquery as cq\n\nexport_step(cq.Workplane(), 'a.step')\n",
        "models/knob.py": "import build123d\nfrom shared.units import MM\n",
        "shared/units.py": "MM = 1\n",  # no CAD import, but imported: watched
        # a test imports a part to check it, which does not make the part a shared module
        "tests/test_dims.py": "import build123d\nfrom parts.bracket import *\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("lib/*.py", "models/*.py", "parts/*.py")
    assert cfg.entry_excludes == ("parts/__init__.py", "parts/common.py")
    assert cfg.watch_paths == ("lib/**/*.py", "models/**/*.py", "parts/**/*.py", "shared/**/*.py")
    assert cfg.entries() == ["lib/shapes.py", "models/knob.py", "parts/bracket.py", "parts/lid.py"]
    assert not cfg.is_watched("tests/test_dims.py")
    out = capsys.readouterr().out
    assert "Found 6 build123d/CadQuery" in out and "agent-snippet" not in out
    assert "): parts/__init__.py, parts/common.py\n" in out


def test_init_a_part_that_gets_build123d_through_its_helper_is_an_entry(tmp_path, monkeypatch):
    guard = "try:\n    from cadwatch_capture import show\nexcept ImportError:\n"
    guard += "    show = lambda *a, **k: None\n"
    files = {
        "parts/common.py": "from build123d import *\n" + guard,
        "parts/bracket.py": "from common import *\n\nshow(Box(1, 1, 1))\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entries() == ["parts/bracket.py"]
    assert cfg.entry_excludes == ("parts/common.py",)


def test_init_a_tool_that_imports_a_part_does_not_make_it_a_shared_module(tmp_path, monkeypatch):
    files = {
        "parts/common.py": "import build123d\n",
        "parts/bracket.py": "import build123d\nimport common\nWIDTH = 5\n",
        "tools/bom.py": "from parts.bracket import WIDTH\nprint(WIDTH)\n",  # no CAD: not a script
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entries() == ["parts/bracket.py"]
    assert cfg.entry_excludes == ("parts/common.py",)


@pytest.mark.parametrize(
    "statement",
    [
        "import common",
        "import parts.common",
        "from common import plate",
        "from parts.common import plate",
        "from . import common",
        "from .common import plate",
        "from parts import common",
        "try:\n    import common as c\nexcept ImportError:\n    pass",
    ],
)
def test_init_an_imported_script_is_a_shared_module(tmp_path, monkeypatch, statement):
    files = {
        "parts/a.py": f"import build123d\n{statement}\n",
        "parts/common.py": "import cadquery\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entries() == ["parts/a.py"]
    assert cfg.entry_excludes == ("parts/common.py",)


@pytest.mark.parametrize(
    "statement",
    [
        "import commons",
        "from x import common",
        "from .. import common",  # the root's common.py, not this one
        "x = 'import common'  # import common",
        "import common(",  # does not parse: imports nothing
        "import common\n\x00",
    ],
)
def test_init_a_script_nothing_imports_is_an_entry(tmp_path, monkeypatch, statement):
    files = {
        "parts/a.py": f"import build123d\n{statement}\n",
        "parts/common.py": "import cadquery\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entries() == ["parts/a.py", "parts/common.py"]
    assert cfg.entry_excludes == ()


def test_init_scripts_that_all_import_each_other_stay_entries(tmp_path, monkeypatch):
    files = {"a.py": "import build123d\nimport b\n", "b.py": "import build123d\nimport a\n"}
    files["tests/test_a.py"] = "import build123d\n"  # still never an entry
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("*.py",)
    assert cfg.entries() == ["a.py", "b.py"]


def test_init_watches_only_what_the_scripts_import(tmp_path, monkeypatch):
    files = {"cad/bracket.py": BUILD123D, "app/main.py": "from app import db\n", "app/db.py": ""}
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    assert load_config(root).watch_paths == ("cad/**/*.py",)


def test_init_root_scripts_next_to_a_helper_and_tests(tmp_path, monkeypatch):
    part = "import build123d\nfrom common import SIZE\n"
    files = {
        "bracket.py": part,
        "lid.py": part,
        "common.py": "import build123d\nSIZE = 2\n",
        "tests/test_dims.py": "import build123d\nimport bracket\n",
        "tests/conftest.py": "import build123d\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert (cfg.entry_globs, cfg.entry_excludes, cfg.watch_paths) == (
        ("*.py",),
        ("common.py",),
        ("*.py",),
    )
    assert cfg.entries() == ["bracket.py", "lid.py"]


def test_init_openscad_libraries_are_shared_modules(tmp_path, monkeypatch, capsys):
    files = {
        "plate.scad": "use <lib/holes.scad>\nplate();\n",
        "parts/arm.scad": "  include<../lib/common.scad>\ncube(1);\n",
        "lib/holes.scad": "include <common.scad>\nmodule plate() {}\n",
        "lib/common.scad": "wall = 2;\n",
        "lib/demo.scad": "// include <unused.scad>\nuse <holes.scad>\nplate();\n",
    }
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("*.scad", "lib/*.scad", "parts/*.scad")
    assert cfg.entry_excludes == ("lib/common.scad", "lib/holes.scad")
    assert cfg.watch_paths == ("*.scad", "lib/**/*.scad", "parts/**/*.scad")
    assert cfg.entries() == ["lib/demo.scad", "parts/arm.scad", "plate.scad"]
    out = capsys.readouterr().out
    assert "Shared modules" in out and "lib/common.scad, lib/holes.scad" in out
    assert "No virtualenv" not in out


def test_init_openscad_files_that_all_include_each_other_stay_entries(tmp_path, monkeypatch):
    files = {"a.scad": "use <b.scad>\n", "b.scad": "use <a.scad>\n"}
    status, root = run_init(tmp_path, monkeypatch, files)
    assert status == 0
    assert load_config(root).entries() == ["a.scad", "b.scad"]


@pytest.mark.skipif(os.name == "nt", reason="Windows file names cannot hold control characters")
def test_init_prints_no_control_characters_from_file_names(tmp_path, monkeypatch, capsys):
    root = tmp_path / "p\x1b[2J"
    root.mkdir()
    # the helper is named in the "Shared modules" hint as well as in [build].entries
    write(root, {"x\x1b]0;PWNED\x07/a.py": BUILD123D, "x\x1b]0;PWNED\x07/\x1b[31mh.py": ""})
    monkeypatch.chdir(root)
    assert main(["init"]) == 0
    assert load_config(root).entries() == ["x\x1b]0;PWNED\x07/a.py"]
    assert main(["init"]) == 1  # the "already exists" message names the directory
    out, err = capsys.readouterr()
    assert "PWNED" in out and "?[31mh.py\n" in out and "already exists" in err
    assert "\x1b" not in out + err and "\x07" not in out + err


def test_init_escapes_odd_directory_names(tmp_path, monkeypatch):
    root = tmp_path / 'my "parts" \u00e9\U0001f527'
    root.mkdir()
    write(root, {"a [v2]/x.py": BUILD123D, "a [v2]/y[1].py": BUILD123D, "a [v2]/z[2].py": ""})
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert main(["init"]) == 0
    cfg = load_config(root)
    assert cfg.name == root.name
    assert cfg.entry_excludes == ("a [[]v2]/z[[]2].py",)
    assert cfg.entries() == ["a [v2]/x.py", "a [v2]/y[1].py"]
    assert cfg.is_entry("a [v2]/new.py")


def test_init_empty_directory_writes_defaults_and_a_hint(tmp_path, monkeypatch, capsys):
    status, root = run_init(tmp_path, monkeypatch)
    assert status == 0
    cfg = load_config(root)
    assert cfg.entry_globs == ("parts/*.py",)
    assert cfg.watch_paths == ("parts/**/*.py",)
    assert cfg.entries() == []
    out = capsys.readouterr().out
    assert "Found no" in out and "Edit [build]" in out


def test_init_never_overwrites(tmp_path, monkeypatch, capsys):
    status, root = run_init(tmp_path, monkeypatch, {"cadwatch.toml": "# mine\n", "a.py": BUILD123D})
    assert status == 1
    assert (root / "cadwatch.toml").read_text() == "# mine\n"
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: ") and "already exists" in err


def test_init_uses_the_active_virtualenv(tmp_path, monkeypatch, capsys):
    env = tmp_path / "env"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python.parent.mkdir(parents=True)
    python.write_text("")
    monkeypatch.setenv("VIRTUAL_ENV", str(env))
    status, root = run_init(tmp_path, monkeypatch, {"parts/a.py": BUILD123D})
    assert status == 0
    assert load_config(root).command == (str(python), "{entry}")
    assert "No virtualenv" not in capsys.readouterr().out


def test_init_ignores_an_env_without_an_interpreter(tmp_path, monkeypatch):
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "gone"))
    monkeypatch.setenv("CONDA_PREFIX", str(tmp_path / "gone-too"))
    status, root = run_init(tmp_path, monkeypatch, {"parts/a.py": BUILD123D})
    assert status == 0
    assert load_config(root).command == ("python", "{entry}")


def test_init_falls_back_to_python3_and_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda name, *args, **kwargs: None)
    status, root = run_init(tmp_path, monkeypatch, {"parts/a.py": BUILD123D})
    assert status == 0
    assert load_config(root).command == ("python3", "{entry}")
    out = capsys.readouterr().out
    assert "No virtualenv or conda environment is active" in out and "`python3`" in out


@pytest.mark.skipif(os.name != "posix", reason="file owners are checked on POSIX only")
def test_find_root_trusts_a_parent_config_only_when_you_own_it(project, monkeypatch):
    root = project(files={"parts/a.py": ""}).root
    monkeypatch.chdir(root / "parts")
    assert cli.find_root() == root
    owner = (root / "cadwatch.toml").stat().st_uid
    monkeypatch.setattr(os, "getuid", lambda: owner + 1)
    assert cli.find_root() == root / "parts"
    monkeypatch.chdir(root)
    assert cli.find_root() == root  # the current directory's own file still counts


# ---- init: .gitignore ---------------------------------------------------------------------------

PROMPT = "Add .cadwatch/ to .gitignore? [y/N] "
ADDED = ".cadwatch/\n.cadwatch-replay/\n"


@pytest.mark.parametrize(
    "before, answer, after",
    [
        (None, "y\n", ADDED),
        (None, "YES\n", ADDED),
        ("node_modules/", "y\n", "node_modules/\n" + ADDED),
        ("node_modules/\n", "y\n", "node_modules/\n" + ADDED),
        ("/.cadwatch-replay\n", "y\n", "/.cadwatch-replay\n.cadwatch/\n"),
        (None, "n\n", None),
        ("dist/\n", "\n", "dist/\n"),
        ("dist/\n", "", "dist/\n"),  # EOF
        (None, "", None),
    ],
)
def test_init_gitignore_prompt(tmp_path, monkeypatch, capsys, before, answer, after):
    (tmp_path / ".git").mkdir()  # the repository is the parent directory
    files = {} if before is None else {".gitignore": before}
    status, root = run_init(tmp_path, monkeypatch, files, stdin=answer)
    assert status == 0
    assert PROMPT in capsys.readouterr().out
    gitignore = root / ".gitignore"
    assert (gitignore.read_text() if gitignore.exists() else None) == after


@pytest.mark.parametrize("before", [None, "dist"])
def test_init_yes_adds_to_gitignore_without_asking(tmp_path, monkeypatch, capsys, before):
    files = {".git": "gitdir: elsewhere\n"}  # a worktree's .git is a file
    if before is not None:
        files[".gitignore"] = before
    status, root = run_init(tmp_path, monkeypatch, files, "--yes")
    assert status == 0
    assert PROMPT not in capsys.readouterr().out
    assert (root / ".gitignore").read_text() == ("dist\n" if before else "") + ADDED


@pytest.mark.parametrize("line", [".cadwatch/", ".cadwatch", "/.cadwatch/"])
def test_init_no_prompt_when_already_ignored(tmp_path, monkeypatch, capsys, line):
    files = {".git/HEAD": "ref: refs/heads/main\n", ".gitignore": f"a\n{line}\nb\n"}
    status, root = run_init(tmp_path, monkeypatch, files, stdin="y\n")
    assert status == 0
    assert PROMPT not in capsys.readouterr().out
    assert (root / ".gitignore").read_text() == f"a\n{line}\nb\n"


def test_init_no_prompt_outside_a_git_work_tree(tmp_path, monkeypatch, capsys):
    if any((d / ".git").exists() for d in tmp_path.parents):
        pytest.skip("the temporary directory is inside a git work tree")
    status, root = run_init(tmp_path, monkeypatch, stdin="y\n")
    assert status == 0
    assert PROMPT not in capsys.readouterr().out
    assert not (root / ".gitignore").exists()


# ---- serve ------------------------------------------------------------------------------------


@pytest.fixture
def served(monkeypatch):
    calls = []

    async def fake(engine, host, port, *, watch=True, open_browser=False, extra=None):
        calls.append(
            SimpleNamespace(engine=engine, host=host, port=port, watch=watch, open=open_browser)
        )

    monkeypatch.setattr(server, "serve", fake)
    return calls


SERVER_TOML = """
    [build]
    command = ["python", "{entry}"]
    [server]
    host = "127.0.0.2"
    port = 9001
"""


def test_serve_defaults_come_from_the_config(project, monkeypatch, served):
    root = project(toml=SERVER_TOML).root
    monkeypatch.chdir(root)
    assert main(["serve"]) == 0
    (call,) = served
    assert (call.host, call.port, call.watch, call.open) == ("127.0.0.2", 9001, True, False)
    assert call.engine.config.root == root
    assert call.engine.read_only is False
    assert call.engine.store.directory == root / ".cadwatch"


def test_serve_overrides(project, monkeypatch, served, tmp_path):
    root = project(toml=SERVER_TOML).root
    monkeypatch.chdir(root)
    args = [
        "serve",
        "--host",
        "0.0.0.0",
        "--port",
        "8000",
        "--open",
        "--store",
        str(tmp_path / "s"),
    ]
    assert main(args) == 0
    (call,) = served
    assert (call.host, call.port, call.watch, call.open) == ("0.0.0.0", 8000, True, True)
    assert call.engine.store.directory == tmp_path / "s"


def test_serve_finds_the_root_from_a_subdirectory(project, monkeypatch, served):
    root = project(files={"parts/deep/a.py": ""}).root
    monkeypatch.chdir(root / "parts" / "deep")
    assert main(["serve"]) == 0
    assert served[0].engine.config.root == root
    assert served[0].engine.store.directory == root / ".cadwatch"


def test_serve_no_watch_is_read_only_and_needs_no_config(tmp_path, monkeypatch, served):
    (tmp_path / ".cadwatch").mkdir()
    monkeypatch.chdir(tmp_path)
    assert main(["serve", "--no-watch"]) == 0
    (call,) = served
    assert call.watch is False
    assert call.engine.read_only is True
    assert (call.host, call.port) == ("127.0.0.1", 7878)


def test_serve_no_watch_needs_an_existing_store(tmp_path, monkeypatch, served, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["serve", "--no-watch", "--store", "nope"]) == 1
    assert "cadwatch: no snapshot store at nope" in capsys.readouterr().err
    assert served == []


def test_serve_reports_config_errors(tmp_path, monkeypatch, served, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["serve"]) == 1
    assert "cadwatch init" in capsys.readouterr().err
    (tmp_path / "cadwatch.toml").write_text("[build]\njobs = 0\n")
    assert main(["serve"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: cadwatch.toml: [build].jobs") and "Traceback" not in err
    assert served == []


@pytest.mark.parametrize(
    "raised, status", [(OSError("port 7878 is already in use"), 1), (KeyboardInterrupt(), 0)]
)
def test_serve_errors_and_ctrl_c(project, monkeypatch, capsys, raised, status):
    async def fake(*args, **kwargs):
        raise raised

    monkeypatch.setattr(server, "serve", fake)
    monkeypatch.chdir(project().root)
    assert main(["serve"]) == status
    err = capsys.readouterr().err
    assert err == ("cadwatch: port 7878 is already in use\n" if status else "")


def test_serve_rejects_a_bad_port(project, monkeypatch, served, capsys):
    monkeypatch.chdir(project().root)
    assert main(["serve", "--port", "70000"]) == 2
    assert "--port" in capsys.readouterr().err
    assert served == []


# ---- demo, replay-git -------------------------------------------------------------------------


@pytest.fixture
def recorder(monkeypatch):
    def install(module, status=0):
        calls = []

        def fake(**kwargs):
            calls.append(kwargs)
            return status

        monkeypatch.setattr(module, "run", fake)
        return calls

    return install


def test_demo_wiring(recorder, tmp_path):
    calls = recorder(demo)
    assert main(["demo"]) == 0
    assert calls[-1] == dict(
        speed=1.0, export=None, host="127.0.0.1", port=7878, open_browser=False
    )
    args = [
        "demo",
        "--speed",
        "2.5",
        "--export-fixtures",
        str(tmp_path),
        "--port",
        "9000",
        "--open",
    ]
    assert main(args) == 0
    assert calls[-1] == dict(
        speed=2.5, export=tmp_path, host="127.0.0.1", port=9000, open_browser=True
    )


def test_demo_passes_the_status_through(recorder):
    recorder(demo, status=3)
    assert main(["demo"]) == 3


def test_demo_ctrl_c_during_an_export_is_not_success(monkeypatch, tmp_path):
    def interrupted(**kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(demo, "run", interrupted)
    assert main(["demo", "--export-fixtures", str(tmp_path / "fx")]) == 130


@pytest.mark.parametrize("speed", ["0", "-1", "nan", "fast"])
def test_demo_rejects_a_bad_speed(recorder, capsys, speed):
    calls = recorder(demo)
    assert main(["demo", "--speed", speed]) == 2
    assert "--speed" in capsys.readouterr().err
    assert calls == []


def test_replay_git_wiring(recorder, project, monkeypatch, tmp_path):
    calls = recorder(gitreplay)
    root = project(files={"parts/a.py": ""}).root
    monkeypatch.chdir(root / "parts")
    assert main(["replay-git"]) == 0
    assert calls[-1] == dict(
        root=root, rev_range=None, max_commits=50, store_dir=root / ".cadwatch-replay"
    )
    assert main(["replay-git", "main~3..main", "--max", "5", "--store", str(tmp_path / "r")]) == 0
    assert calls[-1] == dict(
        root=root, rev_range="main~3..main", max_commits=5, store_dir=tmp_path / "r"
    )


@pytest.mark.parametrize("value", ["0", "-2", "many"])
def test_replay_git_rejects_a_bad_max(recorder, capsys, value):
    calls = recorder(gitreplay)
    assert main(["replay-git", "--max", value]) == 2
    assert "--max" in capsys.readouterr().err
    assert calls == []


# ---- note -------------------------------------------------------------------------------------


class NotesHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.requests.append(
            {"path": self.path, "type": self.headers["Content-Type"], "body": json.loads(body)}
        )
        status, payload = self.server.reply
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep stderr clean for the assertions
        pass


@pytest.fixture
def notes_server():
    httpd = http.server.HTTPServer(("127.0.0.1", 0), NotesHandler)
    httpd.requests = []
    httpd.reply = (201, {"attached_to": "next"})
    threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def server_json(root: Path, host: str, port) -> None:
    write(
        root,
        {".cadwatch/server.json": json.dumps({"pid": os.getpid(), "host": host, "port": port})},
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0", "", "localhost"])
def test_note_posts_to_the_running_server(project, monkeypatch, capsys, notes_server, host):
    root = project(files={"parts/a.py": ""}).root
    server_json(root, host, notes_server.server_address[1])
    monkeypatch.chdir(root / "parts")
    assert main(["note", "  Adding M3 holes  "]) == 0
    assert capsys.readouterr() == ("", "")
    assert notes_server.requests == [
        {
            "path": "/api/notes",
            "type": "application/json",
            "body": {"text": "Adding M3 holes", "author": "agent"},
        }
    ]
    assert main(["note", "x" * 2000, "--author", "ada"]) == 0
    assert notes_server.requests[-1]["body"] == {"text": "x" * 2000, "author": "ada"}


def test_note_without_a_server(project, monkeypatch, capsys):
    root = project().root
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    assert capsys.readouterr().err == (
        f"cadwatch: no cadwatch server that builds is running for {root} (a --no-watch server "
        "takes no notes); start one with: cadwatch serve (for a server started with --store DIR, "
        "pass the same --store DIR to note)\n"
    )


def test_note_sends_to_the_ipv6_loopback_for_a_server_on_every_ipv6_address(
    project, monkeypatch, capsys
):
    with socket.socket() as s:  # a port nothing listens on: only the URL tried matters here
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    root = project().root
    server_json(root, "::", port)  # the server binds "::" IPv6-only
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    assert f"http://[::1]:{port}/api/notes" in capsys.readouterr().err


def test_note_store_finds_a_server_started_with_store(
    project, monkeypatch, capsys, notes_server, tmp_path
):
    root = project().root
    server_json(tmp_path / "elsewhere", "127.0.0.1", notes_server.server_address[1])
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    assert "--store" in capsys.readouterr().err
    assert main(["note", "hello", "--store", str(tmp_path / "elsewhere" / ".cadwatch")]) == 0
    assert [r["body"]["text"] for r in notes_server.requests] == ["hello"]


@pytest.mark.parametrize("host", ["attacker.example", "127.0.0.1:1/steal?", "[::1]", "a\x1b[2J"])
def test_note_sends_only_to_localhost_or_an_ip_address(project, monkeypatch, capsys, host):
    root = project().root
    server_json(root, host, 80)
    monkeypatch.chdir(root)
    assert main(["note", "secret plan"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: ") and "only sends to localhost or an IP address" in err
    assert "\x1b" not in err


def test_note_with_a_stale_server_file(project, monkeypatch, capsys):
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    root = project().root
    server_json(root, "127.0.0.1", port)
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: ") and "stale" in err


def test_note_when_something_else_holds_the_port(project, monkeypatch, capsys):
    listener = socket.create_server(("127.0.0.1", 0))

    def answer_garbage():
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"garbage\r\n\r\n")

    threading.Thread(target=answer_garbage, daemon=True).start()
    root = project().root
    server_json(root, "127.0.0.1", listener.getsockname()[1])
    monkeypatch.chdir(root)
    try:
        assert main(["note", "hello"]) == 1
    finally:
        listener.close()
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: ") and "may be stale" in err


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        '{"host": "127.0.0.1"}',
        '{"host": 1, "port": 2}',
        *(f'{{"host": "127.0.0.1", "port": {p}}}' for p in ("true", "0", "70000", '"80"')),
        "[1]",
        "[" * 100_000,  # RecursionError
    ],
)
def test_note_with_a_broken_server_file(project, monkeypatch, capsys, content):
    root = project().root
    write(root, {".cadwatch/server.json": content})
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    assert capsys.readouterr().err.startswith("cadwatch: cannot read ")


@pytest.mark.parametrize(
    "reply, shown",
    [
        (
            (400, {"error": "bad_request", "message": "text must be 1 to 2000 characters"}),
            "text must be 1 to 2000 characters",
        ),
        ((500, b"<html>oops</html>"), "HTTP 500"),
        ((400, {"message": "\x1b]0;PWNED\x07\x1b[31mfake"}), "?]0;PWNED??[31mfake"),
        ((400, {"message": ["not", "a", "string"]}), "['not', 'a', 'string']"),
    ],
)
def test_note_shows_the_server_error(project, monkeypatch, capsys, notes_server, reply, shown):
    root = project().root
    server_json(root, "127.0.0.1", notes_server.server_address[1])
    notes_server.reply = reply
    monkeypatch.chdir(root)
    assert main(["note", "hello"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("cadwatch: ") and shown in err
    assert "\x1b" not in err and "\x07" not in err


@pytest.mark.parametrize("text, shown", [("   ", "empty"), ("x" * 2001, "2000")])
def test_note_checks_the_text_before_sending(
    project, monkeypatch, capsys, notes_server, text, shown
):
    root = project().root
    server_json(root, "127.0.0.1", notes_server.server_address[1])
    monkeypatch.chdir(root)
    assert main(["note", text]) == 1
    assert shown in capsys.readouterr().err
    assert notes_server.requests == []


# ---- agent-snippet ----------------------------------------------------------------------------


def test_agent_snippet(capsys):
    assert main(["agent-snippet"]) == 0
    out = capsys.readouterr().out
    for needle in (
        "cadwatch note",
        "show(",
        "step(",
        "from cadwatch_capture import",
        "ImportError",
    ):
        assert needle in out
    assert "\x1b" not in out
    assert 20 <= len(out.splitlines()) <= 40
