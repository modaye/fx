"""打开中的表格快照：重复列名也要能发布单元格文本。"""

from __future__ import annotations

import pandas as pd

from fx.core.vfs.reference_live_table import live_tables


def test_publish_frame_keeps_unique_column_texts() -> None:
    """列名不重复时，仍按列发布非空单元格文本。"""
    live_tables().clear()
    try:
        live_tables().publish_frame(
            "table-1",
            "名单",
            pd.DataFrame({"姓名": ["甲", None, ""], "编号": ["1", "2", "3"]}),
        )
        assert live_tables().values("table-1", "名单", "姓名") == ("甲",)
        assert live_tables().values("table-1", "名单", "编号") == ("1", "2", "3")
        assert live_tables().sheet_column_names("table-1", "名单") == ("姓名", "编号")
    finally:
        live_tables().clear()


def test_publish_frame_reads_duplicate_column_labels() -> None:
    """合并表头会让多列同名；``frame[column]`` 此时是 DataFrame，发布不能再崩。"""
    live_tables().clear()
    frame = pd.DataFrame(
        [["甲", "乙", ""], ["丙", None, "丁"]],
        columns=["姓名", "姓名", "备注"],
    )
    try:
        live_tables().publish_frame("table-wide", "跨越封网", frame)
        assert live_tables().values("table-wide", "跨越封网", "姓名") == ("甲", "丙", "乙")
        assert live_tables().values("table-wide", "跨越封网", "备注") == ("丁",)
        assert live_tables().sheet_column_names("table-wide", "跨越封网") == ("姓名", "备注")
    finally:
        live_tables().clear()
