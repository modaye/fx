"""子文档列的路径解析、跳过规则与损坏/分节不兼容时的用户可读报错。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from docx import Document

from fx.services.template_engine.subdocuments import apply_subdocuments, resolve_subdoc_path


def test_resolve_subdoc_path_falls_back_from_relative_to_basename(tmp_path: Path) -> None:
    """先按工作区相对路径查找，找不到再按文件名在根目录兜底。"""
    absolute = tmp_path / "abs.docx"
    Document().save(absolute)
    assert resolve_subdoc_path(str(absolute), None) == absolute

    nested = tmp_path / "reports" / "part.docx"
    nested.parent.mkdir()
    Document().save(nested)
    assert resolve_subdoc_path("reports/part.docx", tmp_path) == nested

    loose = tmp_path / "loose.docx"
    Document().save(loose)
    assert resolve_subdoc_path("no-such-dir/loose.docx", tmp_path) == loose


def test_resolve_subdoc_path_returns_none_for_unusable_cells(tmp_path: Path) -> None:
    assert resolve_subdoc_path("   ", tmp_path) is None
    assert resolve_subdoc_path("附件.xlsx", tmp_path) is None
    assert resolve_subdoc_path("missing.docx", tmp_path) is None
    # 相对路径需要工作区根，没有根时只认绝对路径
    assert resolve_subdoc_path("reports/part.docx", None) is None


def test_apply_subdocuments_skips_non_string_and_unresolved_columns() -> None:
    tpl = MagicMock()
    context: dict[str, object] = {"甲": 3, "乙": "", "丙": "gone.docx"}
    apply_subdocuments(tpl, context, {"甲", "乙", "丙"}, None)
    tpl.new_subdoc.assert_not_called()
    assert context == {"甲": 3, "乙": "", "丙": "gone.docx"}


def test_apply_subdocuments_reports_corrupt_subdoc_with_column_and_hint(tmp_path: Path) -> None:
    broken = tmp_path / "parts" / "broken.docx"
    broken.parent.mkdir()
    broken.write_bytes(b"not a zip")

    context = {"附件": "parts/broken.docx"}
    with pytest.raises(ValueError) as excinfo:
        apply_subdocuments(MagicMock(), context, {"附件"}, tmp_path)

    message = str(excinfo.value)
    assert "附件" in message
    assert "无法打开" in message
    assert "parts/broken.docx" in message
    assert "文件损坏、被截断或不是有效 .docx" in message


def test_apply_subdocuments_reports_incompatible_sections_as_embed_failure(tmp_path: Path) -> None:
    """docxcompose 越界抛 IndexError 时，必须翻译成能指导用户改分节的报错。"""
    subdoc = tmp_path / "child.docx"
    Document().save(subdoc)
    tpl = MagicMock()
    tpl.new_subdoc.side_effect = IndexError("list index out of range")

    context = {"附件": "child.docx"}
    with pytest.raises(ValueError) as excinfo:
        apply_subdocuments(tpl, context, {"附件"}, tmp_path)

    message = str(excinfo.value)
    assert "无法嵌入" in message
    assert "子文档分节设置与主模板不兼容" in message
    assert "child.docx" in message
