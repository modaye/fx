"""切换工作空间时的列表：按最近打开排序，并按名称搜索。

界面只消费这里给出的顺序和文案。内部 id 不进入任何展示字符串。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.ui.node_display import format_local_datetime

__all__ = ["WorkspaceSwitchList"]

_UNNAMED = "未命名工作空间"


def _as_utc(moment: datetime) -> datetime:
    """缺少时区的数据库时间按 UTC 理解，保证排序可比较。"""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class WorkspaceSwitchList:
    """一份工作空间摘要的搜索与排序视图。"""

    def __init__(self, items: Sequence[WorkspaceSummaryDTO]) -> None:
        self._items = tuple(items)

    def filtered(self, query: str) -> list[WorkspaceSummaryDTO]:
        """按名称包含关系筛选，结果按最近打开时间倒序。

        没有最近打开记录时用创建时间。搜索不匹配内部 id。
        """
        needle = query.strip().casefold()
        matched = [
            item
            for item in self._items
            if not needle or needle in item.name.casefold()
        ]
        return sorted(matched, key=self.activity_at, reverse=True)

    @staticmethod
    def activity_at(item: WorkspaceSummaryDTO) -> datetime:
        """最近一次操作时间：优先最近打开，否则为创建时间。"""
        moment = item.last_opened_at or item.created_at
        return _as_utc(moment)

    @staticmethod
    def name_text(item: WorkspaceSummaryDTO, *, current: bool) -> str:
        """列表主文案。当前项只加「当前」，不附带括号里的 id。"""
        name = item.name.strip() or _UNNAMED
        if current:
            return f"{name} · 当前"
        return name

    @classmethod
    def activity_text(cls, item: WorkspaceSummaryDTO) -> str:
        """最近操作时间的本地显示。"""
        return format_local_datetime(cls.activity_at(item))
