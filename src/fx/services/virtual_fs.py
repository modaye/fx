"""虚拟文件树用例服务：CRUD、移动、排序、本地导入（复制到 data/blobs）。"""

from __future__ import annotations

import mimetypes
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlmodel import Session, select

from fx.domain.dtos import NodeDTO
from fx.domain.file_conflict import normalize_file_conflict_strategy
from fx.domain.storage_spec import new_blob_rel_key
from fx.domain.types import NodeKind
from fx.persistence.repository import NodeRepository
from fx.persistence.tables import VfsNodeRow
from fx.services.excel_metadata import EXCEL_VISIBLE_SHEETS_KEY, is_workbook_filename
from fx.services.local_import_filters import should_skip_local_import_filename
from fx.storage.port import StoragePort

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


class VirtualFsService:
    """协调元数据（SQLModel）与字节（StoragePort）。"""

    def __init__(self, session: Session, storage: StoragePort) -> None:
        self._session = session
        self._storage = storage
        self._repo = NodeRepository(session)

    # -- 查询 --
    def get(self, node_id: str) -> NodeDTO | None:
        return self._repo.get(node_id)

    def list_children(self, parent_id: str | None) -> list[NodeDTO]:
        return self._repo.list_children(parent_id)

    def list_children_ordered(self, parent_id: str) -> list[NodeDTO]:
        """
        与目录树展示一致的直接子节点列表（含根下回收站置末规则）。

        单次查询；树模型加载子行时应优先调用本方法，避免 ``list_children`` + ``ordered_child_ids`` 重复查库。
        """
        kids = self.list_children(parent_id)
        if parent_id != ROOT_NODE_ID:
            return kids
        b = self.find_recycle_bin_folder()
        if b is None:
            return kids
        ids = [n.id for n in kids]
        if b.id not in ids or ids[-1] == b.id:
            return kids
        rest = [n for n in kids if n.id != b.id]
        bin_node = next(n for n in kids if n.id == b.id)
        return rest + [bin_node]

    def ordered_child_ids(self, parent_id: str) -> list[str]:
        """
        与目录树模型一致的直接子节点 id 顺序。

        根目录下若存在系统「回收站」文件夹且尚未排在末尾，则移至末尾；
        与 :meth:`fx.ui.tree_model.VfsTreeModel` 内缓存规则一致，供删除/移动等计算行号使用。
        """
        return [n.id for n in self.list_children_ordered(parent_id)]

    def folder_has_children(self, parent_id: str) -> bool:
        """父文件夹是否含直接子节点（轻量查询）。"""
        return self._repo.folder_has_children(parent_id)

    def child_counts_for_parents(self, parent_ids: list[str]) -> dict[str, int]:
        """各父 id 的直接子节点个数（树展开时批量预取子文件夹是否有箭头）。"""
        return self._repo.child_counts_for_parents(parent_ids)

    def root_id(self) -> str:
        return ROOT_NODE_ID

    def subtree_node_ids(self, root_id: str) -> frozenset[str]:
        """返回子树内全部节点 id（含 ``root_id`` 自身），用于视图层清理缓存。"""
        return frozenset(self._repo.collect_descendant_ids(root_id))

    def list_all_nodes(self) -> list[NodeDTO]:
        """工作空间全部节点（单次 SQL）；供全局筛选等批量遍历场景。"""
        return self._repo.list_all_nodes()

    def node_depth(self, node_id: str) -> int:
        """节点到虚拟根的距离（根的直接子为 1）。"""
        d = 0
        cur: str | None = node_id
        while cur and cur != ROOT_NODE_ID:
            n = self.get(cur)
            if n is None:
                break
            cur = n.parent_id
            d += 1
        return d

    # -- 新建 --
    def _next_order(self, parent_id: str | None) -> int:
        children = self._repo.list_children(parent_id)
        if not children:
            return 0
        return max(c.order_index for c in children) + 1

    def create_folder(self, parent_id: str, name: str) -> NodeDTO:
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")
        if self._repo.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        row = VfsNodeRow(
            id=str(uuid.uuid4()),
            parent_id=parent_id,
            name=name,
            kind=NodeKind.FOLDER.value,
            order_index=self._next_order(parent_id),
            storage_key=None,
            mime_type="inode/directory",
            size_bytes=None,
            extra={},
        )
        self._session.add(row)
        self._session.commit()
        self._session.refresh(row)
        if parent_id == ROOT_NODE_ID:
            self.pin_recycle_bin_last_under_root()
        return self._repo.get(row.id)  # type: ignore[return-value]

    def create_file(
        self,
        parent_id: str,
        name: str,
        data: bytes | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")
        if self._repo.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        blob = new_blob_rel_key()
        if data is None:
            data = b""
        self._storage.write_bytes(blob, data)
        mime, _ = mimetypes.guess_type(name)
        extra_data = dict(extra) if extra else {}
        row = VfsNodeRow(
            id=str(uuid.uuid4()),
            parent_id=parent_id,
            name=name,
            kind=NodeKind.FILE.value,
            order_index=self._next_order(parent_id),
            storage_key=blob,
            mime_type=mime or "application/octet-stream",
            size_bytes=len(data),
            extra=extra_data,
        )
        self._session.add(row)
        self._session.commit()
        self._session.refresh(row)
        if parent_id == ROOT_NODE_ID:
            self.pin_recycle_bin_last_under_root()
        return self._repo.get(row.id)  # type: ignore[return-value]

    def find_child_folder_by_name(self, parent_id: str, folder_name: str) -> NodeDTO | None:
        """在文件夹下按名称查找**文件夹**节点（仅直接子级）。"""
        want = folder_name.strip()
        if not want:
            return None
        for ch in self.list_children(parent_id):
            if ch.is_folder and self._same_fs_name(ch.name, want):
                return ch
        return None

    def create_folder_resolving_name_conflict(
        self,
        parent_id: str,
        name: str,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        """
        创建文件夹并按 ``conflict`` 处理与现有子节点重名。

        Returns:
            新建或已存在（``overwrite`` 且同名项为文件夹时返回该文件夹）的节点；
            ``skip`` 且已存在同名项时为 ``None``。
        """
        name = (name or "").strip()
        if not name:
            raise VirtualFsError("文件夹名为空")
        policy = normalize_file_conflict_strategy(conflict)
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")

        if not self._repo.child_name_exists(parent_id, name):
            return self.create_folder(parent_id, name)

        existing_file = self.find_child_file_by_name(parent_id, name)
        if existing_file is not None:
            if policy == "skip":
                return None
            if policy == "overwrite":
                msg = f"已存在同名文件「{name}」，无法用文件夹覆盖"
                raise VirtualFsError(msg)
            unique = self._unique_name(parent_id, name)
            return self.create_folder(parent_id, unique)

        existing_folder = self.find_child_folder_by_name(parent_id, name)
        if existing_folder is not None:
            if policy == "skip":
                return None
            if policy == "overwrite":
                return existing_folder
            unique = self._unique_name(parent_id, name)
            return self.create_folder(parent_id, unique)

        return self.create_folder(parent_id, name)

    def write_file_resolving_name_conflict(
        self,
        parent_id: str,
        desired_name: str,
        data: bytes,
        *,
        extra: dict[str, Any] | None = None,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        """
        在目录下写入文件，按 ``conflict`` 处理与现有子节点重名。

        Returns:
            新建或覆盖后的文件节点；策略为 ``skip`` 且已存在同名文件（或同名文件夹且选择跳过）时为 ``None``。
        """
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")

        existing_file = self.find_child_file_by_name(parent_id, desired_name)
        if existing_file is not None:
            if conflict == "skip":
                return None
            if conflict == "overwrite":
                self.write_file_bytes(existing_file.id, data)
                if extra:
                    self.merge_node_extra(existing_file.id, extra)
                return self._repo.get(existing_file.id)  # type: ignore[return-value]
            desired_name = self.suggest_unique_file_name(parent_id, desired_name)
        elif self._repo.child_name_exists(parent_id, desired_name):
            if conflict == "skip":
                return None
            if conflict == "overwrite":
                msg = f"已存在同名文件夹「{desired_name}」，无法用文件覆盖"
                raise VirtualFsError(msg)
            desired_name = self.suggest_unique_file_name(parent_id, desired_name)

        return self.create_file(parent_id, desired_name, data, extra=extra)

    @staticmethod
    def _same_fs_name(a: str, b: str) -> bool:
        """同名比较：Windows 下忽略大小写。"""
        if sys.platform == "win32":
            return a.casefold() == b.casefold()
        return a == b

    def find_child_file_by_name(self, parent_id: str, filename: str) -> NodeDTO | None:
        """在文件夹下按文件名查找**文件**节点（不含子目录递归）。"""
        want = filename.strip()
        if not want:
            return None
        for ch in self.list_children(parent_id):
            if ch.is_file and self._same_fs_name(ch.name, want):
                return ch
        return None

    def ensure_folder(self, parent_id: str, name: str) -> NodeDTO:
        """若已存在同名文件夹则返回之，否则创建。"""
        name = name.strip()
        if not name:
            raise VirtualFsError("文件夹名为空")
        for ch in self.list_children(parent_id):
            if not self._same_fs_name(ch.name, name):
                continue
            if ch.is_folder:
                return ch
            raise VirtualFsError(f"已存在同名文件: {name}")
        return self.create_folder(parent_id, name)

    def ensure_folder_chain(self, parent_id: str, segments: list[str]) -> str:
        """逐级创建或进入子文件夹，返回最后一级文件夹的节点 id。"""
        cur = parent_id
        for seg in segments:
            cur = self.ensure_folder(cur, seg).id
        return cur

    # -- 重命名 --
    def rename(self, node_id: str, new_name: str) -> NodeDTO:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止重命名根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能重命名系统回收站")
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            raise VirtualFsError("节点不存在")
        if self._repo.child_name_exists(row.parent_id, new_name, exclude_id=node_id):
            raise VirtualFsError("同级已存在同名节点")
        row.name = new_name
        self._repo.save(row)
        self._session.commit()
        self._session.refresh(row)
        return self._repo.get(node_id)  # type: ignore[return-value]

    # -- 删除子树（硬删除：删 DB 行与 blob） --
    def _delete_blob_if_file(self, row: VfsNodeRow) -> None:
        if row.kind == NodeKind.FILE.value and row.storage_key:
            self._storage.remove_file(row.storage_key)

    def delete_subtree(self, node_id: str) -> None:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止删除根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能删除系统回收站")
        rows = {r.id: r for r in self._session.scalars(select(VfsNodeRow))}
        if node_id not in rows:
            raise VirtualFsError("节点不存在")
        subset = set(self._repo.collect_descendant_ids(node_id))
        remaining = set(subset)
        while remaining:
            parents_of = {rows[i].parent_id for i in remaining}
            has_child = {pid for pid in parents_of if pid in remaining}
            leaves = [i for i in remaining if i not in has_child]
            if not leaves:
                break
            for lid in leaves:
                self._delete_blob_if_file(rows[lid])
                self._session.delete(rows[lid])
            self._session.commit()
            remaining.difference_update(leaves)

    # -- 移动 --
    def _is_descendant(self, ancestor_id: str, node_id: str, rows: dict[str, VfsNodeRow]) -> bool:
        cur: str | None = node_id
        seen = 0
        while cur is not None and seen < 65536:
            if cur == ancestor_id:
                return True
            r = rows.get(cur)
            if r is None:
                break
            cur = r.parent_id
            seen += 1
        return False

    def move(self, node_id: str, new_parent_id: str) -> NodeDTO:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止移动根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能移动系统回收站")
        parent = self._repo.get(new_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点不存在或不是文件夹")
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            raise VirtualFsError("节点不存在")
        old_parent_id = row.parent_id
        rows = {r.id: r for r in self._session.scalars(select(VfsNodeRow))}
        if self._is_descendant(node_id, new_parent_id, rows):
            raise VirtualFsError("不能把节点移动到其子孙之下")
        if self._repo.child_name_exists(new_parent_id, row.name, exclude_id=node_id):
            raise VirtualFsError("目标目录下已存在同名节点")
        row.parent_id = new_parent_id
        row.order_index = self._next_order(new_parent_id)
        self._repo.save(row)
        self._session.commit()
        self._session.refresh(row)
        if old_parent_id == ROOT_NODE_ID or new_parent_id == ROOT_NODE_ID:
            self.pin_recycle_bin_last_under_root()
        return self._repo.get(node_id)  # type: ignore[return-value]

    def find_recycle_bin_folder(self) -> NodeDTO | None:
        """
        查找根下标记为回收站的文件夹。

        优先匹配 ``extra[fx_recycle_bin]``；否则兼容仅按固定中文名创建的早期数据。
        """
        for ch in self.list_children(ROOT_NODE_ID):
            if not ch.is_folder:
                continue
            ex = ch.extra or {}
            if ex.get(FX_RECYCLE_BIN_MARKER_KEY):
                return ch
            if self._same_fs_name(ch.name, RECYCLE_BIN_FOLDER_NAME):
                return ch
        return None

    def is_recycle_bin_root_folder(self, node_id: str) -> bool:
        """是否为根下标记为「回收站」的系统文件夹（不可重命名/移动/硬删）。"""
        b = self.find_recycle_bin_folder()
        return b is not None and b.id == node_id

    def pin_recycle_bin_last_under_root(self) -> None:
        """将回收站文件夹固定为根下子节点中的最后一项（仅调整 ``order_index``）。"""
        b = self.find_recycle_bin_folder()
        if b is None:
            return
        kids = [n.id for n in self.list_children(ROOT_NODE_ID)]
        if not kids or kids[-1] == b.id:
            return
        rest = [x for x in kids if x != b.id]
        for idx, nid in enumerate(rest + [b.id]):
            row = self._session.get(VfsNodeRow, nid)
            if row is None:
                continue
            row.order_index = idx
            self._repo.save(row)
        self._session.commit()

    def ensure_recycle_bin_folder(self) -> NodeDTO:
        """
        保证根下存在回收站文件夹：若不存在则创建 ``RECYCLE_BIN_FOLDER_NAME`` 并写入标记。

        若固定名与已存在节点冲突，则自动生成唯一文件夹名（仍带回收站标记）。
        """
        existing = self.find_recycle_bin_folder()
        if existing is not None:
            dto = self.merge_node_extra(existing.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
            self.pin_recycle_bin_last_under_root()
            return dto
        if not self._repo.child_name_exists(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME):
            folder = self.create_folder(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
            dto = self.merge_node_extra(folder.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
            self.pin_recycle_bin_last_under_root()
            return dto
        unique_name = self._unique_name(ROOT_NODE_ID, RECYCLE_BIN_FOLDER_NAME)
        folder = self.create_folder(ROOT_NODE_ID, unique_name)
        dto = self.merge_node_extra(folder.id, {FX_RECYCLE_BIN_MARKER_KEY: True})
        self.pin_recycle_bin_last_under_root()
        return dto

    def move_node_to_recycle_bin(self, node_id: str) -> NodeDTO:
        """
        软删除：将节点移动到根下「回收站」目录（整棵子树随父节点一起移动）。

        回收站自身、根节点、以及已在回收站内的节点不允许再次移入。
        若与回收站内已有项重名，则在移动前自动改名为唯一名称。
        """
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止删除根节点")
        node = self._repo.get(node_id)
        if node is None:
            raise VirtualFsError("节点不存在")
        bin_dto = self.ensure_recycle_bin_folder()
        bin_id = bin_dto.id
        if node_id == bin_id:
            raise VirtualFsError("不能将回收站移入回收站")
        rows = {r.id: r for r in self._session.scalars(select(VfsNodeRow))}
        if self._is_descendant(bin_id, node_id, rows):
            raise VirtualFsError("该项已在回收站中")
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            raise VirtualFsError("节点不存在")
        original_parent = row.parent_id
        trash_meta: dict[str, Any] = {FX_TRASHED_FROM_PARENT_ID_KEY: original_parent} if original_parent else {}
        if trash_meta:
            self.merge_node_extra(node_id, trash_meta)
        if self._repo.child_name_exists(bin_id, row.name, exclude_id=node_id):
            new_name = self._unique_name(bin_id, row.name)
            self.rename(node_id, new_name)
        return self.move(node_id, bin_id)

    def reorder_within_parent(self, parent_id: str | None, ordered_ids: list[str]) -> None:
        """在同一父节点下按给定顺序重写 ``order_index``。"""
        children = self._repo.list_children(parent_id)
        id_set = {c.id for c in children}
        if set(ordered_ids) != id_set:
            raise VirtualFsError("排序列表必须与当前子节点集合一致")
        for idx, nid in enumerate(ordered_ids):
            row = self._session.get(VfsNodeRow, nid)
            if row is None:
                continue
            row.order_index = idx
            self._repo.save(row)
        self._session.commit()
        if parent_id == ROOT_NODE_ID:
            self.pin_recycle_bin_last_under_root()

    # -- 文件内容 --
    def read_file_bytes(self, node_id: str) -> bytes:
        node = self._repo.get(node_id)
        if node is None or not node.is_file:
            raise VirtualFsError("不是可读文件节点")
        if not node.storage_key:
            raise VirtualFsError("文件缺少 storage_key")
        return self._storage.read_bytes(node.storage_key)

    def write_file_bytes(self, node_id: str, data: bytes) -> None:
        node = self._repo.get(node_id)
        if node is None or not node.is_file:
            raise VirtualFsError("不是可写文件节点")
        if not node.storage_key:
            raise VirtualFsError("文件缺少 storage_key")
        self._storage.write_bytes(node.storage_key, data)
        row = self._session.get(VfsNodeRow, node_id)
        if row:
            row.size_bytes = len(data)
            self._repo.save(row)
            self._session.commit()

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO:
        """合并写入节点的 ``extra`` JSON（用于列配置等 UI 状态）。"""
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止修改根节点元数据")
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            raise VirtualFsError("节点不存在")
        current = dict(row.extra_json_parsed())
        current.update(patch)
        row.extra = current
        self._repo.save(row)
        self._session.commit()
        self._session.refresh(row)
        return self._repo.get(node_id)  # type: ignore[return-value]

    def suggest_unique_file_name(self, parent_id: str, desired: str) -> str:
        """在指定文件夹下生成不与现有子节点冲突的文件名。"""
        return self._unique_name(parent_id, desired)

    def suggest_copy_name(self, parent_id: str, original: str) -> str:
        """生成 ``a copy.ext`` / ``a copy(1).ext`` 风格的副本名称。"""
        p = Path(original)
        if p.suffix and original != p.suffix:
            stem = original[: -len(p.suffix)]
            suffix = p.suffix
        else:
            stem = original
            suffix = ""
        first = f"{stem} copy{suffix}"
        if not self._repo.child_name_exists(parent_id, first):
            return first
        for i in range(1, 10000):
            candidate = f"{stem} copy({i}){suffix}"
            if not self._repo.child_name_exists(parent_id, candidate):
                return candidate
        raise VirtualFsError("无法生成副本名称")

    def clone_node_to_parent(self, node_id: str, target_parent_id: str, *, new_name: str | None = None) -> NodeDTO:
        """
        复制文件或文件夹子树到目标目录。

        ``new_name`` 为空时按 ``copy`` 命名规则生成副本名；文件内容与 ``extra`` 元数据一并复制。
        """
        node = self._repo.get(node_id)
        if node is None:
            raise VirtualFsError("节点不存在")
        parent = self._repo.get(target_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点无效")
        name = (new_name or "").strip() or self.suggest_copy_name(target_parent_id, node.name)
        if node.is_file:
            data = self.read_file_bytes(node_id)
            return self.create_file(target_parent_id, name, data, extra=dict(node.extra))
        folder = self.create_folder(target_parent_id, name)
        for child in self.list_children(node_id):
            self.clone_node_to_parent(child.id, folder.id, new_name=child.name)
        return folder

    # -- 从本地路径导入（复制到工作空间内；不保留外部引用） --
    def import_local_path(
        self,
        source: Path,
        target_parent_id: str,
        *,
        excel_visible_sheets: list[str] | None = None,
        on_file_imported: Callable[[str], None] | None = None,
        on_file_read_error: Callable[[Path, Exception], str] | None = None,
        conflict: str = "auto_rename",
        cancel_check: Callable[[], bool] | None = None,
    ) -> NodeDTO | None:
        """
        将单个文件或整个目录树复制到 ``target_parent_id`` 下。

        单文件导入时若以 ``~$`` 开头（Office 临时锁文件），直接返回 ``None`` 且不读盘。
        """
        source = source.resolve()
        if not source.exists():
            raise VirtualFsError("本地路径不存在")
        parent = self._repo.get(target_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点无效")
        if cancel_check and cancel_check():
            raise ImportCancelled()

        if source.is_file() and should_skip_local_import_filename(source.name):
            return None

        if source.is_file():
            while True:
                try:
                    data = source.read_bytes()
                    break
                except (OSError, PermissionError) as e:
                    if on_file_read_error is None:
                        raise
                    decision = on_file_read_error(source, e)
                    if decision == "retry":
                        if cancel_check and cancel_check():
                            raise ImportCancelled()
                        continue
                    if decision == "skip":
                        if on_file_imported is not None:
                            on_file_imported(source.name)
                        return None
                    raise ImportCancelled()
            file_extra: dict[str, Any] | None = None
            if excel_visible_sheets is not None and is_workbook_filename(source.name):
                file_extra = {EXCEL_VISIBLE_SHEETS_KEY: list(excel_visible_sheets)}
            dto = self.write_file_resolving_name_conflict(
                target_parent_id,
                source.name,
                data,
                extra=file_extra,
                conflict=conflict,
            )
            if on_file_imported is not None:
                on_file_imported(source.name)
            return dto

        if source.is_dir():
            return self._import_dir_recursive(
                source,
                target_parent_id,
                on_file_imported=on_file_imported,
                on_file_read_error=on_file_read_error,
                conflict=conflict,
                cancel_check=cancel_check,
            )

        raise VirtualFsError("不支持的路径类型")

    def _unique_name(self, parent_id: str, desired: str) -> str:
        if not self._repo.child_name_exists(parent_id, desired):
            return desired
        base = desired
        ext = ""
        if "." in desired and not desired.startswith("."):
            stem, ext_part = desired.rsplit(".", 1)
            base = stem
            ext = "." + ext_part
        for _ in range(256):
            candidate = f"{base}_{uuid.uuid4().hex[:8]}{ext}"
            if not self._repo.child_name_exists(parent_id, candidate):
                return candidate
        raise VirtualFsError("无法生成唯一文件名")

    def _import_dir_recursive(
        self,
        dir_path: Path,
        parent_id: str,
        *,
        on_file_imported: Callable[[str], None] | None = None,
        on_file_read_error: Callable[[Path, Exception], str] | None = None,
        conflict: str = "auto_rename",
        cancel_check: Callable[[], bool] | None = None,
    ) -> NodeDTO:
        if cancel_check and cancel_check():
            raise ImportCancelled()
        folder_name = self._unique_name(parent_id, dir_path.name)
        folder = self.create_folder(parent_id, folder_name)
        for child in sorted(dir_path.iterdir(), key=lambda p: p.name.lower()):
            if cancel_check and cancel_check():
                raise ImportCancelled()
            if child.is_dir():
                self._import_dir_recursive(
                    child,
                    folder.id,
                    on_file_imported=on_file_imported,
                    on_file_read_error=on_file_read_error,
                    conflict=conflict,
                    cancel_check=cancel_check,
                )
            elif child.is_file():
                if should_skip_local_import_filename(child.name):
                    continue
                self.import_local_path(
                    child,
                    folder.id,
                    on_file_imported=on_file_imported,
                    on_file_read_error=on_file_read_error,
                    conflict=conflict,
                    cancel_check=cancel_check,
                )
        return folder
