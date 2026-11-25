"""左侧树单击防抖与双击转发：目标暂存、修饰键取消、Word 文档延后打开。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QApplication, QTreeView

from fx.ui.tree_click_open import TreeClickOpener


class _FakeTreeModel:
    """按行号返回工作表/节点，模拟 ``VfsTreeModel`` 的两个索引解析入口。"""

    def __init__(self, sheets: dict[int, tuple[str, str]] | None = None, nodes: dict[int, str] | None = None) -> None:
        self.sheets = sheets or {}
        self.nodes = nodes or {}

    def excel_sheet_from_index(self, index) -> tuple[str, str] | None:  # noqa: ANN001
        return self.sheets.get(index.row())

    def node_id_from_index(self, index) -> str | None:  # noqa: ANN001
        return self.nodes.get(index.row())

    def reference_link_from_index(self, index) -> None:  # noqa: ANN001
        return None


class _FakeSink:
    def __init__(self, model: _FakeTreeModel | None, word_ids: tuple[str, ...] = ()) -> None:
        self.model = model
        self.word_ids = set(word_ids)
        self.calls: list[tuple[str, ...]] = []

    def tree_model(self) -> _FakeTreeModel | None:
        return self.model

    def open_node(self, node_id: str) -> None:
        self.calls.append(("node", node_id))

    def open_excel_sheet(self, workbook_id: str, sheet_name: str) -> None:
        self.calls.append(("sheet", workbook_id, sheet_name))

    def open_reference_link(self, anchor_id: str, target_id: str) -> None:
        self.calls.append(("ref", anchor_id, target_id))

    def is_word_file_node_id(self, node_id: str) -> bool:
        return node_id in self.word_ids


def _rig(qtbot, sink):  # noqa: ANN001
    view = QTreeView()
    qtbot.addWidget(view)
    items = QStandardItemModel(4, 2)
    opener = TreeClickOpener(view, sink)
    return opener, items


def test_click_opens_node_after_debounce(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "n-1"}))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(0, 0))
    assert sink.calls == []

    qtbot.waitUntil(lambda: bool(sink.calls), timeout=3000)
    assert sink.calls == [("node", "n-1")]


def test_click_on_sheet_row_opens_sheet(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(sheets={1: ("wb-1", "Sheet1")}))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(1, 0))
    qtbot.waitUntil(lambda: bool(sink.calls), timeout=3000)

    assert sink.calls == [("sheet", "wb-1", "Sheet1")]


def test_second_click_replaces_pending_target(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "n-1", 2: "n-2"}))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(0, 0))
    opener.on_clicked(items.index(2, 0))
    qtbot.waitUntil(lambda: bool(sink.calls), timeout=3000)

    assert sink.calls == [("node", "n-2")]


def test_cancel_pending_drops_open(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "n-1"}))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(0, 0))
    opener.cancel_pending()
    qtbot.wait(360)

    assert sink.calls == []


def test_modifier_click_does_not_open(qtbot, monkeypatch) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "n-1"}))
    opener, items = _rig(qtbot, sink)
    monkeypatch.setattr(QApplication, "keyboardModifiers", staticmethod(lambda: Qt.KeyboardModifier.ControlModifier))

    opener.on_clicked(items.index(0, 0))
    assert opener._pending_open_target is None
    qtbot.wait(360)

    assert sink.calls == []


def test_word_file_click_only_selects_and_double_click_opens(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "doc-1"}), word_ids=("doc-1",))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(0, 0))
    qtbot.wait(360)
    assert sink.calls == []

    opener.on_double_clicked(items.index(0, 0))
    assert sink.calls == [("node", "doc-1")]


def test_double_click_sheet_opens_sheet(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(sheets={1: ("wb-1", "Sheet1")}))
    opener, items = _rig(qtbot, sink)

    opener.on_double_clicked(items.index(1, 0))

    assert sink.calls == [("sheet", "wb-1", "Sheet1")]


def test_double_click_plain_node_is_ignored(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={3: "n-3"}))
    opener, items = _rig(qtbot, sink)

    opener.on_double_clicked(items.index(3, 0))

    assert sink.calls == []


def test_invalid_index_and_missing_model_are_ignored(qtbot) -> None:  # noqa: ANN001
    sink = _FakeSink(_FakeTreeModel(nodes={0: "n-1"}))
    opener, items = _rig(qtbot, sink)

    opener.on_clicked(items.index(0, 0))
    opener.on_clicked(items.index(9, 0))
    sink.model = None
    qtbot.wait(360)

    assert sink.calls == []

    opener.on_double_clicked(items.index(9, 0))
    assert sink.calls == []
