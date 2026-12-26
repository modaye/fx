"""右键菜单装配：各项文本与可见性顺序（拆分动作模块后的结构回归）。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QMainWindow, QMenu

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import VirtualFsService
from fx.ui.action_registry import ActionContext
from fx.ui.actions.create import CopyNodeProvider, NewFileProvider, target_folder_id_for_child_create
from fx.ui.actions.file_menu import FileBasicContextMenuProvider
from fx.ui.actions.folder_menu import FolderBasicContextMenuProvider
from fx.ui.actions.python_info import PythonFileActionProvider
from fx.ui.actions.registry import build_default_action_registry


@pytest.fixture
def host(qapp) -> QMainWindow:  # noqa: ARG001
    window = QMainWindow()
    try:
        yield window
    finally:
        window.deleteLater()


def _menu_for(vfs: VirtualFsService, host: QMainWindow, provider, *nodes: NodeDTO) -> list[str]:
    menu = QMenu(host)
    ctx = ActionContext(vfs=vfs, host=host, selected_nodes=list(nodes))  # type: ignore[arg-type]
    assert provider.applies_to(ctx) is True
    provider.add_actions(menu, ctx)
    return [act.text() for act in menu.actions() if act.text()]


class TestFolderMenu:
    def test_folder_actions_in_order(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        folder = vfs.create_folder(vfs.root_id(), "资料")
        assert _menu_for(vfs, host, FolderBasicContextMenuProvider(), folder) == [
            "新建文件夹",
            "导入文件",
            "导入数据…",
            "导入文件夹",
            "在另一侧打开",
            "折叠全部",
            "展开全部",
            "刷新",
            "校验 Word 文档…",
            "检查证件有效期…",
            "提取证件信息…",
            "重命名",
            "删除",
        ]

    def test_root_omits_rename_and_delete(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        texts = _menu_for(vfs, host, FolderBasicContextMenuProvider(), vfs.get(vfs.root_id()))
        assert "重命名" not in texts and "删除" not in texts

    def test_recycle_bin_root_omits_rename_and_delete(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        bin_dto = vfs.ensure_recycle_bin_folder()
        texts = _menu_for(vfs, host, FolderBasicContextMenuProvider(), bin_dto)
        assert "重命名" not in texts and "删除" not in texts

    def test_only_single_folder_applies(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        a = vfs.create_folder(vfs.root_id(), "甲")
        b = vfs.create_folder(vfs.root_id(), "乙")
        file_dto = vfs.create_file(vfs.root_id(), "丙.txt", b"x")
        provider = FolderBasicContextMenuProvider()
        ctx_multi = ActionContext(vfs=vfs, host=host, selected_nodes=[a, b])  # type: ignore[arg-type]
        ctx_file = ActionContext(vfs=vfs, host=host, selected_nodes=[file_dto])  # type: ignore[arg-type]
        assert provider.applies_to(ctx_multi) is False
        assert provider.applies_to(ctx_file) is False


class TestFileMenu:
    def test_file_actions_in_order(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        node = vfs.create_file(vfs.root_id(), "报告.docx", b"x")
        assert _menu_for(vfs, host, FileBasicContextMenuProvider(), node) == [
            "打开",
            "在另一侧打开",
            "另存为…",
            "重命名",
            "删除",
        ]

    def test_open_tooltip_mentions_reuse(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        node = vfs.create_file(vfs.root_id(), "报告.docx", b"x")
        menu = QMenu(host)
        ctx = ActionContext(vfs=vfs, host=host, selected_nodes=[node])  # type: ignore[arg-type]
        FileBasicContextMenuProvider().add_actions(menu, ctx)
        assert "复用同一临时文件" in menu.actions()[0].toolTip()


class TestCreateAndCopy:
    def test_target_folder_for_child_create(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        folder = vfs.create_folder(vfs.root_id(), "资料")
        node = vfs.create_file(folder.id, "a.txt", b"x")
        root = vfs.get(vfs.root_id())
        assert target_folder_id_for_child_create(
            ActionContext(vfs=vfs, host=host, selected_nodes=[folder])  # type: ignore[arg-type]
        ) == folder.id
        assert target_folder_id_for_child_create(
            ActionContext(vfs=vfs, host=host, selected_nodes=[node])  # type: ignore[arg-type]
        ) == folder.id
        assert target_folder_id_for_child_create(
            ActionContext(vfs=vfs, host=host, selected_nodes=[root, node])  # type: ignore[arg-type]
        ) is None

    def test_new_file_item(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        folder = vfs.create_folder(vfs.root_id(), "资料")
        assert _menu_for(vfs, host, NewFileProvider(), folder) == ["从模板库新建文件"]

    def test_copy_item_and_visibility(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        folder = vfs.create_folder(vfs.root_id(), "资料")
        provider = CopyNodeProvider()
        assert _menu_for(vfs, host, provider, folder) == ["复制"]
        assert provider.applies_to(
            ActionContext(vfs=vfs, host=host, selected_nodes=[vfs.get(vfs.root_id())])  # type: ignore[arg-type]
        ) is False
        bin_dto = vfs.ensure_recycle_bin_folder()
        assert provider.applies_to(
            ActionContext(vfs=vfs, host=host, selected_nodes=[bin_dto])  # type: ignore[arg-type]
        ) is False


class TestPythonSample:
    def test_only_python_files(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        py = vfs.create_file(vfs.root_id(), "脚本.py", b"x")
        txt = vfs.create_file(vfs.root_id(), "说明.txt", b"x")
        provider = PythonFileActionProvider()
        assert _menu_for(vfs, host, provider, py) == ["Python 信息…"]
        assert provider.applies_to(
            ActionContext(vfs=vfs, host=host, selected_nodes=[txt])  # type: ignore[arg-type]
        ) is False

    def test_mime_also_matches(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        node = SimpleNamespace(id="n", name="main", mime_type="text/x-python", is_file=True, is_folder=False)
        provider = PythonFileActionProvider()
        assert provider.applies_to(
            ActionContext(vfs=vfs, host=host, selected_nodes=[node])  # type: ignore[arg-type]
        ) is True


class TestRegistry:
    def test_registers_providers_by_descending_priority(self, vfs: VirtualFsService, host: QMainWindow) -> None:
        reg = build_default_action_registry()
        priorities = [p.priority for p in reg._providers]  # noqa: SLF001
        # 新增动作时同步这个数字，避免漏注册或多注册。
        assert len(priorities) == 16
        assert priorities == sorted(priorities, reverse=True)
