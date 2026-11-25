"""oar-ocr-json 可执行文件的查找顺序。"""

from __future__ import annotations

from pathlib import Path

from layer.paths import first_existing_file, layer_project_root, oarocr_candidate_paths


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


def test_first_existing_file_skips_missing_paths(tmp_path: Path) -> None:
    missing = tmp_path / "missing.exe"
    present = tmp_path / "oar-ocr-json.exe"
    present.write_bytes(b"exe")

    assert first_existing_file([missing, present]) == present
    assert first_existing_file([missing]) is None
