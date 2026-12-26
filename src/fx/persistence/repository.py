"""VfsNode 仓储：查询与事务性更新。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import case, func, select
from sqlmodel import Session

from fx.core.vfs.naming import fs_names_are_case_insensitive, same_fs_name
from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.persistence.tables import VfsNodeRow


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _row_to_dto(row: VfsNodeRow) -> NodeDTO:
    return NodeDTO(
        id=row.id,
        parent_id=row.parent_id,
        name=row.name,
        kind=NodeKind(row.kind),
        order_index=row.order_index,
        storage_key=row.storage_key,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        extra=row.extra_json_parsed(),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class NodeRepository:
    """封装对 ``VfsNodeRow`` 的访问，保持 SQL 不泄漏到 UI。"""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, node_id: str) -> NodeDTO | None:
        row = self._session.get(VfsNodeRow, node_id)
        return _row_to_dto(row) if row else None

    def list_children(self, parent_id: str | None) -> list[NodeDTO]:
        stmt = (
            select(VfsNodeRow)
            .where(VfsNodeRow.parent_id == parent_id)
            .order_by(
                case((VfsNodeRow.kind == NodeKind.FOLDER.value, 0), else_=1),
                VfsNodeRow.order_index,
                VfsNodeRow.name,
            )
        )
        rows = list(self._session.scalars(stmt))
        return [_row_to_dto(r) for r in rows]

    def folder_has_children(self, parent_id: str) -> bool:
        """是否存在至少一个直接子节点（单次 ``LIMIT 1`` 查询，供树 ``hasChildren`` 懒判断）。"""
        stmt = select(VfsNodeRow.id).where(VfsNodeRow.parent_id == parent_id).limit(1)
        return self._session.scalar(stmt) is not None

    def child_counts_for_parents(self, parent_ids: list[str]) -> dict[str, int]:
        """批量统计各父节点直接子节点数量（展开大目录时避免对每个子文件夹单独 ``list_children``）。"""
        if not parent_ids:
            return {}
        stmt = (
            select(VfsNodeRow.parent_id, func.count())
            .where(VfsNodeRow.parent_id.in_(parent_ids))
            .group_by(VfsNodeRow.parent_id)
        )
        out: dict[str, int] = {}
        for pid, cnt in self._session.execute(stmt):
            if pid is not None:
                out[str(pid)] = int(cnt)
        return out

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        if fs_names_are_case_insensitive():
            rows = list(self._session.scalars(select(VfsNodeRow).where(VfsNodeRow.parent_id == parent_id)))
            return any(
                same_fs_name(row.name, name) and (exclude_id is None or row.id != exclude_id)
                for row in rows
            )
        stmt = select(VfsNodeRow).where(VfsNodeRow.parent_id == parent_id, VfsNodeRow.name == name)
        rows = list(self._session.scalars(stmt))
        if exclude_id is None:
            return len(rows) > 0
        return any(r.id != exclude_id for r in rows)

    def insert(self, row: VfsNodeRow) -> NodeDTO:
        self._session.add(row)
        self._session.flush()
        self._session.refresh(row)
        return _row_to_dto(row)

    def save(self, row: VfsNodeRow) -> None:
        row.updated_at = _utc_now()
        self._session.add(row)

    def create_node(
        self,
        *,
        node_id: str,
        parent_id: str | None,
        name: str,
        kind: str,
        order_index: int,
        storage_key: str | None,
        mime_type: str | None,
        size_bytes: int | None,
        extra: dict | None = None,
    ) -> NodeDTO:
        """插入一个新节点并返回 DTO。ORM 行只留在仓储内。"""
        row = VfsNodeRow(
            id=node_id,
            parent_id=parent_id,
            name=name,
            kind=kind,
            order_index=order_index,
            storage_key=storage_key,
            mime_type=mime_type,
            size_bytes=size_bytes,
            extra=dict(extra or {}),
        )
        self._session.add(row)
        return _row_to_dto(row)

    def rename(self, node_id: str, new_name: str) -> NodeDTO | None:
        """改节点名称。节点不存在时返回 ``None``。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            return None
        row.name = new_name
        self.save(row)
        return _row_to_dto(row)

    def relocate(self, node_id: str, new_parent_id: str, order_index: int) -> NodeDTO | None:
        """改父节点与排序。节点不存在时返回 ``None``。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            return None
        row.parent_id = new_parent_id
        row.order_index = order_index
        self.save(row)
        return _row_to_dto(row)

    def set_order_index(self, node_id: str, order_index: int) -> None:
        """只改排序。节点不存在时忽略。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            return
        row.order_index = order_index
        self.save(row)

    def update_file_storage(self, node_id: str, storage_key: str, size_bytes: int) -> NodeDTO | None:
        """更新文件节点的 blob 键与大小。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            return None
        row.storage_key = storage_key
        row.size_bytes = size_bytes
        self.save(row)
        return _row_to_dto(row)

    def merge_extra(self, node_id: str, patch: dict) -> NodeDTO | None:
        """合并写入 ``extra``。节点不存在时返回 ``None``。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is None:
            return None
        current = dict(row.extra_json_parsed())
        current.update(patch)
        row.extra = current
        self.save(row)
        return _row_to_dto(row)

    def refresh_node(self, node_id: str) -> None:
        """从数据库刷新节点行。节点不存在时忽略。"""
        row = self._session.get(VfsNodeRow, node_id)
        if row is not None:
            self._session.refresh(row)

    def delete_nodes(self, node_ids: list[str]) -> None:
        """按给定 id 删除节点行，并立刻 flush。"""
        for node_id in node_ids:
            self.delete_node(node_id)
        self._session.flush()

    def count_storage_key_users(self, storage_key: str, *, exclude_id: str | None = None) -> int:
        """还有多少个节点引用这个 blob。内容寻址后多个节点会共用同一份字节。"""
        stmt = select(func.count()).select_from(VfsNodeRow).where(VfsNodeRow.storage_key == storage_key)
        if exclude_id is not None:
            stmt = stmt.where(VfsNodeRow.id != exclude_id)
        return int(self._session.scalar(stmt) or 0)

    def delete_node(self, node_id: str) -> None:
        row = self._session.get(VfsNodeRow, node_id)
        if row:
            self._session.delete(row)

    def collect_descendant_ids(self, root_id: str) -> list[str]:
        """广度优先收集子树全部 id（含 root_id）。"""
        out: list[str] = [root_id]
        frontier: list[str] = [root_id]
        while frontier:
            pid = frontier.pop()
            stmt = select(VfsNodeRow).where(VfsNodeRow.parent_id == pid)
            for child in self._session.scalars(stmt):
                out.append(child.id)
                frontier.append(child.id)
        return out

    def list_all_nodes(self) -> list[NodeDTO]:
        """单次查询返回工作空间内全部节点（供全局筛选等批量场景，避免 N+1）。"""
        rows = list(self._session.scalars(select(VfsNodeRow)))
        return [_row_to_dto(r) for r in rows]
