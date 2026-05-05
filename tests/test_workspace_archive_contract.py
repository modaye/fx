"""工作空间备份格式：.tplx / catalog 校验。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.persistence.session import init_catalog_db
from fx.services.workspace_registry import (
    WORKSPACE_ARCHIVE_EXTENSION,
    assert_importable_workspace_extract,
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
