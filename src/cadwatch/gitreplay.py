"""`cadwatch replay-git`: rebuild a project's git history into a separate store.

Each selected commit's files are exported with `git archive` into one reused temporary directory
and built there by one Engine, so stale parts and carried-over entries behave as in live use. Only
git plumbing that reads the repository is used: the user's working tree, index and HEAD are never
touched.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .config import CONFIG_FILE, Config, ConfigError, load_config
from .engine import Engine, iso
from .store import Store

# With -z every field ends with a NUL: per commit record (a merge gets one per parent, because of
# -m) four fields, then the changed paths, the first one after a newline. The leading NUL puts an
# empty field before each record. Subjects, author names and paths may hold any byte but NUL, so
# records are found by field position, never by a marker byte.
LOG_FORMAT = "--format=%x00%H%x00%at%x00%an%x00%s"


class GitError(Exception):
    """A git command failed; str(e) is git's own message."""


def run(root: Path, rev_range: str | None, max_commits: int, store_dir: Path) -> int:
    """Build every commit in the range that touched watched paths, oldest first, into store_dir.
    Returns the exit status. Never touches the user's working tree or index.

    rev_range is anything git rev-list accepts; None means the whole history of HEAD.
    max_commits keeps only the newest N of the selected commits; 0 or None keeps them all.
    """
    root = Path(root).resolve()
    rev = rev_range or "HEAD"
    try:
        config = load_config(root)
    except ConfigError as e:
        return _fail(str(e))
    if not shutil.which("git"):
        return _fail("git was not found on PATH; replay-git needs it")
    try:
        _git(root, "rev-parse", "--git-dir")
    except GitError as e:
        return _fail(f"{root} is not in a git repository ({e})")
    try:
        log = _git(
            root, "log", "--reverse", "--topo-order", "-z", "-m", "--root", "--no-renames",
            "--relative", "--name-only", "--no-color", "--no-show-signature", LOG_FORMAT,
            "--end-of-options", rev, "--",
        )  # fmt: skip
    except GitError as e:
        return _fail(f"invalid revision range {rev!r}: {e}")
    commits = _select(log, config)
    if not commits:
        return _fail(f"no commit in {rev} changed a watched file ({', '.join(config.watch_paths)})")
    if max_commits and max_commits > 0:
        commits = commits[-max_commits:]

    try:
        store = Store(store_dir)
    except OSError as e:
        return _fail(f"cannot use {store_dir} as the replay store: {e}")
    if store.latest_seq:
        return _fail(
            f"{store_dir} already holds snapshots: remove it, "
            "or choose another directory with --store"
        )
    base = Path(tempfile.mkdtemp(prefix="cadwatch-replay-")).resolve()
    try:
        replayed = asyncio.run(_replay(config, store, commits, base / "tree"))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    if not replayed:
        return _fail("no commit could be replayed")
    where = Path(store_dir).resolve()
    try:  # serve resolves --store against the current directory, which may be below root
        shown = os.path.relpath(where) if where.is_relative_to(root) else str(store_dir)
    except ValueError:  # Windows: the current directory is on another drive
        shown = str(where)
    print(f"cadwatch serve --store {shlex.quote(shown)} --no-watch")
    return 0


def _fail(message: str) -> int:
    print(f"cadwatch: {message}", file=sys.stderr)
    return 1


def _git(root: Path, *args: str, stdout=subprocess.PIPE) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(root), *args],
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.PIPE,
    )
    if done.returncode:
        raise GitError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return done.stdout


