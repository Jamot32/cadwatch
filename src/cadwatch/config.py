"""cadwatch.toml: loading, defaults, validation, and the glob matching everything else uses.

File layout and defaults (see prompts/backend-fable.md, "Configuration"):

    [project] name            default: the root directory's name
    [watch]   paths           default: the [build].entries globs (so the entries are watched)
              ignore          default []
              debounce_ms     default 400
    [build]   entries         default ["parts/*.py"]; an item starting with "!" excludes the
                              files it matches, as in .gitignore: ["parts/*.py", "!parts/common.py"]
              command         default ["python", "{entry}"]
              timeout_s       default 120
              jobs            default 2
    [capture] outputs         default []
    [store]   max_snapshots   default 1000
    [server]  host            default "127.0.0.1"
              port            default 7878

Validation (ConfigError, with a message naming the key): unknown top-level tables or keys are
errors (typos must not pass silently); wrong types; debounce_ms < 0; timeout_s <= 0; jobs < 1;
max_snapshots < 1; port outside 1..65535; empty command; entries without a plain (non-"!") glob;
a glob that is absolute, has a trailing "/" or an empty, "." or ".." segment, or contains a
backslash (for a "!" item, the pattern after the "!"). "!" means nothing special anywhere else.

Paths everywhere are relative to the root, posix style ("parts/bracket.py"), on every OS.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

CONFIG_FILE = "cadwatch.toml"

# Always ignored, on top of [watch].ignore and the capture.outputs globs.
ALWAYS_IGNORE = (
    ".cadwatch/**",
    ".cadwatch-replay/**",
    ".git/**",
    "__pycache__",
    "*.pyc",
    "*.swp",
    "*~",
    ".#*",
    # not in the brief, but a "**/*.py" watch glob must never swallow an environment
    ".venv",
    "node_modules",
    "site-packages",
)


class ConfigError(ValueError):
    """cadwatch.toml is missing or invalid. str(e) is a message fit to print to the user."""


def match_glob(pattern: str, path: str) -> bool:
    """Whole-path glob match on posix-style relative paths, the same on every Python version.

    "**" as a full segment matches zero or more directories, so "parts/**/*.py" matches both
    "parts/a.py" and "parts/x/y/a.py". "*" and "?" never cross a "/". "[seq]" as in fnmatch.
    Case-sensitive. The match is anchored at both ends: "*.py" matches "a.py", not "parts/a.py".
    """
    return _match(pattern.split("/"), path.split("/"))


def _match(pat: list[str], segs: list[str]) -> bool:
    if not pat:
        return not segs
    if pat[0] == "**":
        return any(_match(pat[1:], segs[i:]) for i in range(len(segs) + 1))
    return bool(segs) and fnmatchcase(segs[0], pat[0]) and _match(pat[1:], segs[1:])


def is_ignored(path: str, patterns) -> bool:
    """True when an ignore pattern covers `path`.

    A pattern with a "/" is matched with match_glob against the whole path and against each of its
    parent directories, so "parts/tmp" ignores everything under that directory, as in gitignore. A
    pattern without one ("__pycache__", "*.pyc", ".venv") is matched against every single segment
    of the path, so it ignores a file or a whole directory of that name at any depth.
    """
    segs = path.split("/")
    prefixes = ["/".join(segs[:n]) for n in range(1, len(segs) + 1)]
    return any(
        any(match_glob(p, x) for x in prefixes)
        if "/" in p
        else any(fnmatchcase(s, p) for s in segs)
        for p in patterns
    )


@dataclass(frozen=True)
class Config:
    root: Path  # absolute and resolved
    name: str
    watch_paths: tuple[str, ...]
    ignore: tuple[str, ...]  # [watch].ignore + ALWAYS_IGNORE + outputs
    debounce_ms: int
    entry_globs: tuple[str, ...]  # the plain [build].entries globs
    entry_excludes: tuple[str, ...]  # the "!" ones, without the "!"
    command: tuple[str, ...]
    timeout_s: float
    jobs: int
    outputs: tuple[str, ...]
    max_snapshots: int
    host: str
    port: int

    def is_watched(self, rel: str) -> bool:
        """Pure path test, no disk access: matches a watch path or an entry glob and is not
        ignored."""
        globs = self.watch_paths + self.entry_globs
        return any(match_glob(g, rel) for g in globs) and not is_ignored(rel, self.ignore)

    def is_entry(self, rel: str) -> bool:
        """Pure path test: matches an entry glob, no "!" entry glob, and is not ignored. True for a
        deleted entry too. A "!" file that is still watched is a shared module."""
        return (
            any(match_glob(g, rel) for g in self.entry_globs)
            and not any(match_glob(g, rel) for g in self.entry_excludes)
            and not is_ignored(rel, self.ignore)
        )

    def watched_files(self) -> list[str]:
        """Existing files for which is_watched() holds, sorted.

        Walks the root once and does not descend into ignored directories.
        """
        return self._walk(self.ignore, self.is_watched)

    def entries(self) -> list[str]:
        """Existing files for which is_entry() holds, sorted. Always a subset of watched_files()."""
        return [rel for rel in self.watched_files() if self.is_entry(rel)]

    def output_files(self) -> list[str]:
        """Existing files matching a capture.outputs glob, sorted (these are otherwise ignored)."""
        if not self.outputs:
            return []
        # not the user's ignore list: the brief's own example ignores "**/out/**" and captures out/
        return self._walk(
            ALWAYS_IGNORE,
            lambda rel: (
                any(match_glob(g, rel) for g in self.outputs) and not is_ignored(rel, ALWAYS_IGNORE)
            ),
        )

    def _walk(self, prune, keep) -> list[str]:
        # shortcut: walks the whole root minus pruned directories on every call; start from the
        # globs' literal base directories if large unwatched trees make builds slow.
        found = []
        for top, dirs, names in os.walk(self.root):
            base = Path(top).relative_to(self.root).as_posix()
            prefix = "" if base == "." else base + "/"
            dirs[:] = [d for d in dirs if not is_ignored(prefix + d, prune)]
            found += [prefix + n for n in names if keep(prefix + n)]
        return sorted(found)


def default_config(root: Path) -> Config:
    """The configuration of an empty cadwatch.toml."""
    return _parse(root.resolve(), {})


def load_config(root: Path, *, required: bool = True) -> Config:
    """Read root/cadwatch.toml.

    Missing file: ConfigError telling the user to run `cadwatch init`, or default_config(root)
    when required is False. Uses tomllib, or tomli on Python 3.10.
    """
    root = root.resolve()
    try:
        text = (root / CONFIG_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        if required:
            raise ConfigError(
                f"no {CONFIG_FILE} in {root}: run `cadwatch init` there to create one"
            ) from None
        return default_config(root)
    except ValueError as e:  # not UTF-8
        raise ConfigError(f"{CONFIG_FILE}: {e}") from e
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{CONFIG_FILE}: {e}") from e
    return _parse(root, data)


_KEYS = {
    "project": ("name",),
    "watch": ("paths", "ignore", "debounce_ms"),
    "build": ("entries", "command", "timeout_s", "jobs"),
    "capture": ("outputs",),
    "store": ("max_snapshots",),
    "server": ("host", "port"),
}
_GLOBS = "list of relative globs like 'parts/*.py' (no leading or trailing '/', no '..', no '\\')"


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)  # bool is an int subclass


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(s, str) for s in v)


def _globs(v) -> bool:
    # an empty segment means an absolute path, a trailing "/" or "//": none can match a rel path
    return _strs(v) and not any(
        "\\" in g or {"", ".", ".."} & set(g.split("/")) or PureWindowsPath(g).drive for g in v
    )


def _parse(root: Path, data: dict) -> Config:
    for table, keys in data.items():
        if table not in _KEYS:
            raise ConfigError(f"{CONFIG_FILE}: unknown table [{table}]")
        if not isinstance(keys, dict):
            raise ConfigError(f"{CONFIG_FILE}: [{table}] must be a table")
        for key in keys:
            if key not in _KEYS[table]:
                known = ", ".join(_KEYS[table])
                raise ConfigError(f"{CONFIG_FILE}: unknown key [{table}].{key} (known: {known})")

    def get(table: str, key: str, default, ok, what: str):
        value = data.get(table, {}).get(key, default)
        if not ok(value):
            raise ConfigError(f"{CONFIG_FILE}: [{table}].{key} must be {what}")
        return value

    entries = get(
        "build",
        "entries",
        ["parts/*.py"],
        lambda v: (
            _strs(v)
            and _globs([g.removeprefix("!") for g in v])
            and any(not g.startswith("!") for g in v)
        ),
        "a " + _GLOBS + ", at least one of them without a leading '!' (which excludes)",
    )
    excludes = tuple(g[1:] for g in entries if g.startswith("!"))
    entries = tuple(g for g in entries if not g.startswith("!"))
    outputs = tuple(get("capture", "outputs", [], _globs, "a " + _GLOBS))
    ignore = tuple(get("watch", "ignore", [], _globs, "a " + _GLOBS))
    return Config(
        root=root,
        name=get("project", "name", root.name, lambda v: isinstance(v, str), "a string"),
        watch_paths=tuple(get("watch", "paths", list(entries), _globs, "a " + _GLOBS)),
        ignore=ignore + ALWAYS_IGNORE + outputs,
        debounce_ms=get(
            "watch", "debounce_ms", 400, lambda v: _int(v) and v >= 0, "an integer >= 0"
        ),
        entry_globs=entries,
        entry_excludes=excludes,
        command=tuple(
            get(
                "build",
                "command",
                ["python", "{entry}"],
                lambda v: _strs(v) and v and v[0],
                "a non-empty list of strings, starting with the program",
            )
        ),
        timeout_s=float(
            get(
                "build",
                "timeout_s",
                120,
                # v > 0 is False for nan too
                lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0,
                "a number > 0",
            )
        ),
        jobs=get("build", "jobs", 2, lambda v: _int(v) and v >= 1, "an integer >= 1"),
        outputs=outputs,
        max_snapshots=get(
            "store", "max_snapshots", 1000, lambda v: _int(v) and v >= 1, "an integer >= 1"
        ),
        # an empty host would make the server listen on every interface
        host=get(
            "server", "host", "127.0.0.1", lambda v: isinstance(v, str) and v, "a non-empty string"
        ),
        port=get(
            "server",
            "port",
            7878,
            lambda v: _int(v) and 1 <= v <= 65535,
            "an integer from 1 to 65535",
        ),
    )
