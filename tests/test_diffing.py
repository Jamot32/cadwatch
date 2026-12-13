from __future__ import annotations

import hashlib

from cadwatch.diffing import diff_files, file_statuses, snapshot_diff
from cadwatch.store import SUMMARY_KEYS, Store

H = {k: hashlib.sha256(k.encode()).hexdigest() for k in ("a1", "a2", "b1", "c1", "d1")}


class Blobs(dict):
    """{hash: bytes} with a put() that returns the hash; .get is the `read` callable."""

    def put(self, data: bytes) -> str:
        h = hashlib.sha256(data).hexdigest()
        self[h] = data
        return h

    def files(self, prev: list[dict] | None, contents: dict[str, bytes]) -> list[dict]:
        return file_statuses(prev, {path: self.put(data) for path, data in contents.items()})


def by_path(diffs: list[dict]) -> dict[str, dict]:
    return {d["path"]: d for d in diffs}


def test_first_snapshot_is_all_added_and_sorted():
    files = file_statuses(None, {"parts/b.py": H["b1"], "lib/a.py": H["a1"]})
    assert files == [
        {"path": "lib/a.py", "status": "added", "hash": H["a1"]},
        {"path": "parts/b.py", "status": "added", "hash": H["b1"]},
    ]
    assert file_statuses([], {"x.py": H["a1"]})[0]["status"] == "added"


def test_statuses_against_the_previous_snapshot():
    first = file_statuses(None, {"a.py": H["a1"], "b.py": H["b1"], "c.py": H["c1"]})
    second = file_statuses(first, {"a.py": H["a1"], "b.py": H["a2"], "d.py": H["d1"]})
    assert second == [
        {"path": "a.py", "status": "unchanged", "hash": H["a1"]},
        {"path": "b.py", "status": "modified", "hash": H["a2"]},
        {"path": "c.py", "status": "deleted", "hash": H["c1"]},  # keeps its last hash
        {"path": "d.py", "status": "added", "hash": H["d1"]},
    ]
    third = file_statuses(second, {"a.py": H["a1"], "b.py": H["a2"], "d.py": H["d1"]})
    assert [f["path"] for f in third] == ["a.py", "b.py", "d.py"]
    assert {f["status"] for f in third} == {"unchanged"}
    # a deleted file that comes back is new again
    fourth = file_statuses(
        third, {"a.py": H["a1"], "b.py": H["a2"], "c.py": H["c1"], "d.py": H["d1"]}
    )
    assert by_path(fourth)["c.py"]["status"] == "added"


def test_added_modified_deleted_with_counts_and_headers():
    blobs = Blobs()
    old = blobs.files(None, {"keep.py": b"same\n", "mod.py": b"a\nb\nc\n", "del.py": b"x\ny\n"})
    new = blobs.files(
        old, {"keep.py": b"same\n", "mod.py": b"a\nB\nc\nd\n", "new.py": b"1\n2\n3\n"}
    )
    diffs = diff_files(old, new, blobs.get)
    assert [d["path"] for d in diffs] == ["del.py", "mod.py", "new.py"]  # unchanged left out
    d = by_path(diffs)
    assert (d["mod.py"]["status"], d["mod.py"]["added"], d["mod.py"]["removed"]) == (
        "modified",
        2,
        1,
    )
    assert d["mod.py"]["unified"] == (
        "--- a/mod.py\n+++ b/mod.py\n@@ -1,3 +1,4 @@\n a\n-b\n+B\n c\n+d\n"
    )
    assert (d["new.py"]["status"], d["new.py"]["added"], d["new.py"]["removed"]) == ("added", 3, 0)
    assert d["new.py"]["unified"].startswith("--- /dev/null\n+++ b/new.py\n")
    assert (d["del.py"]["status"], d["del.py"]["added"], d["del.py"]["removed"]) == (
        "deleted",
        0,
        2,
    )
    assert d["del.py"]["unified"].startswith("--- a/del.py\n+++ /dev/null\n")
    assert set(diffs[0]) == {"path", "status", "added", "removed", "unified"}


def test_lines_that_look_like_headers_are_counted():
    blobs = Blobs()
    old = blobs.files(None, {"a.py": b"keep\n--y\n"})
    new = blobs.files(old, {"a.py": b"keep\n++x\n"})
    [d] = diff_files(old, new, blobs.get)
    assert "\n+++x\n" in d["unified"] and "\n---y\n" in d["unified"]
    assert (d["added"], d["removed"]) == (1, 1)


def test_binary_file():
    blobs = Blobs()
    old = blobs.files(None, {"lib/data.bin": b"\x00\x01"})
    new = blobs.files(old, {"lib/data.bin": b"\x00\x02"})
    [d] = diff_files(old, new, blobs.get)
    assert d == {
        "path": "lib/data.bin",
        "status": "modified",
        "added": 0,
        "removed": 0,
        "unified": "Binary files differ",
    }


