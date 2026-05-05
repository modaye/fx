"""模板生成领域常量与路径解析单测。"""

from __future__ import annotations

import pytest

from fx.domain.template_generation import (
    OUTPUT_FILENAME_COLUMN,
    image_column_candidates,
    parse_output_relative_path,
    pick_output_filename_column,
    pick_template_column,
    sanitize_filename_segment,
)


def test_output_filename_column_constant_matches_tplx() -> None:
    assert OUTPUT_FILENAME_COLUMN == "保存文件名"


def test_pick_template_column_matches_whitespace() -> None:
    assert pick_template_column([" A ", "模板文件 ", "x"]) == "模板文件 "


def test_pick_output_filename_column() -> None:
    cols = ["保存文件名", "模板文件"]
    assert pick_output_filename_column(cols) == "保存文件名"


def test_parse_output_relative_path_subdirs() -> None:
    d, f = parse_output_relative_path(r"a\b\out.docx")
    assert d == ["a", "b"]
    assert f == "out.docx"


def test_parse_output_appends_docx() -> None:
    d, f = parse_output_relative_path("sub/name")
    assert d == ["sub"]
    assert f == "name.docx"


def test_parse_rejects_drive_path() -> None:
    with pytest.raises(ValueError, match="盘符"):
        parse_output_relative_path(r"C:\x.docx")


def test_sanitize_filename_segment() -> None:
    assert ":" not in sanitize_filename_segment('a:b')


def test_image_column_candidates() -> None:
    assert image_column_candidates(["姓名", "头像图片"]) == ["头像图片"]

