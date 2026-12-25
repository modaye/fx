"""Word 正文比较服务与 Folio 比对路径解析的单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.features.document_ops.infrastructure.word_compare import (
    WordChangeItem,
    WordCompareResult,
    format_change_list,
)


def test_format_change_list_identical() -> None:
    result = WordCompareResult(
        identical=True,
        summary="内容一致",
        added=0,
        removed=0,
        changed=0,
        changes=(),
    )
    text = format_change_list(result)
    assert "内容一致" in text
    assert "未发现可见文字差异" in text


def test_format_change_list_with_items() -> None:
    result = WordCompareResult(
        identical=False,
        summary="共 1 处：新增 0，删除 0，修改 1",
        added=0,
        removed=0,
        changed=1,
        changes=(
            WordChangeItem(
                location="paragraph[2]",
                status="changed",
                before="付款方式",
                after="付款方式（修订）",
            ),
        ),
    )
    text = format_change_list(result)
    assert "[修改]" in text
    assert "付款方式（修订）" in text
    assert "能力边界" in text


def test_compare_docx_paths_requires_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fx.features.document_ops.infrastructure import word_compare

    def _boom() -> None:
        raise word_compare.WordCompareUnavailableError("missing")

    monkeypatch.setattr(word_compare, "ensure_word_diff_available", _boom)
    left = tmp_path / "a.docx"
    right = tmp_path / "b.docx"
    left.write_bytes(b"PK")
    right.write_bytes(b"PK")
    with pytest.raises(word_compare.WordCompareUnavailableError):
        word_compare.compare_docx_paths(left, right)
