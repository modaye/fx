"""FileIconRegistry：解析结果缓存，减轻树视图滚动时对系统图标提供者的压力。"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QIcon

from fx.ui.file_icon_registry import FileIconRegistry, build_default_file_icon_registry


def test_icon_for_node_caches_by_suffix_and_mime(qapp) -> None:  # noqa: ARG001
    reg = FileIconRegistry()
    a = reg.icon_for_node(name="a.customxyz", kind="file", mime_type=None)
    b = reg.icon_for_node(name="b.customxyz", kind="file", mime_type=None)
    assert a is b
    assert len(reg._resolved_icons) == 1  # noqa: SLF001

    c = reg.icon_for_node(name="c.customxyz", kind="file", mime_type="application/foo")
    assert len(reg._resolved_icons) == 2  # noqa: SLF001


def test_register_extension_clears_resolution_cache(qapp) -> None:  # noqa: ARG001
    reg = FileIconRegistry()
    reg.icon_for_node(name="t.customabc", kind="file", mime_type=None)
    assert len(reg._resolved_icons) >= 1  # noqa: SLF001
    reg.register_extension(".customabc", QIcon())
    assert reg._resolved_icons == {}  # noqa: SLF001


def test_build_default_registry_has_parquet_and_docx(qapp) -> None:  # noqa: ARG001
    reg = build_default_file_icon_registry()
    d = reg.icon_for_node(name="x.docx", kind="file", mime_type=None)
    p = reg.icon_for_node(name="y.parquet", kind="file", mime_type=None)
    assert not d.isNull()
    assert not p.isNull()


def test_docx_corrupt_extra_uses_damaged_icon(qapp) -> None:  # noqa: ARG001
    from fx.domain.vfs_node_extra import DOCX_INTEGRITY_CORRUPT, FX_DOCX_INTEGRITY_KEY

    reg = build_default_file_icon_registry()
    normal = reg.icon_for_node(name="a.docx", kind="file", mime_type=None)
    bad = reg.icon_for_node(
        name="a.docx",
        kind="file",
        mime_type=None,
        extra={FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT},
    )
    assert not bad.isNull()
    assert normal.cacheKey() != bad.cacheKey()
