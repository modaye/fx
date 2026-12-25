"""内容区 Tab 的唯一键：文件夹浏览与文件预览共用 ``fx_tab_key`` 属性。

固定功能页（导航、筛选、任务中心）使用常量键；文件夹/预览页以节点 id 拼出键，
便于重命名、删除与重复打开时定位同一 Tab。
"""

from __future__ import annotations

__all__ = [
    "TAB_KEY_NAVIGATION",
    "TAB_KEY_PROPERTY",
    "TAB_KEY_TASK_CENTER",
    "TAB_KEY_WORKSPACE_FILTER",
    "export_tab_key",
    "folder_tab_key",
    "node_id_for_tab_key",
    "preview_tab_key",
]

TAB_KEY_PROPERTY = "fx_tab_key"
TAB_KEY_NAVIGATION = "fx_navigation_panel"
TAB_KEY_WORKSPACE_FILTER = "fx_workspace_filter"
TAB_KEY_TASK_CENTER = "fx_generation_task_center"

_FOLDER_PREFIX = "folder:"
_PREVIEW_PREFIX = "preview:"
_EXPORT_PREFIX = "export:"


def folder_tab_key(folder_id: str, *, projection_anchor: str | None = None) -> str:
    """
    文件夹浏览 Tab 的唯一键。

    普通文件夹按节点 id。引用目录的只读投影单独成键，避免和源文件夹的浏览页签混成一个。
    """
    if projection_anchor:
        return f"folder-ref:{projection_anchor}:{folder_id}"
    return f"{_FOLDER_PREFIX}{folder_id}"


def preview_tab_key(node_id: str) -> str:
    """文件预览 Tab 的唯一键。"""
    return f"{_PREVIEW_PREFIX}{node_id}"


def export_tab_key(node_id: str) -> str:
    """同一份地图的出图 Tab 唯一键。一份文件只保留一页出图。"""
    return f"{_EXPORT_PREFIX}{node_id}"


def node_id_for_tab_key(key: object) -> str | None:
    """从 ``folder:`` / ``preview:`` / ``export:`` 键中取出节点 id；固定功能页返回 ``None``。"""
    if not isinstance(key, str):
        return None
    if key.startswith("folder-ref:"):
        _anchor, _sep, folder_id = key[len("folder-ref:") :].partition(":")
        return folder_id or None
    if key.startswith(_FOLDER_PREFIX):
        return key[len(_FOLDER_PREFIX) :]
    if key.startswith(_PREVIEW_PREFIX):
        return key[len(_PREVIEW_PREFIX) :]
    if key.startswith(_EXPORT_PREFIX):
        return key[len(_EXPORT_PREFIX) :]
    return None
