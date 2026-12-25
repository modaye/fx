"""批量生成 worker：按目标格式筛选勾选行。

worker 的 ``_select_rows`` 只做分组，不碰 VFS，因此可以直接用构造好的实例验证
（``QThread`` 构造不启动线程）。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from fx.services.template_engine.base import TemplateFormat
from fx.features.batch_generation.presentation.generation_worker import (
    BatchDocxGenerationWorker,
    GenerationRowsEmptyError,
)

_COLUMN = "模板文件"


def _worker(tmp_path: Path, df: pd.DataFrame, rows: list[int], fmt: TemplateFormat):
    return BatchDocxGenerationWorker(
        tmp_path,
        "data-node",
        df,
        rows,
        _COLUMN,
        "保存文件名",
        "out-node",
        "auto_rename",
        template_format=fmt,
    )


def test_select_rows_keeps_only_target_format(tmp_path: Path) -> None:
    df = pd.DataFrame({_COLUMN: ["a.docx", "b.xlsx", "c.docx"]})

    word = _worker(tmp_path, df, [0, 1, 2], TemplateFormat.WORD)
    excel = _worker(tmp_path, df, [0, 1, 2], TemplateFormat.EXCEL)

    assert word._select_rows(df) == [0, 2]  # noqa: SLF001
    assert excel._select_rows(df) == [1]  # noqa: SLF001


def test_select_rows_raises_when_no_matching_row(tmp_path: Path) -> None:
    df = pd.DataFrame({_COLUMN: ["a.docx"]})
    worker = _worker(tmp_path, df, [0], TemplateFormat.EXCEL)

    with pytest.raises(GenerationRowsEmptyError, match="Excel"):
        worker._select_rows(df)  # noqa: SLF001


def test_worker_exposes_requested_format(tmp_path: Path) -> None:
    df = pd.DataFrame({_COLUMN: ["a.xlsx"]})
    assert _worker(tmp_path, df, [0], TemplateFormat.EXCEL).template_format is (
        TemplateFormat.EXCEL
    )
