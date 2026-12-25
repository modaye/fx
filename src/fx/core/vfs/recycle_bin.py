"""根下「回收站」系统文件夹：定位、置末排序、确保存在、软删除与还原。

回收站以 ``extra[fx_recycle_bin]`` 标记为准（兼容早期仅按固定中文名创建的节点），并且始终排在
根目录最后一项。本模块只通过 :class:`RecycleBinHost` 描述的目录树能力工作，不接触会话与仓储，
以免与 :mod:`fx.core.vfs.service` 形成双向依赖。
"""

from __future__ import annotations

from typing import Any, Protocol

from fx.domain.dtos import NodeDTO
from fx.core.vfs.naming import same_fs_name, unique_name
from fx.core.vfs.spec import (
    FX_RECYCLE_BIN_MARKER_KEY,
    FX_TRASHED_FROM_PARENT_ID_KEY,
    RECYCLE_BIN_FOLDER_NAME,
    ROOT_NODE_ID,
    VirtualFsError,
)


class RecycleBinHost(Protocol):
    """回收站用例需要的目录树能力，由 :class:`~fx.core.vfs.service.VirtualFsService` 提供。"""

    def get(self, node_id: str) -> NodeDTO | None: ...

    def list_children(self, parent_id: str | None) -> list[NodeDTO]: ...

    def child_name_exists(self, parent_id: str, name: str, *, exclude_id: str | None = None) -> bool: ...

    def is_descendant(self, ancestor_id: str, node_id: str) -> bool: ...

    def create_folder(self, parent_id: str, name: str) -> NodeDTO: ...

    def rename(self, node_id: str, new_name: str) -> NodeDTO: ...

    def move(self, node_id: str, new_parent_id: str) -> NodeDTO: ...

    def apply_order_indices(self, ordered_ids: list[str]) -> None: ...

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO: ...


