"""按模板格式拆分数据行：Word / Excel 两个生成入口各管自己那部分行。"""

from __future__ import annotations

import pandas as pd
import pytest

from fx.domain.template_generation import (
    EXCEL_TEMPLATE_SUFFIXES,
    WORD_TEMPLATE_SUFFIXES,
    template_cell_suffix,
)
from fx.features.batch_generation.infrastructure.batch_docx.row_selection import (
    rows_for_template_format,
    template_suffix_series,
)
from fx.services.template_engine.base import TemplateFormat

_COLUMN = "模板文件"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a.docx", ".docx"),
        ("子目录/a.DOCX", ".docx"),
        ("b.xlsx", ".xlsx"),
        ("C:\\tpls\\c.XLSX", ".xlsx"),
        ("d.doc", None),
        ("e.pdf", None),
        ("", None),
        (None, None),
        ("folder/", None),
    ],
)
def test_template_cell_suffix(raw: object, expected: str | None) -> None:
    assert template_cell_suffix(raw) == expected


def test_suffix_constants_match_supported_formats() -> None:
    assert WORD_TEMPLATE_SUFFIXES == (TemplateFormat.WORD.suffix,)
    assert EXCEL_TEMPLATE_SUFFIXES == (TemplateFormat.EXCEL.suffix,)


def _mixed_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            _COLUMN: ["w1.docx", "e1.xlsx", "w2.docx", "bad.pdf"],
            "名称": ["甲", "乙", "丙", "丁"],
        },
    )


def test_word_rows_only_pick_docx() -> None:
    assert rows_for_template_format(
        _mixed_frame(), [0, 1, 2, 3], _COLUMN, TemplateFormat.WORD
    ) == [0, 2]


def test_excel_rows_only_pick_xlsx() -> None:
    assert rows_for_template_format(
        _mixed_frame(), [0, 1, 2, 3], _COLUMN, TemplateFormat.EXCEL
    ) == [1]


def test_rows_keep_checked_order_and_ignore_unknown_indices() -> None:
    assert rows_for_template_format(
        _mixed_frame(), [2, 0, 99], _COLUMN, TemplateFormat.WORD
    ) == [2, 0]


def test_has_template_format_flags_each_kind() -> None:
    frame = pd.DataFrame({_COLUMN: ["only.docx"]})
    suffixes = template_suffix_series(frame, _COLUMN)
    assert (suffixes == TemplateFormat.WORD.suffix).any()
    assert not (suffixes == TemplateFormat.EXCEL.suffix).any()


def test_empty_frame_and_missing_column_are_safe() -> None:
    empty = pd.DataFrame()
    assert rows_for_template_format(empty, [0], _COLUMN, TemplateFormat.WORD) == []
    assert template_suffix_series(empty, _COLUMN).empty

    no_column = pd.DataFrame({"名称": ["甲"]})
    assert template_suffix_series(no_column, _COLUMN).tolist() == [None]
    assert rows_for_template_format(no_column, [0], _COLUMN, TemplateFormat.WORD) == []
