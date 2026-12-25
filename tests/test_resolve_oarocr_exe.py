"""oar-ocr-json 可执行文件的查找顺序。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from layer.paths import (
    ensure_directml_beside_oarocr,
    first_existing_file,
    layer_project_root,
    oarocr_candidate_paths,
)

from layer import paths


def test_layer_project_root_points_at_layer_package() -> None:
    root = layer_project_root()
    assert root.name == "layer"
    assert (root / "pyproject.toml").is_file()


def test_cargo_release_is_preferred_over_synced_runtime() -> None:
    workspace = Path("F:/repo")
    layer_root = workspace / "layer"
    candidates = oarocr_candidate_paths(workspace, layer_root)

    assert candidates[0] == workspace / "build" / "oar-ocr-json" / "release" / "oar-ocr-json.exe"
    assert candidates[1] == workspace / "build" / "oar-ocr-json" / "debug" / "oar-ocr-json.exe"
    runtime = workspace / "runtime" / "oar-ocr-json" / "oar-ocr-json.exe"
    legacy = layer_root / "oar-ocr-json" / "target" / "release" / "oar-ocr-json.exe"
    assert candidates.index(legacy) < candidates.index(runtime)


def test_extra_roots_add_frozen_exe_without_duplicating_runtime(tmp_path: Path) -> None:
    workspace = tmp_path / "repo"
    extra = workspace
    candidates = oarocr_candidate_paths(workspace, workspace / "layer", [extra])

    runtime = workspace / "runtime" / "oar-ocr-json" / "oar-ocr-json.exe"
    assert candidates.count(runtime) == 1
    assert workspace / "oar-ocr-json.exe" in candidates


def _fake_exe_dir(tmp_path: Path, dll_bytes: bytes | None) -> Path:
    exe = tmp_path / "oar-ocr-json.exe"
    exe.write_bytes(b"exe")
    if dll_bytes is not None:
        (tmp_path / "DirectML.dll").write_bytes(dll_bytes)
    return exe


@pytest.mark.skipif(sys.platform != "win32", reason="DirectML 只在 Windows 上参与加载")
def test_zero_byte_directml_is_replaced_by_system_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0 字节的 DirectML.dll 会挡住系统库，必须换成完好的一份。"""
    exe = _fake_exe_dir(tmp_path, b"")
    donor = tmp_path / "donor" / "DirectML.dll"
    donor.parent.mkdir()
    donor.write_bytes(b"d" * 1_000_000)
    monkeypatch.setattr(paths, "system_directml_path", lambda: donor)

    ensure_directml_beside_oarocr(exe)

    assert (tmp_path / "DirectML.dll").read_bytes() == donor.read_bytes()


@pytest.mark.skipif(sys.platform != "win32", reason="DirectML 只在 Windows 上参与加载")
def test_zero_byte_directml_is_removed_when_no_system_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有系统库可替换时删掉坏文件，加载器才能继续向后找。"""
    exe = _fake_exe_dir(tmp_path, b"")
    monkeypatch.setattr(paths, "system_directml_path", lambda: None)

    ensure_directml_beside_oarocr(exe)

    assert not (tmp_path / "DirectML.dll").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="DirectML 只在 Windows 上参与加载")
def test_dangling_directml_symlink_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cargo 留下的 DirectML.dll 符号链接在缓存被清理后会断开，必须换成真实文件。"""
    exe = _fake_exe_dir(tmp_path, None)
    link = tmp_path / "DirectML.dll"
    try:
        link.symlink_to(tmp_path / "gone" / "DirectML.dll")
    except OSError:
        pytest.skip("当前账户不能创建符号链接")
    donor = tmp_path / "donor" / "DirectML.dll"
    donor.parent.mkdir()
    donor.write_bytes(b"d" * 1_000_000)
    monkeypatch.setattr(paths, "system_directml_path", lambda: donor)

    ensure_directml_beside_oarocr(exe)

    assert not link.is_symlink()
    assert link.read_bytes() == donor.read_bytes()


@pytest.mark.skipif(sys.platform != "win32", reason="DirectML 只在 Windows 上参与加载")
def test_missing_directml_is_left_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """目录里没有 DirectML.dll 时加载器会用系统库，不必复制。"""
    exe = _fake_exe_dir(tmp_path, None)
    monkeypatch.setattr(paths, "system_directml_path", lambda: tmp_path / "donor.dll")

    ensure_directml_beside_oarocr(exe)

    assert not (tmp_path / "DirectML.dll").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="DirectML 只在 Windows 上参与加载")
def test_healthy_directml_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = _fake_exe_dir(tmp_path, b"h" * 1_000_000)
    monkeypatch.setattr(paths, "system_directml_path", lambda: tmp_path / "missing.dll")

    ensure_directml_beside_oarocr(exe)

    assert (tmp_path / "DirectML.dll").read_bytes() == b"h" * 1_000_000


def test_first_existing_file_skips_missing_paths(tmp_path: Path) -> None:
    missing = tmp_path / "missing.exe"
    present = tmp_path / "oar-ocr-json.exe"
    present.write_bytes(b"exe")

    assert first_existing_file([missing, present]) == present
    assert first_existing_file([missing]) is None
