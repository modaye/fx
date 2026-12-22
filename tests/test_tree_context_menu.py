"""左侧树右键菜单：表头展开/折叠、选中行导出与根节点回退。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QWidget

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.services.virtual_fs import ROOT_NODE_ID
from fx.ui import tree_context_menu
from fx.ui.tree_context_menu import TreeContextMenuController


def _node(node_id: str) -> NodeDTO:
    now = datetime(2026, 1, 1)
    return NodeDTO(
        id=node_id,
        parent_id=None,
        name=node_id,
        kind=NodeKind.FOLDER,
        order_index=0,
        storage_key=None,
        mime_type=None,
        size_bytes=None,
        extra={},
        created_at=now,
        updated_at=now,
    )


class _FakeModel:
    def __init__(self, sheets: dict[int, tuple[str, str]] | None = None, nodes: dict[int, str] | None = None) -> None:
        self.sheets = sheets or {}
        self.nodes = nodes or {}

    def excel_sheet_from_index(self, index) -> tuple[str, str] | None:  # noqa: ANN001
        return self.sheets.get(index.row())

    def node_id_from_index(self, index) -> str | None:  # noqa: ANN001
        return self.nodes.get(index.row())

    def reference_link_from_index(self, index) -> tuple[str, str] | None:  # noqa: ANN001
        del index
        return None


class _FakeVfs:
    def __init__(self, nodes: dict[str, NodeDTO]) -> None:
        self._nodes = nodes

    def get(self, node_id: str) -> NodeDTO | None:
        return self._nodes.get(node_id)


class _FakeHeader:
    def mapToGlobal(self, pos):  # noqa: ANN001
        return ("header", pos)


class _FakeView:
    def __init__(self, index, selected: list | None = None) -> None:  # noqa: ANN001
        self._index = index
        self._selected = list(selected or [])
        self._header = _FakeHeader()
        self.mapped_pos: object | None = None
        self.expand_calls = 0
        self.collapse_calls = 0

    def indexAt(self, pos):  # noqa: ANN001
        return self._index

    def selectionModel(self):  # noqa: ANN001
        return SimpleNamespace(selectedRows=lambda: list(self._selected))

    def header(self) -> _FakeHeader:
        return self._header

    def mapToGlobal(self, pos):  # noqa: ANN001
        self.mapped_pos = pos
        return ("view", pos)

    def expandAll(self) -> None:
        self.expand_calls += 1

    def collapseAll(self) -> None:
        self.collapse_calls += 1


class _FakeMenu:
    instances: list[_FakeMenu] = []

    def __init__(self, parent=None) -> None:  # noqa: ANN001
        self.parent = parent
        self.actions: list = []
        self.exec_pos: object | None = None
        type(self).instances.append(self)

    def addAction(self, action) -> None:  # noqa: ANN001
        self.actions.append(action)

    def exec(self, pos) -> None:  # noqa: ANN001
        self.exec_pos = pos


class _FakeRegistry:
    def __init__(self) -> None:
        self.contexts: list = []

    def populate_menu(self, menu, ctx) -> None:  # noqa: ANN001
        self.contexts.append(ctx)
        menu.addAction("节点动作")


def _build(*, index, workspace, model=None, selected=None):  # noqa: ANN001
    host_widget = QWidget()
    view = _FakeView(index, selected)
    registry = _FakeRegistry()
    ctl = TreeContextMenuController(
        host=SimpleNamespace(widget=lambda: host_widget),  # type: ignore[arg-type]
        view=view,  # type: ignore[arg-type]
        action_registry=registry,  # type: ignore[arg-type]
        workspace=workspace,  # type: ignore[arg-type]
    )
    ctl.bind_model(model)
    return ctl, view, registry, host_widget


def _workspace(vfs: _FakeVfs):  # noqa: ANN001
    return SimpleNamespace(catalog=object(), require_vfs=lambda: vfs)


def _items() -> QStandardItemModel:
    return QStandardItemModel(4, 1)


def test_header_menu_expands_and_collapses(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    _FakeMenu.instances.clear()
    items = _items()
    ctl, view, _, _ = _build(index=items.index(0, 0), workspace=_workspace(_FakeVfs({})), model=_FakeModel())

    ctl.show_for_header("header-pos")

    menu = _FakeMenu.instances[-1]
    assert [a.text() for a in menu.actions] == ["全部展开", "全部折叠"]
    assert menu.exec_pos == ("header", "header-pos")

    menu.actions[0].trigger()
    menu.actions[1].trigger()
    assert view.expand_calls == 1
    assert view.collapse_calls == 1


def test_header_menu_requires_bound_model(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    _FakeMenu.instances.clear()
    items = _items()
    ctl, _, _, _ = _build(index=items.index(0, 0), workspace=_workspace(_FakeVfs({})), model=None)

    ctl.show_for_header("header-pos")

    assert _FakeMenu.instances == []


def test_selected_rows_take_precedence_and_dedup_sheets(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    items = _items()
    vfs = _FakeVfs({"wb-1": _node("wb-1"), "n-index": _node("n-index")})
    model = _FakeModel(sheets={0: ("wb-1", "S1"), 1: ("wb-1", "S2")})
    selected = [items.index(0, 0), items.index(1, 0)]
    ctl, view, registry, _ = _build(
        index=items.index(3, 0), workspace=_workspace(vfs), model=model, selected=selected
    )

    ctl.show_for_index("node-pos")

    assert [n.id for n in registry.contexts[-1].selected_nodes] == ["wb-1"]
    assert view.mapped_pos == "node-pos"
    assert _FakeMenu.instances[-1].exec_pos == ("view", "node-pos")


def test_index_used_when_no_selection(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    items = _items()
    vfs = _FakeVfs({"n-1": _node("n-1")})
    ctl, _, registry, _ = _build(
        index=items.index(2, 0), workspace=_workspace(vfs), model=_FakeModel(nodes={2: "n-1"})
    )

    ctl.show_for_index("pos")

    assert [n.id for n in registry.contexts[-1].selected_nodes] == ["n-1"]


def test_falls_back_to_root_node(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    items = _items()
    vfs = _FakeVfs({ROOT_NODE_ID: _node(ROOT_NODE_ID)})
    ctl, _, registry, _ = _build(
        index=items.index(9, 0), workspace=_workspace(vfs), model=_FakeModel()
    )

    ctl.show_for_index("pos")

    assert [n.id for n in registry.contexts[-1].selected_nodes] == [ROOT_NODE_ID]


def test_missing_root_keeps_menu_without_nodes(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    items = _items()
    ctl, _, registry, _ = _build(
        index=items.index(9, 0), workspace=_workspace(_FakeVfs({})), model=_FakeModel()
    )

    ctl.show_for_index("pos")

    assert registry.contexts[-1].selected_nodes == []


def test_show_for_index_requires_catalog_and_model(qtbot, monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(tree_context_menu, "QMenu", _FakeMenu)
    _FakeMenu.instances.clear()
    items = _items()
    no_catalog = SimpleNamespace(catalog=None, require_vfs=lambda: (_ for _ in ()).throw(AssertionError))
    ctl, _, _, _ = _build(index=items.index(0, 0), workspace=no_catalog, model=_FakeModel())
    ctl.show_for_index("pos")

    ctl2, _, _, _ = _build(
        index=items.index(0, 0), workspace=_workspace(_FakeVfs({})), model=None
    )
    ctl2.show_for_index("pos")

    assert _FakeMenu.instances == []
