"""删除/回收动作：确认文案、逐节点通知序列与状态栏汇总（用真 VFS + 记录用宿主，弹窗全部打桩）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMainWindow, QMenu, QMessageBox

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import RECYCLE_BIN_FOLDER_NAME, ROOT_NODE_ID, VirtualFsService
from fx.ui.action_registry import ActionContext
from fx.ui.actions import delete as delete_module
from fx.ui.actions.delete import (
    DeleteNodeProvider,
    add_delete_submenu,
    delete_nodes_with_confirm,
    move_nodes_to_workspace_recycle_bin,
    restore_nodes_from_workspace_recycle_bin,
)


class _Emitter:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def emit(self, *args: object) -> None:
        self.calls.append(args)


class _Signals:
    def __init__(self) -> None:
        self.status_message = _Emitter()


class _Host(QMainWindow):
    """记录树增量通知的最小宿主。"""

    def __init__(self) -> None:
        super().__init__()
        self.signals = _Signals()
        self.created: list[tuple[str, str]] = []
        self.renamed: list[str] = []
        self.deleted: list[tuple[str, str, int, frozenset[str]]] = []
        self.moved: list[tuple] = []
        self.resynced: list[list[str]] = []

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        self.created.append((parent_id, child_id))

    def on_tree_node_renamed(self, node_id: str) -> None:
        self.renamed.append(node_id)

    def on_tree_node_deleted(self, parent_id: str, child_id: str, row: int, subtree: frozenset[str]) -> None:
        self.deleted.append((parent_id, child_id, row, subtree))

    def on_tree_node_moved(self, *args) -> None:  # noqa: ANN002
        self.moved.append(args)

    def resync_tree_folders_for_ids(self, ids: list[str]) -> None:
        self.resynced.append(list(ids))


@pytest.fixture
def host(qapp) -> _Host:  # noqa: ARG001
    window = _Host()
    try:
        yield window
    finally:
        window.deleteLater()


def _ctx(vfs: VirtualFsService, host: _Host, *nodes: NodeDTO) -> ActionContext:
    return ActionContext(vfs=vfs, host=host, selected_nodes=list(nodes))  # type: ignore[arg-type]


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch):
    """拦截确认与告警弹窗：默认点「是」，返回记录的问题列表。"""
    asked: list[tuple[str, str]] = []
    warned: list[tuple[str, str]] = []
    state = {"reply": QMessageBox.StandardButton.Yes}

    def _question(_parent, title, text, _buttons=None, **_kw):  # noqa: ANN001
        asked.append((title, text))
        return state["reply"]

    def _warning(_parent, title, text, *_args, **_kw):  # noqa: ANN001
        warned.append((title, text))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(delete_module.QMessageBox, "question", staticmethod(_question))
    monkeypatch.setattr(delete_module.QMessageBox, "warning", staticmethod(_warning))
    return SimpleNamespace(asked=asked, warned=warned, state=state)


class TestRecycleBin:
    def test_creates_bin_then_notifies_move(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        folder = vfs.create_folder(vfs.root_id(), "合同")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, folder), [folder])

        bin_dto = vfs.find_recycle_bin_folder()
        assert bin_dto is not None
        assert host.created == [(ROOT_NODE_ID, bin_dto.id)]
        # 回收站先建好，再取旧父目录快照，因此快照里已经含回收站自身。
        assert host.moved == [(ROOT_NODE_ID, bin_dto.id, folder.id, 0, 0, [folder.id, bin_dto.id], [])]
        assert (host.signals.status_message.calls
                == [(f"已移到「{RECYCLE_BIN_FOLDER_NAME}」: 合同", 3500)])
        assert vfs.get(folder.id).parent_id == bin_dto.id

    def test_confirm_text_names_folder_kind(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        folder = vfs.create_folder(vfs.root_id(), "子目录")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, folder), [folder])
        title, text = dialogs.asked[0]
        assert title == "移到回收站"
        assert "（文件夹及其所有内容）" in text and f"「{RECYCLE_BIN_FOLDER_NAME}」" in text

    def test_declined_moves_nothing(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        dialogs.state["reply"] = QMessageBox.StandardButton.No
        folder = vfs.create_folder(vfs.root_id(), "保留")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, folder), [folder])
        assert vfs.find_recycle_bin_folder() is None
        assert host.moved == [] and host.created == []
        assert host.signals.status_message.calls == []

    def test_conflicting_name_is_renamed_before_move(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        first = vfs.create_folder(vfs.root_id(), "同名")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, first), [first])
        second = vfs.create_folder(vfs.root_id(), "同名")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, second), [second])

        assert host.renamed == [second.id]
        bin_dto = vfs.find_recycle_bin_folder()
        moved = vfs.get(second.id)
        assert moved.name != "同名" and moved.parent_id == bin_dto.id

    def test_multiple_selection_status_counts(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        a = vfs.create_folder(vfs.root_id(), "甲")
        b = vfs.create_file(vfs.root_id(), "乙.txt", b"x")
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, a, b), [a, b])
        assert host.moved and len(host.moved) == 2
        text, _ms = host.signals.status_message.calls[-1]
        assert text == f"已将 2 项移到「{RECYCLE_BIN_FOLDER_NAME}」"
        assert "含 1 个文件夹、1 个文件" in dialogs.asked[0][1]

    def test_move_failure_warns_and_skips_notice(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        folder = vfs.create_folder(vfs.root_id(), "会失败")

        def _boom(_node_id: str) -> NodeDTO:
            raise RuntimeError("锁定中")

        vfs.move_node_to_recycle_bin = _boom  # type: ignore[method-assign]
        move_nodes_to_workspace_recycle_bin(_ctx(vfs, host, folder), [folder])
        assert dialogs.warned == [("移到回收站失败", "锁定中")]
        assert host.moved == [] and host.signals.status_message.calls == []


class TestHardDelete:
    def test_notifies_deleted_with_subtree_and_row(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        keep = vfs.create_folder(vfs.root_id(), "留下")
        doomed = vfs.create_folder(vfs.root_id(), "删掉")
        child = vfs.create_folder(doomed.id, "孙")
        subtree = vfs.subtree_node_ids(doomed.id)

        delete_nodes_with_confirm(_ctx(vfs, host, doomed), [doomed])
        assert host.deleted == [(ROOT_NODE_ID, doomed.id, 1, subtree)]
        assert subtree == {doomed.id, child.id}
        assert vfs.get(doomed.id) is None and vfs.get(keep.id) is not None
        assert host.signals.status_message.calls == [("已删除: 删掉", 3500)]

    def test_siblings_delete_together_with_count(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        a = vfs.create_folder(vfs.root_id(), "甲")
        b = vfs.create_folder(vfs.root_id(), "乙")
        delete_nodes_with_confirm(_ctx(vfs, host, a, b), [a, b])
        assert [node_id for _, node_id, _, _ in host.deleted] == [a.id, b.id]
        assert host.signals.status_message.calls == [("已删除 2 项", 3500)]

    def test_ancestor_only_is_deleted(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        parent = vfs.create_folder(vfs.root_id(), "父")
        child = vfs.create_folder(parent.id, "子")
        delete_nodes_with_confirm(_ctx(vfs, host, child, parent), [child, parent])
        assert [node_id for _, node_id, _, _ in host.deleted] == [parent.id]
        assert vfs.get(child.id) is None
        assert host.signals.status_message.calls == [("已删除: 父", 3500)]

    def test_declined_keeps_everything(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        dialogs.state["reply"] = QMessageBox.StandardButton.No
        folder = vfs.create_folder(vfs.root_id(), "不动")
        delete_nodes_with_confirm(_ctx(vfs, host, folder), [folder])
        assert vfs.get(folder.id) is not None
        assert host.deleted == []

    def test_root_only_selection_is_noop(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        root = vfs.get(vfs.root_id())
        delete_nodes_with_confirm(_ctx(vfs, host, root), [root])
        assert dialogs.asked == [] and host.deleted == []

    def test_delete_failure_warns_and_keeps_going(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        a = vfs.create_folder(vfs.root_id(), "坏")
        b = vfs.create_folder(vfs.root_id(), "好")
        real = vfs.delete_subtree

        def _flaky(node_id: str) -> None:
            if node_id == a.id:
                raise RuntimeError("占用")
            real(node_id)

        vfs.delete_subtree = _flaky  # type: ignore[method-assign]
        delete_nodes_with_confirm(_ctx(vfs, host, a, b), [a, b])
        assert dialogs.warned == [("删除失败", "占用")]
        assert [nid for _, nid, _, _ in host.deleted] == [b.id]
        assert host.signals.status_message.calls == [("已删除: 好", 3500)]


class TestMenuAndProvider:
    def test_submenu_has_recycle_and_shred(self, vfs: VirtualFsService, host: _Host, qapp) -> None:  # noqa: ARG001
        folder = vfs.create_folder(vfs.root_id(), "目录")
        menu = QMenu(host)
        add_delete_submenu(menu, _ctx(vfs, host, folder), [folder])
        submenu = [act.menu() for act in menu.actions() if act.menu()]
        assert [a.text() for a in submenu[0].actions()] == ["移到回收站", "彻底删除…"]

    def test_submenu_in_recycle_offers_restore(self, vfs: VirtualFsService, host: _Host, qapp) -> None:  # noqa: ARG001
        folder = vfs.create_folder(vfs.root_id(), "目录")
        vfs.move_node_to_recycle_bin(folder.id)
        trashed = vfs.get(folder.id)
        assert trashed is not None
        menu = QMenu(host)
        add_delete_submenu(menu, _ctx(vfs, host, trashed), [trashed])
        submenu = [act.menu() for act in menu.actions() if act.menu()]
        assert [a.text() for a in submenu[0].actions()] == ["还原", "彻底删除…"]

    def test_provider_applies_only_to_multi_non_bin(self, vfs: VirtualFsService, host: _Host) -> None:
        provider = DeleteNodeProvider()
        a = vfs.create_folder(vfs.root_id(), "甲")
        b = vfs.create_folder(vfs.root_id(), "乙")
        assert provider.applies_to(_ctx(vfs, host, a, b)) is True
        assert provider.applies_to(_ctx(vfs, host, a)) is False
        assert provider.applies_to(_ctx(vfs, host, a, vfs.get(vfs.root_id()))) is False
        bin_dto = vfs.ensure_recycle_bin_folder()
        assert provider.applies_to(_ctx(vfs, host, bin_dto, a)) is False

    def test_provider_labels_count(self, vfs: VirtualFsService, host: _Host, qapp) -> None:  # noqa: ARG001
        a = vfs.create_folder(vfs.root_id(), "甲")
        b = vfs.create_folder(vfs.root_id(), "乙")
        menu = QMenu(host)
        provider = DeleteNodeProvider()
        provider.add_actions(menu, _ctx(vfs, host, a, b))
        assert menu.actions()[0].text() == "删除所选项 (2)"


class TestRestoreFromRecycleBin:
    def test_restore_notifies_move_back(self, vfs: VirtualFsService, host: _Host, dialogs) -> None:
        folder = vfs.create_folder(vfs.root_id(), "合同")
        node = vfs.create_file(folder.id, "a.txt", b"x")
        vfs.move_node_to_recycle_bin(node.id)
        trashed = vfs.get(node.id)
        assert trashed is not None
        restore_nodes_from_workspace_recycle_bin(_ctx(vfs, host, trashed), [trashed])
        restored = vfs.get(node.id)
        assert restored is not None
        assert restored.parent_id == folder.id
        assert host.moved
        assert host.signals.status_message.calls == [("已还原: a.txt", 3500)]
        assert dialogs.asked[0][0] == "还原"
