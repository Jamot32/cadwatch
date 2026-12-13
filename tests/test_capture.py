"""The backend half of the capture protocol: entry environment, manifest and output files."""

from __future__ import annotations

import json
import os

from cadwatch import capture


def item(kind="part", file="0001.stl", **fields):
    """A manifest line as the shim writes it."""
    blank = dict.fromkeys(("name", "label", "color", "text"))
    return {**blank, "kind": kind, "file": file, **fields}


def write_manifest(directory, *lines):
    """Dicts are written as JSON, bytes as they are."""
    data = b"".join(
        (line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n" for line in lines
    )
    (directory / capture.MANIFEST).write_bytes(data)


def test_capture_env_prepends_the_shim_and_keeps_pythonpath(tmp_path):
    base = {"PYTHONPATH": "/opt/lib", "HOME": "/home/me"}
    env = capture.capture_env("parts/a.py", tmp_path, base)
    assert env["PYTHONPATH"] == f"{capture.SHIM_DIR}{os.pathsep}/opt/lib"
    assert env["CADWATCH_CAPTURE_DIR"] == str(tmp_path)
    assert env["CADWATCH_ENTRY"] == "parts/a.py"
    assert env["PYTHONUNBUFFERED"] == "1"
    assert env["HOME"] == "/home/me"
    assert base == {"PYTHONPATH": "/opt/lib", "HOME": "/home/me"}
    assert (capture.SHIM_DIR / "cadwatch_capture.py").is_file()


def test_capture_env_defaults_to_os_environ_without_changing_it(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setenv("CADWATCH_TEST_MARKER", "yes")
    before = dict(os.environ)
    env = capture.capture_env("parts/a.py", tmp_path)
    assert env["CADWATCH_TEST_MARKER"] == "yes"
    assert env["PYTHONPATH"] == str(capture.SHIM_DIR)  # no stray separator
    assert dict(os.environ) == before
    assert capture.capture_env("a.py", tmp_path, {"PYTHONPATH": ""})["PYTHONPATH"] == str(
        capture.SHIM_DIR
    )


def test_read_manifest_missing_or_unreadable(tmp_path):
    assert capture.read_manifest(tmp_path) == []
    (tmp_path / capture.MANIFEST).mkdir()
    assert capture.read_manifest(tmp_path) == []


def test_read_manifest_keeps_call_order_and_adds_paths(tmp_path):
    (tmp_path / "0001.stl").write_bytes(b"x")
    (tmp_path / "0002.GLB").write_bytes(b"x")
    write_manifest(
        tmp_path,
        item(name="a", color="#ffffff"),
        item("note", file=None, text="hi"),
        item("step", file="0002.GLB", label="s"),
    )
    items = capture.read_manifest(tmp_path)
    assert [i["kind"] for i in items] == ["part", "note", "step"]
    assert items[0] == {**item(name="a", color="#ffffff"), "path": tmp_path.resolve() / "0001.stl"}
    assert items[1] == item("note", file=None, text="hi")
    assert items[2]["path"] == (tmp_path / "0002.GLB").resolve()
    assert items[2]["path"].is_absolute()


def test_read_manifest_skips_malformed_lines_and_unknown_kinds(tmp_path):
    (tmp_path / "0001.stl").write_bytes(b"x")
    write_manifest(
        tmp_path,
        b"",
        b"not json",
        b"[1, 2]",
        b'"a string"',
        b"\xff\xfe{",
        b"[" * 100_000,  # nested too deep for the parser
        item("mesh"),
        {"name": "no kind", "file": "0001.stl"},
        item(file=None),
        item(file=7),
        item(file=""),
        item(name="good"),
        b'{"kind": "part", "file": "0001.stl", "name": "cut sh',  # a crash mid-write
    )
    assert [i["name"] for i in capture.read_manifest(tmp_path)] == ["good"]


def test_read_manifest_rejects_files_outside_the_capture_dir(tmp_path):
    directory = tmp_path / "capture"
    directory.mkdir()
    (tmp_path / "outside.stl").write_bytes(b"x")
    (directory / "sub").mkdir()
    (directory / "sub" / "nested.stl").write_bytes(b"x")
    (directory / "link.stl").symlink_to(tmp_path / "outside.stl")
    (directory / "loop.stl").symlink_to(directory / "loop.stl")
    (directory / "notes.txt").write_bytes(b"x")
    (directory / "folder.stl").mkdir()
    (directory / "ok.stl").write_bytes(b"x")
    files = [
        "../outside.stl",
        str(tmp_path / "outside.stl"),
        "link.stl",
        "loop.stl",
        "missing.stl",
        "notes.txt",
        "sub/nested.stl",
        "sub/../../outside.stl",
        "folder.stl",
        "nul\x00.stl",
        "ok.stl",
    ]
    write_manifest(directory, *(item(file=f) for f in files))
    assert [i["file"] for i in capture.read_manifest(directory)] == ["ok.stl"]


def test_read_manifest_through_a_symlinked_capture_dir(tmp_path):
    # the engine's temp dir is /var/... on macOS, a symlink to /private/var/...
    real = tmp_path / "real"
    real.mkdir()
    (real / "0001.stl").write_bytes(b"x")
    write_manifest(real, item())
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    [found] = capture.read_manifest(link)
    assert found["path"] == (real / "0001.stl").resolve()


OUTPUTS_TOML = """
    [build]
    entries = ["parts/*.py"]
    [capture]
    outputs = ["out/**/*.stl"]
"""


def test_outputs_signature_without_globs(project):
    config = project({"parts/a.py": "", "out/a.stl": "x"})
    assert capture.outputs_signature(config) == {}
    assert capture.changed_outputs(config, {}) == []


def test_changed_outputs_new_rewritten_and_untouched(project):
    config = project(
        {
            "parts/a.py": "",
            "out/grown.stl": "old",
            "out/same_size.stl": "old",
            "out/untouched.stl": "old",
            "out/ignored.txt": "old",
        },
        toml=OUTPUTS_TOML,
    )
    root = config.root
    before = capture.outputs_signature(config)
    assert set(before) == {"out/grown.stl", "out/same_size.stl", "out/untouched.stl"}
    st = (root / "out/untouched.stl").stat()
    assert before["out/untouched.stl"] == (st.st_mtime_ns, st.st_size)

    (root / "out/grown.stl").write_text("rewritten, longer")
    same = root / "out/same_size.stl"
    same.write_text("new")  # same size: only the mtime tells, so move it past any clock tick
    os.utime(same, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    (root / "out/sub").mkdir()
    (root / "out/sub/new.stl").write_text("new")
    (root / "out/ignored.txt").write_text("changed")

    assert capture.changed_outputs(config, before) == [
        "out/grown.stl",
        "out/same_size.stl",
        "out/sub/new.stl",
    ]
    assert capture.changed_outputs(config, capture.outputs_signature(config)) == []
