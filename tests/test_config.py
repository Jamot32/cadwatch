"""Configuration: defaults, validation, glob matching and the file walks."""

from __future__ import annotations

import os
import re
import sys
import textwrap
from pathlib import Path

import pytest

from cadwatch import config
from cadwatch.config import (
    ALWAYS_IGNORE,
    ConfigError,
    default_config,
    is_ignored,
    load_config,
    match_glob,
)


def load(root, text):
    (root / "cadwatch.toml").write_text(textwrap.dedent(text))
    return load_config(root)


def test_empty_file_gives_the_defaults(tmp_path):
    cfg = load(tmp_path, "")
    assert cfg == default_config(tmp_path)
    assert cfg.root == tmp_path.resolve()
    assert cfg.name == tmp_path.name
    assert cfg.watch_paths == ("parts/*.py",)
    assert cfg.ignore == ALWAYS_IGNORE
    assert cfg.debounce_ms == 400
    assert cfg.entry_globs == ("parts/*.py",)
    assert cfg.entry_excludes == ()
    assert cfg.command == ("python", "{entry}")
    assert cfg.timeout_s == 120.0 and isinstance(cfg.timeout_s, float)
    assert cfg.jobs == 2
    assert cfg.outputs == ()
    assert cfg.max_snapshots == 1000
    assert (cfg.host, cfg.port) == ("127.0.0.1", 7878)


def test_full_file(tmp_path):
    cfg = load(
        tmp_path,
        """
        [project]
        name = "my-parts"
        [watch]
        paths = ["parts/**/*.py"]
        ignore = ["**/out/**"]
        debounce_ms = 0
        [build]
        entries = ["parts/*.scad"]
        command = ["openscad", "-o", "out/{stem}.stl", "{entry}"]
        timeout_s = 0.5
        jobs = 1
        [capture]
        outputs = ["out/**/*.stl"]
        [store]
        max_snapshots = 1
        [server]
        host = "0.0.0.0"
        port = 65535
        """,
    )
    assert cfg.name == "my-parts"
    assert cfg.watch_paths == ("parts/**/*.py",)
    assert cfg.ignore == ("**/out/**", *ALWAYS_IGNORE, "out/**/*.stl")
    assert cfg.command == ("openscad", "-o", "out/{stem}.stl", "{entry}")
    assert (cfg.debounce_ms, cfg.timeout_s, cfg.jobs, cfg.max_snapshots) == (0, 0.5, 1, 1)
    assert (cfg.host, cfg.port) == ("0.0.0.0", 65535)


def test_watch_paths_default_to_the_entries(tmp_path):
    cfg = load(tmp_path, '[build]\nentries = ["cad/*.py", "x.py"]\n')
    assert cfg.watch_paths == cfg.entry_globs == ("cad/*.py", "x.py")


