"""侧边栏目录树调试开关（环境变量），供 ``VfsTreeModel`` / ``VfsDropTreeView`` 共用。"""

from __future__ import annotations

import os


def sidebar_tree_debug_enabled() -> bool:
    """
    若设置环境变量 ``FX_SIDEBAR_TREE_DEBUG`` 为 ``1`` / ``true`` / ``yes`` / ``on``（不区分大小写），
    则输出与拖放、MIME 相关的 ``loguru`` 调试日志，便于排查偶发崩溃或拖放异常。
    """
    return os.environ.get("FX_SIDEBAR_TREE_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")


__all__ = ["sidebar_tree_debug_enabled"]
