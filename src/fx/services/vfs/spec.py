"""虚拟文件树的跨层约定：根节点 id、回收站标记键与领域异常。

这些常量与异常被 services 与 ui 两层共同引用，单独成模块以避免 :mod:`fx.services.virtual_fs`
与各用例子模块相互 import 形成环。
"""

from __future__ import annotations

ROOT_NODE_ID = "root"

# 工作空间内软删除所用回收站目录（根下唯一；以 extra 标记定位，避免用户改名后无法识别）。
RECYCLE_BIN_FOLDER_NAME = "回收站"
# 回收站文件夹在 extra 中的标记键（优先于固定中文名匹配）。
FX_RECYCLE_BIN_MARKER_KEY = "fx_recycle_bin"
# 软删除时写入被删项 extra，记录原父节点 id（便于日后还原）。
FX_TRASHED_FROM_PARENT_ID_KEY = "fx_trashed_from_parent_id"


class VirtualFsError(Exception):
    """领域 invariant 被破坏时抛出。"""


class ImportCancelled(Exception):
    """协作式取消：目录/文件批量导入中途停止（由 UI 线程 ``requestInterruption`` 触发）。"""


__all__ = [
    "FX_RECYCLE_BIN_MARKER_KEY",
    "FX_TRASHED_FROM_PARENT_ID_KEY",
    "RECYCLE_BIN_FOLDER_NAME",
    "ROOT_NODE_ID",
    "ImportCancelled",
    "VirtualFsError",
]