def test_root_is_resolved(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (real / "cadwatch.toml").write_text("")
    (tmp_path / "link").symlink_to(real)
    assert load_config(tmp_path / "link").root == real.resolve()


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="cadwatch init"):
        load_config(tmp_path)
    assert load_config(tmp_path, required=False) == default_config(tmp_path)


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("[wach]\npaths = []", "unknown table [wach]"),
        ('name = "x"', "unknown table [name]"),
        ("watch = 1", "[watch] must be a table"),
        ("[build]\njob = 2", "unknown key [build].job"),
        ("[project]\nname = 3", "[project].name"),
        ("[watch]\npaths = 'parts/*.py'", "[watch].paths"),
        ("[watch]\nignore = [1]", "[watch].ignore"),
        ("[watch]\ndebounce_ms = -1", "[watch].debounce_ms"),
        ("[watch]\ndebounce_ms = 1.5", "[watch].debounce_ms"),
        ("[build]\nentries = []", "[build].entries"),
        ("[build]\nentries = ['/abs/*.py']", "[build].entries"),
        ("[build]\nentries = ['../up/*.py']", "[build].entries"),
        ("[build]\nentries = ['parts/../x.py']", "[build].entries"),
        ("[build]\nentries = ['parts\\*.py']", "[build].entries"),
        ("[build]\nentries = ['C:/parts/*.py']", "[build].entries"),
        ("[build]\nentries = ['!parts/a.py']", "[build].entries"),  # only exclusions
        ("[build]\nentries = ['parts/*.py', '!']", "[build].entries"),
        ("[build]\nentries = ['parts/*.py', '!/abs.py']", "[build].entries"),
        ("[build]\nentries = ['parts/*.py', '!../x.py']", "[build].entries"),
        ("[build]\nentries = ['parts/*.py', '!C:/x.py']", "[build].entries"),
        ("[watch]\nignore = ['out/']", "[watch].ignore"),
        ("[build]\ncommand = []", "[build].command"),
        ("[build]\ncommand = ['']", "[build].command"),
        ("[build]\ncommand = 'python x.py'", "[build].command"),
        ("[build]\ncommand = ['python', 1]", "[build].command"),
        ("[build]\ntimeout_s = 0", "[build].timeout_s"),
        ("[build]\ntimeout_s = -5", "[build].timeout_s"),
        ("[build]\ntimeout_s = nan", "[build].timeout_s"),
        ("[build]\ntimeout_s = '10'", "[build].timeout_s"),
        ("[build]\ntimeout_s = true", "[build].timeout_s"),
        ("[build]\njobs = 0", "[build].jobs"),
        ("[build]\njobs = true", "[build].jobs"),
        ("[build]\njobs = '2'", "[build].jobs"),
        ("[capture]\noutputs = ['../out/*.stl']", "[capture].outputs"),
        ("[store]\nmax_snapshots = 0", "[store].max_snapshots"),
        ("[server]\nhost = ''", "[server].host"),
        ("[server]\nhost = 1", "[server].host"),
        ("[server]\nport = 0", "[server].port"),
        ("[server]\nport = 65536", "[server].port"),
        ("[server]\nport = '7878'", "[server].port"),
        ("[build\n", "cadwatch.toml: "),
    ],
)
def test_invalid(tmp_path, text, key):
    with pytest.raises(ConfigError, match=re.escape(key)) as e:
        load(tmp_path, text)
    assert str(e.value).startswith("cadwatch.toml: ")


def test_message_names_the_key(tmp_path):
    with pytest.raises(ConfigError) as e:
        load(tmp_path, "[build]\njobs = 0\n")
    assert str(e.value) == "cadwatch.toml: [build].jobs must be an integer >= 1"


def test_not_utf8(tmp_path):
    (tmp_path / "cadwatch.toml").write_bytes(b"[project]\nname = '\xff'\n")
    with pytest.raises(ConfigError, match="cadwatch.toml"):
        load_config(tmp_path)


def test_toml_parser_for_this_python():
    expected = "tomllib" if sys.version_info >= (3, 11) else "tomli"
    assert config.tomllib.__name__ == expected


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("parts/**/*.py", "parts/a.py", True),
        ("parts/**/*.py", "parts/x/y/a.py", True),
        ("parts/**/*.py", "lib/a.py", False),
        ("*.py", "a.py", True),
        ("*.py", "parts/a.py", False),
        ("**/*.py", "a.py", True),
        ("**/*.py", "x/y/a.py", True),
        ("parts/*.py", "parts/a.py", True),
        ("parts/*.py", "parts/x/a.py", False),
        ("[ab].py", "a.py", True),
        ("[ab].py", "c.py", False),
        ("?.py", "a.py", True),
        ("?.py", "ab.py", False),
        ("a?b", "a/b", False),
        ("*.PY", "a.py", False),
        ("**", "a/b/c", True),
        ("a/**", "a", True),
        ("a/**/b", "a/b", True),
        ("a/**/b", "a/x/y/b", True),
        ("a/**/b", "a/x/c", False),
        ("**/out/**", "out/a.stl", True),
        ("**/out/**", "x/out/y/a.stl", True),
        ("**/out/**", "output/a.stl", False),
    ],
)
def test_match_glob(pattern, path, expected):
    assert match_glob(pattern, path) is expected


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("__pycache__", "__pycache__", True),
        ("__pycache__", "parts/sub/__pycache__/a.cpython-312.pyc", True),
        ("__pycache__", "parts/pycache.py", False),
        ("*.pyc", "a/b/c.pyc", True),
        (".venv", "sub/.venv/lib/x.py", True),
        ("out/*.stl", "out/a.stl", True),
        ("out/*.stl", "x/out/a.stl", False),
        ("out/*.stl", "out/sub/a.stl", False),
        ("**/out/**", "a/b/out/c/d.stl", True),
        (".git/**", ".git", True),
        (".git/**", "sub/.git/config", False),
        ("parts/tmp", "parts/tmp/a.py", True),  # a directory pattern covers what is under it
        ("parts/tmp", "parts/tmpx/a.py", False),
        ("parts/*/gen", "parts/x/gen/deep/a.py", True),
    ],
)
def test_is_ignored(pattern, path, expected):
    assert is_ignored(path, (pattern,)) is expected


