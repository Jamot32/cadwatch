"""git replay: real repositories built in tmp_path, replayed into a separate store."""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import types
from pathlib import Path

import pytest
import trimesh

import contract
from cadwatch import gitreplay
from cadwatch.store import Store

TOML = f"""
[watch]
paths = ["parts/**/*.py", "lib/**/*.py"]
[build]
entries = ["parts/*.py"]
command = [{sys.executable!r}, "{{entry}}"]
timeout_s = 20
"""
AUTHOR = "Zoë Tester"
SUBJECTS = [
    "Add part a",
    "Update the README",
    "Make a bigger",
    "Break a",
    "Fix a",
    "Add part b",
    "Tune the shared module",
]
REPLAYED = [s for s in SUBJECTS if s != "Update the README"]


def show(stl: str, name: str = "part") -> str:
    return f"from cadwatch_capture import show\nshow({stl!r}, name={name!r})\n"


def box(size: float) -> bytes:
    return trimesh.creation.box(extents=(size, size, size)).export(file_type="stl")


@pytest.fixture(autouse=True)
def git_env(tmp_path, monkeypatch):
    """Keep the user's git configuration (signing, hooks) and any enclosing repository out."""
    for key, value in {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "GIT_AUTHOR_NAME": AUTHOR,
        "GIT_AUTHOR_EMAIL": "zoe@example.com",
        "GIT_COMMITTER_NAME": "Committer",
        "GIT_COMMITTER_EMAIL": "committer@example.com",
    }.items():
        monkeypatch.setenv(key, value)
    # every temporary file of the replay lands here, so the tests can see it was cleaned up
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    return tmp


def git(cwd: Path, *args: str, **env: str) -> str:
    done = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        env={**os.environ, **env},
        capture_output=True,
        check=True,
    )
    return done.stdout.decode()


