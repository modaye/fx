"""表格预览缓存。

关掉页签再打开同一份未改动的工作簿时，直接复用上次解析好的表，
避免 date.xlsx 这种一千多列的计算表每次都重新读盘。
"""

from __future__ import annotations

from collections import OrderedDict

import pandas as pd

_MAX_SHEETS = 8
_CACHE: OrderedDict[tuple[str, str], pd.DataFrame] = OrderedDict()


def cached_sheet(digest: str, sheet_name: str) -> pd.DataFrame | None:
    """按文件摘要和表名取缓存。没有或摘要对不上时返回 ``None``。"""
    key = (digest, sheet_name)
    frame = _CACHE.get(key)
    if frame is None:
        return None
    _CACHE.move_to_end(key)
    return frame.copy()


def remember_sheet(digest: str, sheet_name: str, frame: pd.DataFrame) -> None:
    """记下刚解析完的整表。只留最近几张，避免把宽表一直堆在内存里。"""
    key = (digest, sheet_name)
    _CACHE[key] = frame.copy()
    _CACHE.move_to_end(key)
    while len(_CACHE) > _MAX_SHEETS:
        _CACHE.popitem(last=False)


def clear_preview_cache() -> None:
    """测试或工作区切换时清空。"""
    _CACHE.clear()


__all__ = ["cached_sheet", "clear_preview_cache", "remember_sheet"]
