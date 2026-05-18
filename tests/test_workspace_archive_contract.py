"""工作空间备份格式：.tplx / catalog 校验。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from fx.persistence.session import init_catalog_db
from fx.services.workspace_registry import (
    WORKSPACE_ARCHIVE_EXTENSION,
    assert_importable_workspace_extract,
    export_workspace_to_zip,
)


def test_workspace_archive_extension_is_tplx() -> None:
    assert WORKSPACE_ARCHIVE_EXTENSION == ".tplx"


def test_assert_importable_requires_catalog_db(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    with pytest.raises(ValueError, match="catalog"):
        assert_importable_workspace_extract(root)


def test_assert_importable_passes_with_catalog(tmp_path: Path) -> None:
    root = tmp_path / "ws2"
    root.mkdir()
    init_catalog_db(root)
    assert_importable_workspace_extract(root) is None


def test_export_workspace_zip_excludes_dot_fx_cache(tmp_path: Path) -> None:
    """备份 ZIP 不包含工作空间根下 ``.fx-cache``（批量 Word 缓存等）。"""
    root = tmp_path / "ws_export"
    root.mkdir()
    init_catalog_db(root)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "keep.bin").write_bytes(b"ok")
    junk = root / ".fx-cache" / "batch-docx" / "fx-out-deadbeef.docx"
    junk.parent.mkdir(parents=True, exist_ok=True)
    junk.write_bytes(b"junk")

    out = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, out)

    with zipfile.ZipFile(out, "r") as zf:
        names = set(zf.namelist())
    base = root.name
    assert f"{base}/catalog.db" in names
    assert f"{base}/data/keep.bin" in names
    assert not any(n.startswith(f"{base}/.fx-cache/") for n in names)