def commit(repo: Path, subject: str, files: dict, day: int) -> str:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    git(repo, "add", "-A")
    date = f"2026-03-{day:02d}T10:00:00+02:00"
    git(repo, "commit", "-q", "-m", subject, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return git(repo, "rev-parse", "HEAD").strip()


def init(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    return path


@pytest.fixture
def repo(tmp_path) -> tuple[Path, list[str]]:
    """The project at the top of a repository, one commit per SUBJECTS line, on 2026-03-01..07."""
    root = init(tmp_path / "repo")
    changes = [
        {
            "cadwatch.toml": TOML,
            ".gitignore": ".cadwatch-replay/\n",
            "README.md": "# demo\n",
            "lib/shared.py": "SIZE = 10\n",
            "meshes/a1.stl": box(10),
            "meshes/a2.stl": box(20),
            "meshes/b.stl": box(5),
            "parts/a.py": show("meshes/a1.stl", "a"),
        },
        {"README.md": "# demo\n\nMore words.\n"},
        {"parts/a.py": show("meshes/a2.stl", "a")},
        {"parts/a.py": "def broken(:\n"},
        {"parts/a.py": show("meshes/a2.stl", "a") + "# fixed\n"},
        {"parts/b.py": show("meshes/b.stl", "b")},
        {"lib/shared.py": "SIZE = 12\n"},
    ]
    days = enumerate(zip(SUBJECTS, changes, strict=True), 1)
    return root, [commit(root, subject, files, day) for day, (subject, files) in days]


def snapshots(store_dir: Path) -> list[dict]:
    store = Store(store_dir)
    found = [store.snapshot(seq) for seq in range(1, store.latest_seq + 1)]
    for snapshot in found:
        contract.check_snapshot(snapshot)
    return found


def built_entries(store_dir: Path) -> list[list[str]]:
    """The entries each build ran, from the "=== entry ===" headings of its log."""
    store = Store(store_dir)
    return [
        re.findall(r"^=== (.+) ===$", store.log(seq), re.M)
        for seq in range(1, store.latest_seq + 1)
    ]


def test_replays_the_commits_that_touched_watched_files(repo, git_env, capsys, monkeypatch):
    root, shas = repo
    monkeypatch.chdir(root)
    head = git(root, "rev-parse", "HEAD")
    assert git(root, "status", "--porcelain") == ""

    assert gitreplay.run(root, None, 0, root / ".cadwatch-replay") == 0

    snaps = snapshots(root / ".cadwatch-replay")
    commits = [s["trigger"]["commit"] for s in snaps]
    assert [c["subject"] for c in commits] == REPLAYED
    assert [c["sha"] for c in commits] == [shas[SUBJECTS.index(s)] for s in REPLAYED]
    assert {c["author"] for c in commits} == {AUTHOR}
    days = [day for day, s in enumerate(SUBJECTS, 1) if s in REPLAYED]
    assert [c["date"] for c in commits] == [f"2026-03-{d:02d}T08:00:00.000Z" for d in days]
    assert all(s["trigger"]["kind"] == "git" for s in snaps)
    assert [s["trigger"]["files"] for s in snaps] == [
        ["lib/shared.py", "parts/a.py"],
        ["parts/a.py"],
        ["parts/a.py"],
        ["parts/a.py"],
        ["parts/b.py"],
        ["lib/shared.py"],
    ]
    for snap, c in zip(snaps, commits, strict=True):
        assert snap["note"] == c["subject"]
        assert snap["notes"] == [{"at": c["date"], "author": AUTHOR, "text": c["subject"]}]

    # a changed entry rebuilds itself, a changed shared module everything
    a, b = "parts/a.py", "parts/b.py"
    assert built_entries(root / ".cadwatch-replay") == [[a], [a], [a], [a], [b], [a, b]]

    first, bigger, broken, fixed, with_b, tuned = snaps
    assert bigger["parts"][0]["hash"] != first["parts"][0]["hash"]
    assert broken["status"] == "error" and broken["error"]["type"] == "SyntaxError"
    assert [(p["name"], p["stale"]) for p in broken["parts"]] == [("a", True)]
    assert broken["parts"][0]["hash"] == bigger["parts"][0]["hash"]
    assert fixed["status"] == "ok" and not fixed["parts"][0]["stale"]
    assert fixed["parts"][0]["hash"] == bigger["parts"][0]["hash"]
    assert [p["name"] for p in with_b["parts"]] == ["a", "b"] and with_b["changed_parts"] == ["b"]
    assert tuned["status"] == "ok" and not tuned["geometry_changed"]

    out, err = capsys.readouterr()
    assert out == "cadwatch serve --store .cadwatch-replay --no-watch\n"
    lines = err.splitlines()
    assert lines[0] == f"[1/6] {shas[0][:7]} Add part a -> ok"
    assert lines[2].startswith(f"[3/6] {shas[3][:7]} Break a -> error: SyntaxError")

    # nothing of the user's checkout moved, and nothing is left in the temp directory
    assert git(root, "status", "--porcelain") == ""
    assert git(root, "rev-parse", "HEAD") == head
    assert git(root, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert list(git_env.iterdir()) == []


def test_max_keeps_the_newest_and_local_changes_survive(repo, tmp_path, capsys):
    root, _ = repo
    (root / "parts/a.py").write_text("# my uncommitted edit\n")
    (root / "README.md").write_text("staged\n")
    git(root, "add", "README.md")
    status = git(root, "status", "--porcelain")
    store = tmp_path / "elsewhere" / "replay"

    assert gitreplay.run(root, None, 2, store) == 0

    assert [s["note"] for s in snapshots(store)] == REPLAYED[-2:]
    # the first replayed commit ("Add part b") builds everything, not only what it changed
    assert built_entries(store)[0] == ["parts/a.py", "parts/b.py"]
    assert capsys.readouterr().out == f"cadwatch serve --store {store} --no-watch\n"
    assert git(root, "status", "--porcelain") == status
    assert (root / "parts/a.py").read_text() == "# my uncommitted edit\n"
    assert git(root, "diff", "--cached", "--name-only") == "README.md\n"


@pytest.mark.parametrize(
    ("rev_range", "expected"),
    [("HEAD~2..HEAD", REPLAYED[-2:]), ("HEAD~5", ["Add part a"])],
)
def test_revision_ranges(repo, tmp_path, rev_range, expected):
    root, _ = repo
    assert gitreplay.run(root, rev_range, 0, tmp_path / "replay") == 0
    assert [s["note"] for s in snapshots(tmp_path / "replay")] == expected


def test_project_in_a_subdirectory_with_unusual_names(tmp_path, capsys, monkeypatch):
    top = init(tmp_path / "top")
    sub = "sub dir/projé"
    commit(
        top,
        "Add the project",
        {
            f"{sub}/cadwatch.toml": TOML,
            f"{sub}/meshes/x.stl": box(10),
            f"{sub}/meshes/y.stl": box(20),
            f"{sub}/parts/ä b.py": show("meshes/x.stl"),
            "other/notes.txt": "one",
        },
        1,
    )
    commit(top, "Outside the project only", {"other/notes.txt": "two"}, 2)
    broken_toml = {f"{sub}/cadwatch.toml": TOML + "[bogus]\n"}
    commit(top, "Grow ä b", {**broken_toml, f"{sub}/parts/ä b.py": show("meshes/y.stl")}, 3)
    repaired = {f"{sub}/cadwatch.toml": TOML, f"{sub}/parts/ä b.py": show("meshes/y.stl") + "#\n"}
    commit(top, "Repair the config", repaired, 4)
    root = top / sub
    monkeypatch.chdir(root / "parts")  # replay-git finds the project from any directory in it

    assert gitreplay.run(root, None, 0, root / ".cadwatch-replay") == 0

    snaps = snapshots(root / ".cadwatch-replay")
    assert [s["note"] for s in snaps] == ["Add the project", "Grow ä b", "Repair the config"]
    assert [s["trigger"]["files"] for s in snaps] == [["parts/ä b.py"]] * 3
    assert [f["path"] for f in snaps[1]["files"]] == ["parts/ä b.py"]
    assert all(s["status"] == "ok" for s in snaps) and snaps[1]["changed_parts"] == ["part"]
    out, err = capsys.readouterr()
    assert out == "cadwatch serve --store ../.cadwatch-replay --no-watch\n"  # from parts/
    # a commit's broken cadwatch.toml gives way to the current one
    assert "Grow ä b (ignoring its invalid cadwatch.toml: unknown table [bogus]) -> ok" in err


def test_branches_and_merges(tmp_path):
    root = init(tmp_path / "repo")
    stls = {f"meshes/{n}.stl": box(s) for n, s in [("a1", 10), ("a2", 20), ("b1", 5), ("b2", 8)]}
    a, b = "parts/a.py", "parts/b.py"
    start = {
        "cadwatch.toml": TOML,
        **stls,
        a: show("meshes/a1.stl", "a"),
        b: show("meshes/b1.stl", "b"),
    }
    commit(root, "Start", start, 1)
    git(root, "checkout", "-q", "-b", "side")
    commit(root, "Grow b on a branch", {b: show("meshes/b2.stl", "b")}, 2)
    git(root, "checkout", "-q", "main")
    commit(root, "Grow a on main", {a: show("meshes/a2.stl", "a")}, 3)
    date = "2026-03-04T10:00:00+02:00"
    git(root, "merge", "-q", "--no-ff", "-m", "Merge", "side", GIT_COMMITTER_DATE=date)

    assert gitreplay.run(root, None, 0, tmp_path / "replay") == 0

    snaps = snapshots(tmp_path / "replay")
    shas = [s["trigger"]["commit"]["sha"] for s in snaps]
    assert len(shas) == len(set(shas)) == 4
    assert snaps[-1]["note"] == "Merge" and snaps[-1]["trigger"]["files"] == [a, b]
    # consecutive commits can sit on different branches: every entry whose source differs from
    # the previous snapshot must be rebuilt, or its parts would not match its source
    for snap, built in zip(snaps[1:], built_entries(tmp_path / "replay")[1:], strict=True):
        changed = {f["path"] for f in snap["files"] if f["status"] in ("added", "modified")}
        assert changed <= set(built), (snap["note"], changed, built)
    hashes = {s["note"]: {p["name"]: p["hash"] for p in s["parts"]} for s in snaps}
    assert hashes["Grow a on main"]["b"] == hashes["Start"]["b"]
    assert hashes["Merge"] == {
        "a": hashes["Grow a on main"]["a"],
        "b": hashes["Grow b on a branch"]["b"],
    }


def test_a_shared_module_rebuilds_everything_only_when_it_differs(tmp_path):
    """The merge lists the branch's lib/shared.py change, but the snapshot before it, the
    branch's own, already holds those bytes: only the entry that differs is rebuilt."""
    root = init(tmp_path / "repo")
    a, b = "parts/a.py", "parts/b.py"
    start = {
        "cadwatch.toml": TOML,
        "meshes/a1.stl": box(10),
        "meshes/a2.stl": box(20),
        "lib/shared.py": "SIZE = 1\n",
        a: show("meshes/a1.stl", "a"),
        b: show("meshes/a1.stl", "b"),
    }
    commit(root, "Start", start, 1)
    git(root, "checkout", "-q", "-b", "side")
    commit(root, "Tune the shared module on a branch", {"lib/shared.py": "SIZE = 2\n"}, 2)
    git(root, "checkout", "-q", "main")
    commit(root, "Grow a on main", {a: show("meshes/a2.stl", "a")}, 3)
    git(root, "merge", "-q", "--no-ff", "-m", "Merge", "side")

    assert gitreplay.run(root, None, 0, tmp_path / "replay") == 0

    notes = ["Start", "Grow a on main", "Tune the shared module on a branch", "Merge"]
    assert [s["note"] for s in snapshots(tmp_path / "replay")] == notes
    assert snapshots(tmp_path / "replay")[-1]["trigger"]["files"] == ["lib/shared.py", a]
    assert built_entries(tmp_path / "replay") == [[a, b], [a], [a, b], [a]]


def test_any_byte_but_nul_in_subjects_and_paths(tmp_path, capsys):
    """A record is found by field position: no subject or path passes for the start of one,
    so none reaches git as an option or crashes the replay."""
    root = init(tmp_path / "repo")
    fake = "\x01" + "f" * 40  # how a record began when records were found by a marker byte
    a1, a2 = show("meshes/a1.stl", "a"), show("meshes/a2.stl", "a")
    start = {"cadwatch.toml": TOML, "meshes/a1.stl": box(10), "meshes/a2.stl": box(20)}
    subjects = ["Start", "evil\x01--output=victim.txt", f"a\x01b{fake}"]
    commit(root, subjects[0], {**start, "parts/a.py": a1}, 1)
    commit(root, subjects[1], {"parts/a.py": a2, "1": "", "2": "", "3": ""}, 2)
    commit(root, subjects[2], {"parts/a.py": a1, f"0/x{fake}": "", "1": "1"}, 3)
    (root / "victim.txt").write_text("important\n")  # untracked, in the user's working tree

    assert gitreplay.run(root, None, 0, tmp_path / "replay") == 0

    snaps = snapshots(tmp_path / "replay")
    assert [s["note"] for s in snaps] == subjects
    assert [s["trigger"]["files"] for s in snaps] == [["parts/a.py"]] * 3
    assert all(s["status"] == "ok" for s in snaps)
    assert (root / "victim.txt").read_text() == "important\n"
    assert "skipped" not in capsys.readouterr().err


def test_refusals_exit_1_with_a_message(repo, tmp_path, project, capsys, monkeypatch):
    root, _ = repo
    store = tmp_path / "replay"
    assert gitreplay.run(root, "HEAD~1..HEAD", 0, store) == 0
    capsys.readouterr()

    cases = [
        (root, "HEAD~1..HEAD", store, "already holds snapshots"),
        (root, "nope..HEAD", tmp_path / "s1", "invalid revision range"),
        (root, "--output=written", tmp_path / "s2", "invalid revision range"),
        (root, "HEAD~6..HEAD~5", tmp_path / "s3", "no commit in HEAD~6..HEAD~5"),
        (project().root, None, tmp_path / "s4", "not in a git repository"),
    ]
    for where, rev_range, store_dir, message in cases:
        assert gitreplay.run(where, rev_range, 0, store_dir) == 1
        out, err = capsys.readouterr()
        assert out == "" and message in err, (rev_range, err)
    assert Store(store).latest_seq == 1
    assert not (root / "written").exists()
    assert not any((tmp_path / f"s{i}").exists() for i in range(1, 5))

    monkeypatch.setattr(gitreplay.shutil, "which", lambda name: None)
    assert gitreplay.run(root, None, 0, tmp_path / "s5") == 1
    assert "git was not found" in capsys.readouterr().err


def test_temp_directory_goes_on_ctrl_c(repo, git_env, tmp_path, monkeypatch):
    async def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(gitreplay.Engine, "build", interrupted)
    with pytest.raises(KeyboardInterrupt):
        gitreplay.run(repo[0], None, 0, tmp_path / "replay")
    assert list(git_env.iterdir()) == []


def hostile_tar(outside: Path) -> io.BytesIO:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:

        def add(name: str, kind=tarfile.REGTYPE, link: str = "", body: bytes = b"x") -> None:
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, link
            info.size = len(body) if kind == tarfile.REGTYPE else 0
            tar.addfile(info, io.BytesIO(body) if kind == tarfile.REGTYPE else None)

        add("ok.txt")
        add("../up.txt")
        add(str(outside / "absolute.txt"))
        add("esc", tarfile.SYMTYPE, str(outside))
        add("esc/through-link.txt")
        add("dot", tarfile.SYMTYPE, ".")
        add("dot/up", tarfile.SYMTYPE, "../outside")
        add("inner", tarfile.SYMTYPE, "ok.txt")
    data.seek(0)
    return data


@pytest.mark.filterwarnings("ignore:Python 3.14 will:DeprecationWarning")
@pytest.mark.parametrize("data_filter", [True, False], ids=["data-filter", "fallback"])
def test_extraction_stays_inside(tmp_path, monkeypatch, data_filter):
    if not data_filter:  # a tarfile module from before filter="data"
        monkeypatch.setattr(gitreplay, "tarfile", types.SimpleNamespace(open=tarfile.open))
    outside = tmp_path / "outside"
    dest = tmp_path / "dest" / "tree"
    outside.mkdir()
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=hostile_tar(outside)) as archive:
        gitreplay._extract(archive, str(dest.resolve()))
    assert (dest / "ok.txt").read_bytes() == b"x"
    assert (dest / "inner").read_bytes() == b"x"
    assert list(outside.iterdir()) == [] and not (tmp_path / "dest" / "up.txt").exists()
    for path in dest.rglob("*"):
        assert path.resolve().is_relative_to(dest.resolve()), path
