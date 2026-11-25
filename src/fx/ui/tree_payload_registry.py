"""目录树行的 ``internalPointer`` 载荷登记表：节点 id 与 Excel 虚拟工作表行。

原生 ``str`` 不能直接作为 ``internalPointer``：Shiboken 在 Qt 视图拖拽/重绘过程中持有野指针会崩溃，
所以每个载荷都是一个挂在模型上的 :class:`QObject`。本模块只负责登记、复用与延迟释放这些对象，
行号与结构同步仍由 :class:`~fx.ui.tree_model.VfsTreeModel` 决定。
"""

from __future__ import annotations

from collections.abc import Collection

from loguru import logger
from PySide6.QtCore import QObject

from fx.ui.qt_lifetime import is_alive


class NodeIndexPayload(QObject):
    """普通 VFS 节点行：持有节点 id 作为 ``internalPointer`` 载荷。"""

    __slots__ = ("node_id",)

    def __init__(self, node_id: str, model: QObject) -> None:
        super().__init__(model)
        self.node_id = node_id


class ExcelSheetPayload(QObject):
    """工作簿下虚拟工作表行：非 VFS 节点，指向父工作簿节点 id。"""

    __slots__ = ("workbook_id", "sheet_name")

    def __init__(self, workbook_id: str, sheet_name: str, model: QObject) -> None:
        super().__init__(model)
        self.workbook_id = workbook_id
        self.sheet_name = sheet_name


class ReferenceLinkPayload(QObject):
    """引用目录投影中的一行：指向真实节点，但父级是引用目录而不是原父目录。"""

    __slots__ = ("anchor_id", "target_id")

    def __init__(self, anchor_id: str, target_id: str, model: QObject) -> None:
        super().__init__(model)
        self.anchor_id = anchor_id
        self.target_id = target_id


def node_id_of_payload(ptr: object | None) -> str:
    """从 ``internalPointer`` 取节点 id；载荷类型不对时抛错（调用方据此判定为无效索引）。"""
    if isinstance(ptr, NodeIndexPayload):
        return ptr.node_id
    msg = f"无效的模型索引载荷: {type(ptr)!r}"
    raise TypeError(msg)


def excel_sheet_of_payload(ptr: object | None) -> tuple[str, str] | None:
    """若载荷是虚拟工作表行，返回 ``(workbook_node_id, sheet_name)``，否则 ``None``。"""
    if isinstance(ptr, ExcelSheetPayload):
        return (ptr.workbook_id, ptr.sheet_name)
    return None


class TreePayloadRegistry:
    """按 id 复用载荷对象，并保证只在模型仍然存活时释放它们。"""

    def __init__(self, owner: QObject) -> None:
        self._owner = owner
        self._nodes: dict[str, NodeIndexPayload] = {}
        self._sheets: dict[tuple[str, str], ExcelSheetPayload] = {}
        self._links: dict[tuple[str, str], ReferenceLinkPayload] = {}

    def node_payload(self, node_id: str) -> NodeIndexPayload:
        p = self._nodes.get(node_id)
        if p is None:
            p = NodeIndexPayload(node_id, self._owner)
            self._nodes[node_id] = p
        return p

    def sheet_payload(self, workbook_id: str, sheet_name: str) -> ExcelSheetPayload:
        key = (workbook_id, sheet_name)
        p = self._sheets.get(key)
        if p is None:
            p = ExcelSheetPayload(workbook_id, sheet_name, self._owner)
            self._sheets[key] = p
        return p

    def link_payload(self, anchor_id: str, target_id: str) -> ReferenceLinkPayload:
        """同一对引用目录与目标节点复用同一个载荷，避免刷新时索引悬空。"""
        key = (anchor_id, target_id)
        p = self._links.get(key)
        if p is None:
            p = ReferenceLinkPayload(anchor_id, target_id, self._owner)
            self._links[key] = p
        return p

    def clear(self) -> None:
        """模型结构重置前释放全部载荷（节点、虚拟工作表行与引用投影）。"""
        to_drop = list(self._nodes.values()) + list(self._sheets.values()) + list(self._links.values())
        self._nodes.clear()
        self._sheets.clear()
        self._links.clear()
        for p in to_drop:
            p.deleteLater()

    def drop_workbook_sheets(self, workbook_id: str) -> None:
        """工作簿重命名后其虚拟子行 key 已失效，丢弃这些载荷。"""
        for key in [k for k in self._sheets if k[0] == workbook_id]:
            sp = self._sheets.pop(key, None)
            if sp is not None:
                sp.deleteLater()

    def drop_subtree(self, subtree_ids: Collection[str]) -> None:
        """
        在 ``endRemoveRows`` / ``endResetModel`` 之后释放子树索引载荷。

        若在 ``beginRemoveRows`` 与 ``endRemoveRows`` 之间对 ``internalPointer`` 执行
        ``deleteLater()``，部分 Qt 版本在收敛布局时仍可能短暂访问已释放对象导致崩溃。
        """
        if not is_alive(self._owner):
            return
        logger.debug(
            "detach subtree payloads: {} node(s), {} sheet payload key(s)",
            len(subtree_ids),
            sum(1 for k in self._sheets if k[0] in subtree_ids),
        )
        for nid in subtree_ids:
            p = self._nodes.pop(nid, None)
            if p is not None:
                p.deleteLater()
        for key in [k for k in self._sheets if k[0] in subtree_ids]:
            sp = self._sheets.pop(key, None)
            if sp is not None:
                sp.deleteLater()
        for key in [k for k in self._links if k[0] in subtree_ids or k[1] in subtree_ids]:
            link = self._links.pop(key, None)
            if link is not None:
                link.deleteLater()


__all__ = [
    "ExcelSheetPayload",
    "NodeIndexPayload",
    "ReferenceLinkPayload",
    "TreePayloadRegistry",
    "excel_sheet_of_payload",
    "node_id_of_payload",
]
