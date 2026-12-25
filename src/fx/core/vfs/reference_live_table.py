"""打开中的数据表在内存里的列快照，供引用目录在保存前就能跟着变。

进程内一份即可：表格页发布当前工作表，引用目录读取时优先用它，没有再读已保存的文件。
表格页关闭后清掉对应快照，避免已经丢掉的未保存内容继续挡住磁盘上的新内容。
"""

from __future__ import annotations

from typing import Any

import pandas as pd

_LIVE = None


class ReferenceLiveTable:
    """按「表格节点、工作表、列名」保存非空单元格文本。"""

    def __init__(self) -> None:
        self._columns: dict[tuple[str, str, str], tuple[str, ...]] = {}
        self._published: set[tuple[str, str]] = set()

    def publish_frame(self, node_id: str, sheet_name: str, frame: Any) -> None:
        """
        用当前内存中的整张表替换该工作表已发布的列。

        合并表头会让多列同名。此时 ``frame[column]`` 是 DataFrame，没有 ``tolist``。
        因此按列位置取值；同名列的非空文本按从左到右拼在一起。
        """
        if not isinstance(frame, pd.DataFrame):
            return
        sheet = sheet_name.strip()
        if not node_id or not sheet:
            return
        stale = [key for key in self._columns if key[0] == node_id and key[1] == sheet]
        for key in stale:
            del self._columns[key]
        self._published.add((node_id, sheet))
        collected: dict[str, list[str]] = {}
        order: list[str] = []
        for index in range(int(frame.shape[1])):
            name = str(frame.columns[index]).strip()
            if not name:
                continue
            if name not in collected:
                collected[name] = []
                order.append(name)
            series = frame.iloc[:, index]
            collected[name].extend(
                text for value in series.tolist() if (text := cell_text(value))
            )
        for name in order:
            self._columns[(node_id, sheet, name)] = tuple(collected[name])

    def values(self, node_id: str, sheet_name: str, column: str) -> tuple[str, ...] | None:
        """
        已发布的列文本。

        ``sheet_name`` 为空时，只有这一列恰好只发布过一张工作表才采用，避免串表。
        """
        column_name = column.strip()
        if not node_id or not column_name:
            return None
        sheet = sheet_name.strip()
        if sheet:
            return self._columns.get((node_id, sheet, column_name))
        hits = [
            texts
            for (node, _sheet, name), texts in self._columns.items()
            if node == node_id and name == column_name
        ]
        if len(hits) == 1:
            return hits[0]
        return None

    def sheet_column_names(self, node_id: str, sheet_name: str) -> tuple[str, ...] | None:
        """
        已发布工作表的列名，顺序与表格页当前表头一致。

        该工作表还没发布时返回 ``None``，调用方再去读已保存文件。
        """
        sheet = sheet_name.strip()
        if not node_id or not sheet or (node_id, sheet) not in self._published:
            return None
        return tuple(
            name
            for (node, published_sheet, name) in self._columns
            if node == node_id and published_sheet == sheet
        )

    def clear_node(self, node_id: str) -> None:
        """表格页关闭或仍在截断加载时，去掉该文件的内存快照。"""
        for key in [key for key in self._columns if key[0] == node_id]:
            del self._columns[key]
        self._published = {key for key in self._published if key[0] != node_id}

    def clear(self) -> None:
        """测试隔离用。"""
        self._columns.clear()
        self._published.clear()


def cell_text(value: object) -> str:
    """单元格转成匹配用文本；空值与 pandas 缺失值都变成空串。"""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if text.lower() == "nan":
        return ""
    return text


def live_tables() -> ReferenceLiveTable:
    """进程内共享的表格快照。"""
    global _LIVE
    if _LIVE is None:
        _LIVE = ReferenceLiveTable()
    return _LIVE


__all__ = ["ReferenceLiveTable", "cell_text", "live_tables"]
