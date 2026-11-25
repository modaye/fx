"""模板生成领域常量与路径解析单测。"""

from __future__ import annotations

import pytest

from fx.domain.template_generation import (
    OUTPUT_FILENAME_COLUMN,
    align_output_suffix,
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
    assert sanitize_filename_segment("a:b") == "a_b"
    assert sanitize_filename_segment("*说明.docx") == "_说明.docx"


def test_image_column_candidates() -> None:
    assert image_column_candidates(["姓名", "头像图片"]) == ["头像图片"]


def test_parse_output_relative_path_honours_excel_suffix() -> None:
    d, f = parse_output_relative_path("sub/报表", ".xlsx")
    assert d == ["sub"]
    assert f == "报表.xlsx"


def test_parse_output_relative_path_keeps_matching_suffix() -> None:
    """单元格里已经写对目标后缀时原样保留，不再重复追加。"""
    assert parse_output_relative_path("out.xlsx", ".xlsx")[1] == "out.xlsx"


def test_parse_output_relative_path_replaces_other_known_suffix() -> None:
    """Excel 模板里误写 .docx 时替换成目标后缀，不产出双后缀文件名。"""
    assert parse_output_relative_path("out.docx", ".xlsx")[1] == "out.xlsx"
    assert parse_output_relative_path("out.xlsx", ".docx")[1] == "out.docx"


def test_parse_output_relative_path_defaults_to_word() -> None:
    assert parse_output_relative_path("name")[1] == "name.docx"


def test_align_output_suffix_appends_and_replaces() -> None:
    assert align_output_suffix("名称", ".xlsx") == "名称.xlsx"
    assert align_output_suffix("名称.docx", ".xlsx") == "名称.xlsx"
    assert align_output_suffix("名称.xlsx", ".xlsx") == "名称.xlsx"
    assert align_output_suffix("名称.v2", ".xlsx") == "名称.v2.xlsx"

