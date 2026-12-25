"""同事分发包：运行时同步与 zip 内容。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from scripts.share_bundle import ColleagueShareArchive, OarRuntimeSync, ShareLayout


def _touch(path: Path, payload: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _mini_repo(root: Path) -> None:
    for name in ("main.py", "pyproject.toml", "uv.lock"):
        _touch(root / name, b"ok")
    for name in ShareLayout().source_dirs:
        _touch(root / name / "keep.py", b"src")
    _touch(root / "layer" / "oar-ocr-json" / "target" / "release" / "junk.exe", b"nope")
    _touch(root / "src" / "__pycache__" / "keep.pyc", b"pyc")
    _touch(root / "src" / ".env", b"secret")
    _touch(root / "runtime" / "oar-ocr-json" / "oar-ocr-json.exe", b"runtime")
    _touch(root / "poppler-24.02.0" / "Library" / "bin" / "pdftotext.exe", b"poppler")
    _touch(root / "config.toml", b"local-secret")
    _touch(root / "layer" / "oar-ocr-json" / ".cargo" / "config.toml", b"cargo-target-dir")


def test_sync_copies_exe_and_real_dll_but_skips_empty_dll(tmp_path: Path) -> None:
    release = tmp_path / "release"
    _touch(release / "oar-ocr-json.exe", b"exe-bytes")
    _touch(release / "onnxruntime.dll", b"dll-bytes")
    _touch(release / "DirectML.dll", b"")
    _touch(release / "oar_ocr_json.pdb", b"symbols")
    runtime = tmp_path / "runtime"

    OarRuntimeSync().sync(release, runtime)

    assert (runtime / "oar-ocr-json.exe").read_bytes() == b"exe-bytes"
    assert (runtime / "onnxruntime.dll").read_bytes() == b"dll-bytes"
    # 空的 DirectML.dll 不能带进运行时；本机有系统库时用系统库补上。
    runtime_directml = runtime / "DirectML.dll"
    if runtime_directml.exists():
        assert runtime_directml.stat().st_size >= 1_000_000
    assert not (runtime / "oar_ocr_json.pdb").exists()


def test_sync_removes_stale_dll(tmp_path: Path) -> None:
    release = tmp_path / "release"
    _touch(release / "oar-ocr-json.exe", b"exe")
    runtime = tmp_path / "runtime"
    _touch(runtime / "old.dll", b"old")

    OarRuntimeSync().sync(release, runtime)

    assert not (runtime / "old.dll").exists()
    assert (runtime / "oar-ocr-json.exe").is_file()


def test_archive_keeps_source_and_runtime_but_drops_cargo_target(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _mini_repo(root)
    destination = tmp_path / "out" / "fx-share.zip"

    ColleagueShareArchive(root).write(destination)

    with zipfile.ZipFile(destination) as archive:
        names = set(archive.namelist())

    assert "fx/同事使用说明.txt" in names
    assert "fx/src/keep.py" in names
    assert "fx/main.py" in names
    assert "fx/runtime/oar-ocr-json/oar-ocr-json.exe" in names
    assert "fx/poppler-24.02.0/Library/bin/pdftotext.exe" in names
    assert "fx/layer/oar-ocr-json/target/release/junk.exe" not in names
    assert "fx/layer/oar-ocr-json/.cargo/config.toml" in names
    assert "fx/config.toml" not in names
    assert not any(name.endswith(".pyc") for name in names)
    assert "fx/src/.env" not in names


def test_archive_refuses_to_pack_without_ocr_runtime(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    _mini_repo(root)
    (root / "runtime" / "oar-ocr-json" / "oar-ocr-json.exe").unlink()

    with pytest.raises(FileNotFoundError, match="oar-ocr-json.exe"):
        ColleagueShareArchive(root).write(tmp_path / "missing.zip")
