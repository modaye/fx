"""左侧树的右键菜单：表头全部展开/折叠，节点菜单交给动作注册表。

节点菜单先按选中行导出 VFS 节点（虚拟 Excel 工作表行解析为其工作簿并去重），
空白处右键则回退到虚拟根节点。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QTreeView

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import spec_from_extra
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.session import WorkspaceSession
from fx.ui.action_registry import ActionContext, ActionRegistry
from fx.presentation.ports.host import HostShell
from fx.ui.tree_model import VfsTreeModel

__all__ = ["TreeContextMenuController"]


class TreeContextMenuController:
    """持有视图/模型引用，按右键位置构造表头菜单与节点菜单。"""

    def __init__(
        self,
        *,
        host: HostShell,
        view: QTreeView,
        action_registry: ActionRegistry,
        workspace: WorkspaceSession,
    ) -> None:
        self._host = host
        self._view = view
        self._action_registry = action_registry
        self._workspace = workspace
        self._model: VfsTreeModel | None = None

    def bind_model(self, model: VfsTreeModel | None) -> None:
        """工作区首次绑定或切换时更新模型引用。"""
        self._model = model

    def show_for_header(self, pos) -> None:  # noqa: ANN001
        """表头（工作空间名）右键：全部展开 / 全部折叠。"""
        if self._model is None:
            return
        hdr = self._view.header()
        menu = QMenu(self._host.widget())
        act_expand = QAction("全部展开", self._host.widget())
        act_expand.triggered.connect(self._expand_all)
        act_collapse = QAction("全部折叠", self._host.widget())
        act_collapse.triggered.connect(self._collapse_all)
        menu.addAction(act_expand)
        menu.addAction(act_collapse)
        menu.exec(hdr.mapToGlobal(pos))

    def show_for_index(self, pos) -> None:  # noqa: ANN001
        index = self._view.indexAt(pos)
        if self._workspace.catalog is None or self._model is None:
            return
        vfs = self._workspace.require_vfs()
        nodes: list[NodeDTO] = []
        structure_lock = ""
        preferred_sheet = ""
        if index.isValid():
            selected = list(self._view.selectionModel().selectedRows())
            nodes, structure_lock, preferred_sheet = self._context_dtos(vfs, selected)
            if not nodes:
                nodes, structure_lock, preferred_sheet = self._context_dtos(vfs, [index])
        if not nodes:
            pnode = vfs.get(ROOT_NODE_ID)
            if pnode is not None:
                nodes.append(pnode)
        menu = QMenu(self._host.widget())
        ctx = ActionContext(
            vfs=vfs,
            host=self._host,
            selected_nodes=nodes,
            structure_lock=structure_lock,
            preferred_sheet_name=preferred_sheet,
        )
        self._action_registry.populate_menu(menu, ctx)
        menu.exec(self._view.mapToGlobal(pos))

    def _context_dtos(
        self, vfs: VirtualFsService, indexes: list
    ) -> tuple[list[NodeDTO], str, str]:
        """树索引导出 VFS 节点，并标出这次选择是不是引用投影。

        若点在 Excel 虚拟工作表行上，第三项返回该工作表名（多选时取第一个）。
        """
        if self._model is None:
            return [], "", ""
        seen: set[str] = set()
        out: list[NodeDTO] = []
        projected = False
        reference_hits = 0
        preferred_sheet = ""
        for idx in indexes:
            if not idx.isValid():
                continue
            sh = self._model.excel_sheet_from_index(idx)
            if sh is not None:
                wb_id, sheet_name = sh
                if not preferred_sheet and sheet_name.strip():
                    preferred_sheet = sheet_name.strip()
                if wb_id not in seen:
                    n = vfs.get(wb_id)
                    if n is not None:
                        out.append(n)
                        seen.add(wb_id)
                continue
            link = self._model.reference_link_from_index(idx)
            if link is not None:
                projected = True
                _anchor_id, target_id = link
                if target_id in seen:
                    continue
                n = vfs.get(target_id)
                if n is not None:
                    out.append(n)
                    seen.add(target_id)
                continue
            nid = self._model.node_id_from_index(idx)
            if nid is None or nid in seen:
                continue
            n = vfs.get(nid)
            if n is not None:
                out.append(n)
                seen.add(nid)
                if spec_from_extra(n.extra) is not None:
                    reference_hits += 1
        if projected:
            return out, "projection", preferred_sheet
        if reference_hits == 1 and len(out) == 1:
            return out, "reference", preferred_sheet
        return out, "", preferred_sheet

    def _expand_all(self) -> None:
        if self._model is not None:
            self._view.expandAll()

    def _collapse_all(self) -> None:
        if self._model is not None:
            self._view.collapseAll()