class RecycleBinService:
    """回收站策略的实现体；所有落库动作仍经宿主服务，保证与手工操作走同一条路径。"""

    def __init__(self, host: RecycleBinHost) -> None:
        self._host = host

    def find_folder(self) -> NodeDTO | None:
        """
        查找根下标记为回收站的文件夹。

        优先匹配 ``extra[fx_recycle_bin]``；否则兼容仅按固定中文名创建的早期数据。
        """
        for ch in self._host.list_children(ROOT_NODE_ID):
            if not ch.is_folder:
                continue
            ex = ch.extra or {}
            if ex.get(FX_RECYCLE_BIN_MARKER_KEY):
                return ch
            if same_fs_name(ch.name, RECYCLE_BIN_FOLDER_NAME):
                return ch
        return None

    def is_system_folder(self, node_id: str) -> bool:
        """是否为根下标记为「回收站」的系统文件夹（不可重命名/移动/硬删）。"""
        b = self.find_folder()
        return b is not None and b.id == node_id

    def order_for_ui(self, parent_id: str) -> list[NodeDTO]:
        """
        与目录树展示一致的直接子节点列表（含根下回收站置末规则）。

        单次查询；树模型加载子行时应优先调用本方法，避免 ``list_children`` + ``ordered_child_ids`` 重复查库。
        """
        kids = self._host.list_children(parent_id)
        if parent_id != ROOT_NODE_ID:
            return kids
        b = self.find_folder()
        if b is None:
            return kids
        ids = [n.id for n in kids]
        if b.id not in ids or ids[-1] == b.id:
            return kids
        rest = [n for n in kids if n.id != b.id]
        bin_node = next(n for n in kids if n.id == b.id)
        return rest + [bin_node]

    def pin_last_under_root(self) -> None:
        """将回收站文件夹固定为根下子节点中的最后一项（仅调整 ``order_index``）。"""
        b = self.find_folder()
        if b is None:
            return
        kids = [n.id for n in self._host.list_children(ROOT_NODE_ID)]
        if not kids or kids[-1] == b.id:
            return
        rest = [x for x in kids if x != b.id]
        self._host.apply_order_indices(rest + [b.id])

    def ensure_folder(self) -> NodeDTO:
        """
        保证根下存在回收站文件夹：若不存在则创建 ``RECYCLE_BIN_FOLDER_NAME`` 并写入标记。

        若固定名与已存在节点冲突，则自动生成唯一文件夹名（仍带回收站标记）。
        """
        host = self._host
        existing = self.find_folder()
        if existing is not None:
            dto = host.merge_node_extra(existing.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
            self.pin_last_under_root()
            return dto
        if not host.child_name_exists(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME):
            folder = host.create_folder(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
            dto = host.merge_node_extra(folder.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
            self.pin_last_under_root()
            return dto
        unique = unique_name(host, ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        folder = host.create_folder(ROOT_NODE_ID, unique)
        dto = host.merge_node_extra(folder.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
        self.pin_last_under_root()
        return dto

    def move_to_trash(self, node_id: str) -> NodeDTO:
        """
        软删除：将节点移动到根下「回收站」目录（整棵子树随父节点一起移动）。

        回收站自身、根节点、以及已在回收站内的节点不允许再次移入。
        若与回收站内已有项重名，则在移动前自动改名为唯一名称。
        """
        host = self._host
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止删除根节点")
        node = host.get(node_id)
        if node is None:
            raise VirtualFsError("节点不存在")
        bin_dto = self.ensure_folder()
        bin_id = bin_dto.id
        if node_id == bin_id:
            raise VirtualFsError("不能将回收站移入回收站")
        if host.is_descendant(bin_id, node_id):
            raise VirtualFsError("该项已在回收站中")
        original_parent = node.parent_id
        trash_meta: dict[str, Any] = {FX_TRASHED_FROM_PARENT_ID_KEY: original_parent} if original_parent else {}
        if trash_meta:
            host.merge_node_extra(node_id, trash_meta)
        if host.child_name_exists(bin_id, node.name, exclude_id=node_id):
            host.rename(node_id, unique_name(host, bin_id, node.name))
        return host.move(node_id, bin_id)

    def restore_from_trash(self, node_id: str) -> NodeDTO:
        """
        把回收站中的项移回原父节点。

        选中回收站内的子孙时，还原它在回收站下的那一层祖先。
        原父节点已不存在、或原父节点也在回收站里时，还原到工作区根下。
        目标目录重名时先改成唯一名称。还原后清除原父节点记录。
        """
        host = self._host
        bin_dto = self.find_folder()
        if bin_dto is None:
            raise VirtualFsError("回收站不存在")
        node = host.get(node_id)
        if node is None:
            raise VirtualFsError("节点不存在")
        if node_id == bin_dto.id:
            raise VirtualFsError("不能还原回收站本身")
        if node.parent_id != bin_dto.id and not host.is_descendant(bin_dto.id, node_id):
            raise VirtualFsError("该项不在回收站中")
        top = node
        while top.parent_id is not None and top.parent_id != bin_dto.id:
            parent = host.get(top.parent_id)
            if parent is None:
                break
            top = parent
        extra = top.extra if isinstance(top.extra, dict) else {}
        origin_id = extra.get(FX_TRASHED_FROM_PARENT_ID_KEY)
        target_id = ROOT_NODE_ID
        if isinstance(origin_id, str) and origin_id:
            origin = host.get(origin_id)
            if (
                origin is not None
                and origin.is_folder
                and origin.id != bin_dto.id
                and not host.is_descendant(bin_dto.id, origin.id)
            ):
                target_id = origin.id
        if host.child_name_exists(target_id, top.name, exclude_id=top.id):
            host.rename(top.id, unique_name(host, target_id, top.name))
        restored = host.move(top.id, target_id)
        host.merge_node_extra(top.id, {FX_TRASHED_FROM_PARENT_ID_KEY: None})
        return restored