def test_always_ignore(project, monkeypatch):
    ignored = [
        ".cadwatch/snapshots/x.py",
        ".cadwatch-replay/x.py",
        ".git/hooks/x.py",
        "parts/__pycache__/a.py",
        "parts/a.pyc",
        "parts/.a.py.swp",
        "parts/a.py~",
        "parts/.#a.py",
        ".venv/lib/x.py",
        "sub/node_modules/pkg/x.py",
        "lib/site-packages/x.py",
    ]
    cfg = project(dict.fromkeys(["parts/a.py", *ignored], ""), toml='[watch]\npaths = ["**"]\n')
    assert not any(cfg.is_watched(rel) for rel in ignored)

    real_walk, visited = os.walk, []

    def spy(*args, **kwargs):
        for item in real_walk(*args, **kwargs):
            visited.append(item[0])
            yield item

    monkeypatch.setattr(os, "walk", spy)
    assert cfg.watched_files() == ["cadwatch.toml", "parts/a.py"]
    pruned = {".cadwatch", ".cadwatch-replay", ".git", ".venv", "node_modules", "site-packages"}
    rels = [Path(d).relative_to(cfg.root).as_posix() for d in visited]
    assert rels and not [r for r in rels if pruned & set(r.split("/"))]


def test_shared_module_and_entry(project):
    cfg = project({"parts/a.py": "", "parts/sub/helper.py": "", "lib/util.py": "", "notes.txt": ""})
    assert cfg.watched_files() == ["lib/util.py", "parts/a.py", "parts/sub/helper.py"]
    assert cfg.entries() == ["parts/a.py"]
    assert cfg.is_watched("lib/util.py") and not cfg.is_entry("lib/util.py")
    assert cfg.is_watched("parts/a.py") and cfg.is_entry("parts/a.py")
    assert not cfg.is_watched("notes.txt")
    assert cfg.is_entry("parts/deleted.py")


def test_entries_starting_with_bang_are_excluded_but_stay_watched(project):
    cfg = project(
        dict.fromkeys(["parts/a.py", "parts/common.py", "parts/__init__.py", "parts/x/b.py"], ""),
        toml='[build]\nentries = ["!parts/common.py", "parts/*.py", "!parts/__init__.py"]\n',
    )
    assert cfg.entry_globs == cfg.watch_paths == ("parts/*.py",)  # never a "!" item
    assert cfg.entry_excludes == ("parts/common.py", "parts/__init__.py")
    assert cfg.entries() == ["parts/a.py"]
    assert cfg.is_entry("parts/new.py") and not cfg.is_entry("parts/common.py")
    # a shared module: watched, so saving it rebuilds every entry
    assert cfg.watched_files() == ["parts/__init__.py", "parts/a.py", "parts/common.py"]


def test_entries_are_watched_even_outside_watch_paths(project):
    cfg = project(
        {"parts/a.py": "", "lib/u.py": "", "parts/old_b.py": ""},
        toml="""
        [watch]
        paths = ["lib/*.py"]
        ignore = ["parts/old_*.py"]
        [build]
        entries = ["parts/*.py"]
        """,
    )
    assert cfg.watched_files() == ["lib/u.py", "parts/a.py"]
    assert cfg.entries() == ["parts/a.py"]
    assert not cfg.is_entry("parts/old_b.py")


def test_outputs_are_ignored_for_watching_but_listed(project):
    files = ["parts/a.scad", "out/a.stl", "out/sub/b.stl", "stl/c.stl", "stl/c.stl~"]
    files += ["gen/x.stl", "gen/make.py"]
    cfg = project(
        dict.fromkeys(files, ""),
        toml="""
        [watch]
        paths = ["**"]
        ignore = ["**/out/**"]
        [build]
        entries = ["parts/*.scad"]
        [capture]
        outputs = ["out/**/*.stl", "stl/*", "gen/*.stl"]
        """,
    )
    assert cfg.output_files() == ["gen/x.stl", "out/a.stl", "out/sub/b.stl", "stl/c.stl"]
    # an outputs glob ignores its files, not the directory they are in
    assert cfg.watched_files() == ["cadwatch.toml", "gen/make.py", "parts/a.scad"]
    assert not cfg.is_watched("stl/c.stl")


def test_no_outputs(project):
    assert project({"out/a.stl": ""}).output_files() == []
