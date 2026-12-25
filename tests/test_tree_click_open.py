"""树的单击打开：Word 文档应和其他格式一样单击即预览。

对应用户反馈：其他格式点一下就打开内部预览，Word 却要双击。
Word 改成 QWebView 内部预览后，已经不需要"双击交给系统程序"这套特殊处理。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QModelIndex, QObject, Qt

from fx.ui.tree_click_open import TreeClickOpener


class _FakeModel:
    """只回答三种索引归属，模拟树模型。"""

    def __init__(self, *, node_id: str | None = None, sheet=None, link=None) -> None:
        self._node_id = node_id
        self._sheet = sheet
        self._link = link

    def excel_sheet_from_index(self, _index: QModelIndex):  # noqa: ANN201
        return self._sheet

    def reference_link_from_index(self, _index: QModelIndex):  # noqa: ANN201
        return self._link

    def node_id_from_index(self, _index: QModelIndex):  # noqa: ANN201
        return self._node_id


class _Sink:
    def __init__(self, model: _FakeModel, *, word: bool = False) -> None:
        self._model = model
        self._word = word
        self.opened: list[str] = []

    def tree_model(self):  # noqa: ANN201
        return self._model

    def open_node(self, node_id: str) -> None:
        self.opened.append(node_id)

    def open_excel_sheet(self, workbook_id: str, sheet_name: str) -> None:
        self.opened.append(f"{workbook_id}/{sheet_name}")

    def open_reference_link(self, anchor_id: str, target_id: str) -> None:
        self.opened.append(f"ref:{target_id}")

    def is_word_file_node_id(self, _node_id: str) -> bool:
        return self._word


class _Sig:
    def connect(self, _slot) -> None:  # noqa: ANN001
        return None


class _View(QObject):
    """QTimer 需要 QObject 作父对象，这里给一个最小实现。"""

    def __init__(self) -> None:
        super().__init__()
        self.clicked = _Sig()
        self.doubleClicked = _Sig()


def _opener(sink: _Sink) -> TreeClickOpener:
    return TreeClickOpener(_View(), sink)  # type: ignore[arg-type]


class _Index:
    """最小索引桩：只回答 isValid。"""

    def isValid(self) -> bool:  # noqa: N802
        return True


def _index():  # noqa: ANN202
    return _Index()


def test_word_node_opens_on_single_click(qapp) -> None:  # noqa: ARG001
    """Word 文档单击就排入打开队列，不再要求双击。"""
    sink = _Sink(_FakeModel(node_id="doc-1"), word=True)
    opener = _opener(sink)
    opener.on_clicked(_index())
    assert opener._pending_open_target == ("node", "doc-1")


def test_plain_node_still_opens_on_single_click(qapp) -> None:  # noqa: ARG001
    """普通文件保持单击打开。"""
    sink = _Sink(_FakeModel(node_id="txt-1"), word=False)
    opener = _opener(sink)
    opener.on_clicked(_index())
    assert opener._pending_open_target == ("node", "txt-1")


def test_modifier_click_does_not_open(qapp, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ARG001
    """Ctrl/Shift 多选时不触发打开。"""
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(
        QApplication,
        "keyboardModifiers",
        staticmethod(lambda: Qt.KeyboardModifier.ControlModifier),
    )
    sink = _Sink(_FakeModel(node_id="doc-1"), word=True)
    opener = _opener(sink)
    opener.on_clicked(_index())
    assert opener._pending_open_target is None


def test_double_click_still_opens_word(qapp) -> None:  # noqa: ARG001
    """双击仍能打开 Word，保持原有习惯。"""
    sink = _Sink(_FakeModel(node_id="doc-1"), word=True)
    opener = _opener(sink)
    opener.on_double_clicked(_index())
    assert sink.opened == ["doc-1"]
