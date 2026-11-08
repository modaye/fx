"""TreePayloadRegistry：目录树 internalPointer 载荷的复用与延迟释放。

回归点：载荷必须是挂在 owner 上的 ``QObject``（原生 str 会被 Shiboken 持成野指针），
且只能在模型结构收敛后释放；owner 已销毁时释放必须是空操作而不是崩溃。
"""

from __future__ import annotations

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject

from fx.ui.tree_payload_registry import (
    ExcelSheetPayload,
    NodeIndexPayload,
    TreePayloadRegistry,
    excel_sheet_of_payload,
    node_id_of_payload,
)


def _pump(qapp) -> None:
    """``processEvents`` 不派发 DeferredDelete，必须显式 ``sendPostedEvents`` 才会真正销毁。"""
    for _ in range(3):
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


class TestPayloadReuse:
    def test_node_payload_is_cached_and_parented_to_owner(self, qapp) -> None:  # noqa: ARG001
        owner = QObject()
        registry = TreePayloadRegistry(owner)
        p = registry.node_payload("n1")
        assert isinstance(p, NodeIndexPayload)
        assert p.node_id == "n1"
        assert registry.node_payload("n1") is p
        assert registry.node_payload("n2") is not p
        assert p.parent() is owner

    def test_sheet_payload_keyed_by_workbook_and_name(self, qapp) -> None:  # noqa: ARG001
        registry = TreePayloadRegistry(QObject())
        p = registry.sheet_payload("wb", "Sheet1")
        assert isinstance(p, ExcelSheetPayload)
        assert (p.workbook_id, p.sheet_name) == ("wb", "Sheet1")
        assert registry.sheet_payload("wb", "Sheet1") is p
        assert registry.sheet_payload("wb", "Sheet2") is not p
        assert registry.sheet_payload("wb2", "Sheet1") is not p


class TestPayloadRelease:
    def test_clear_releases_node_and_sheet_payloads(self, qapp) -> None:
        owner = QObject()
        registry = TreePayloadRegistry(owner)
        victims = [registry.node_payload("n1"), registry.sheet_payload("wb", "Sheet1")]
        registry.clear()
        _pump(qapp)
        assert all(not shiboken6.isValid(v) for v in victims)
        assert registry.node_payload("n1") is not victims[0]

    def test_drop_workbook_sheets_only_touches_that_workbook(self, qapp) -> None:
        registry = TreePayloadRegistry(QObject())
        keep = registry.sheet_payload("wb2", "Sheet1")
        drop = registry.sheet_payload("wb", "Sheet1")
        registry.drop_workbook_sheets("wb")
        _pump(qapp)
        assert not shiboken6.isValid(drop)
        assert shiboken6.isValid(keep)
        assert registry.sheet_payload("wb", "Sheet1") is not drop

    def test_drop_subtree_releases_nodes_and_their_sheets(self, qapp) -> None:
        registry = TreePayloadRegistry(QObject())
        node = registry.node_payload("wb")
        sheet = registry.sheet_payload("wb", "Sheet1")
        other = registry.node_payload("keep")
        registry.drop_subtree(frozenset({"wb"}))
        _pump(qapp)
        assert not shiboken6.isValid(node)
        assert not shiboken6.isValid(sheet)
        assert shiboken6.isValid(other)

    def test_drop_subtree_after_owner_death_is_noop(self, qapp) -> None:
        """延迟回调可能排在 deleteLater 之后，此时不得再触碰已销毁 owner 的子对象。"""
        owner = QObject()
        registry = TreePayloadRegistry(owner)
        registry.node_payload("n1")
        owner.deleteLater()
        _pump(qapp)
        registry.drop_subtree(frozenset({"n1"}))


class TestPayloadAccessors:
    def test_node_id_of_payload_rejects_wrong_type(self, qapp) -> None:  # noqa: ARG001
        with pytest.raises(TypeError, match="无效的模型索引载荷"):
            node_id_of_payload(object())

    def test_excel_sheet_of_payload(self, qapp) -> None:  # noqa: ARG001
        registry = TreePayloadRegistry(QObject())
        assert excel_sheet_of_payload(registry.sheet_payload("wb", "S")) == ("wb", "S")
        assert excel_sheet_of_payload(registry.node_payload("n")) is None
        assert excel_sheet_of_payload(None) is None