def test_missing_trailing_newline_is_marked():
    blobs = Blobs()
    old = blobs.files(None, {"a.py": b"x\ny"})
    new = blobs.files(old, {"a.py": b"x\ny\nz"})
    [d] = diff_files(old, new, blobs.get)
    marker = "\\ No newline at end of file\n"
    assert (
        d["unified"] == f"--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,3 @@\n x\n-y\n{marker}+y\n+z\n{marker}"
    )
    assert (d["added"], d["removed"]) == (2, 1)


def test_only_newlines_split_lines():
    blobs = Blobs()
    old = blobs.files(None, {"a.py": b"a\n"})
    new = blobs.files(old, {"a.py": "a\nb\x0cc\u2028d\re\r\n".encode()})
    [d] = diff_files(old, new, blobs.get)
    assert (d["added"], d["removed"]) == (1, 0)
    assert "No newline" not in d["unified"]


def test_empty_and_missing_files():
    blobs = Blobs()
    old = blobs.files(None, {"a.py": b"a\n"})
    new = blobs.files(old, {"a.py": b"a\n", "empty.py": b""})
    [d] = diff_files(old, new, blobs.get)
    assert d == {"path": "empty.py", "status": "added", "added": 0, "removed": 0, "unified": ""}
    gone = [{"path": "lost.py", "status": "added", "hash": H["a1"]}]  # blob missing: read as empty
    [d] = diff_files(gone, [], blobs.get)
    assert (d["status"], d["added"], d["removed"]) == ("deleted", 0, 0)


def test_any_pair_of_snapshots():
    blobs = Blobs()
    s1 = blobs.files(None, {"a.py": b"1\n", "b.py": b"b\n"})
    s2 = blobs.files(s1, {"a.py": b"1\n2\n"})  # b.py deleted
    s3 = blobs.files(s2, {"a.py": b"1\n2\n3\n", "b.py": b"b\n"})  # and back
    [d] = diff_files(s1, s3, blobs.get)
    assert (d["path"], d["status"], d["added"], d["removed"]) == ("a.py", "modified", 2, 0)
    assert [d["path"] for d in diff_files(s3, s1, blobs.get)] == ["a.py"]


def write(store: Store, seq: int, prev: list[dict] | None, contents: dict[str, bytes]) -> list:
    files = file_statuses(prev, {p: store.put_blob(data, "src") for p, data in contents.items()})
    snapshot = {**dict.fromkeys(SUMMARY_KEYS), "seq": seq}
    store.write_snapshot(
        {**snapshot, "parts": [], "steps": [], "files": files, "notes": [], "error": None}, ""
    )
    return files


def test_snapshot_diff(tmp_path):
    store = Store(tmp_path)
    s1 = write(store, 1, None, {"a.py": b"1\n"})
    s2 = write(store, 2, s1, {"a.py": b"1\n2\n", "b.py": b"x\n"})
    write(store, 3, s2, {"a.py": b"1\n2\n3\n"})

    default = snapshot_diff(store, 3)
    assert (default["from"], default["to"]) == (2, 3)
    assert [(f["path"], f["status"], f["added"], f["removed"]) for f in default["files"]] == [
        ("a.py", "modified", 1, 0),
        ("b.py", "deleted", 0, 1),
    ]
    explicit = snapshot_diff(store, 3, against=1)
    assert (explicit["from"], explicit["to"]) == (1, 3)
    assert [(f["path"], f["added"]) for f in explicit["files"]] == [("a.py", 2)]

    first = snapshot_diff(store, 1)
    assert (first["from"], first["to"]) == (0, 1)
    assert [(f["path"], f["status"], f["added"]) for f in first["files"]] == [("a.py", "added", 1)]
    assert first["files"][0]["unified"].startswith("--- /dev/null\n+++ b/a.py\n")

    assert snapshot_diff(store, 4) is None
    assert snapshot_diff(store, 0) is None
    assert snapshot_diff(store, 3, against=99) is None
    empty = snapshot_diff(store, 3, against=0)  # the "from" of a first snapshot can be sent back
    assert (empty["from"], empty["to"]) == (0, 3)
    assert [(f["path"], f["status"], f["added"]) for f in empty["files"]] == [("a.py", "added", 3)]


def test_snapshot_diff_after_the_previous_was_pruned(tmp_path):
    store = Store(tmp_path)
    s1 = write(store, 1, None, {"a.py": b"1\n"})
    write(store, 2, s1, {"a.py": b"1\n2\n"})
    store.prune(1)
    d = snapshot_diff(store, 2)
    assert (d["from"], d["to"]) == (0, 2)
    assert [(f["path"], f["status"], f["added"]) for f in d["files"]] == [("a.py", "added", 2)]