def _select(log: bytes, config: Config) -> list[tuple[dict, list[str]]]:
    """The commits of a `git log` (LOG_FORMAT) that changed watched files, oldest first, each with
    those files."""
    found: dict[str, tuple[dict, set]] = {}
    fields = os.fsdecode(log).split("\0")
    i = 1  # fields[0] is the empty field before the first record
    while i < len(fields):
        sha, at, author, subject = fields[i : i + 4]
        end = fields.index("", i + 4)  # a path is never empty
        date = iso(datetime.fromtimestamp(int(at), timezone.utc))
        commit = {"sha": sha, "subject": subject, "author": author, "date": date}
        files = found.setdefault(sha, (commit, set()))[1]
        files.update(n for n in "\0".join(fields[i + 4 : end]).removeprefix("\n").split("\0") if n)
        i = end + 1
    watched = [(c, sorted(f for f in names if config.is_watched(f))) for c, names in found.values()]
    return [(c, files) for c, files in watched if files]


async def _replay(config: Config, store: Store, commits: list, tree: Path) -> int:
    """Build each commit in tree with one Engine; returns how many became snapshots."""
    engine = Engine(config, store)
    replayed = 0
    for i, (commit, files) in enumerate(commits, 1):
        _progress(f"[{i}/{len(commits)}] {commit['sha'][:7]} {commit['subject']} ", end="")
        try:
            _export(config.root, commit["sha"], tree)
        except GitError as e:
            _progress(f"-> skipped: git archive failed: {e}")
            continue
        engine.config = dataclasses.replace(config, root=tree)
        if (tree / CONFIG_FILE).is_file():
            try:
                engine.config = load_config(tree)
            except ConfigError as e:
                _progress(f"(ignoring its invalid {e}) ", end="")
        subject = commit["subject"]
        # build adds every entry whose source differs from the last snapshot, and builds them all
        # when a shared (non-entry) file differs, or on the first commit, where every file is new
        done = await engine.build(
            "git",
            files=files,
            entries=files,
            commit=commit,
            notes=[{"at": commit["date"], "author": commit["author"], "text": subject}]
            if subject
            else [],
        )
        replayed += 1
        _progress("-> ok" if done["status"] == "ok" else f"-> error: {done['error_summary']}")
    return replayed


def _progress(text: str, end: str = "\n") -> None:
    # commit subjects and error messages come from the repository: no terminal control characters
    text = "".join(c if c.isprintable() else "?" for c in text)
    print(text, end=end, file=sys.stderr, flush=True)


def _export(root: Path, sha: str, tree: Path) -> None:
    """Replace tree's contents with the commit's files. Run from root, git archive exports only
    root's subdirectory of the repository, with paths relative to it."""
    # shortcut: git archive honours export-ignore and export-subst, leaves out submodules and gives
    # Git LFS pointer files, not their content; switch to git worktree add if replays need those.
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir()
    with tempfile.TemporaryFile() as tar:
        _git(root, "archive", "--format=tar", "--end-of-options", sha, stdout=tar)
        tar.seek(0)
        with tarfile.open(fileobj=tar) as archive:
            _extract(archive, str(tree))


def _extract(archive: tarfile.TarFile, dest: str) -> None:
    """Extract into dest (a resolved path), leaving out anything that would land outside it."""
    if hasattr(tarfile, "data_filter"):  # 3.12+, and late 3.10 and 3.11 patch releases
        archive.extractall(dest, filter=_data_or_skip)
        return
    for member in archive:  # one at a time, so each check sees the links extracted before it
        if _inside(member, dest):
            archive.extract(member, dest)


def _data_or_skip(member: tarfile.TarInfo, dest: str) -> tarfile.TarInfo | None:
    try:
        return tarfile.data_filter(member, dest)
    except tarfile.FilterError:  # say, a committed symlink out of the project: leave it out
        return None


def _inside(member: tarfile.TarInfo, dest: str) -> bool:
    """What filter="data" checks, for Pythons without it: only files, directories and symlinks,
    and neither the member nor a link target may resolve outside dest."""
    if not (member.isfile() or member.isdir() or member.issym()):
        return False
    paths = [os.path.join(dest, member.name)]
    if member.issym():
        paths.append(os.path.join(dest, os.path.dirname(member.name), member.linkname))
    return all(os.path.commonpath([dest, os.path.realpath(p)]) == dest for p in paths)
