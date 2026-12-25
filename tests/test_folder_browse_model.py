"""文件夹浏览表格模型：元数据变更后图标刷新，以及「上一级」目标目录。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from fx.domain.vfs_node_extra import DOCX_INTEGRITY_CORRUPT, FX_DOCX_INTEGRITY_KEY
from fx.core.vfs.directory_visibility import DirectoryVisibilityPolicy
from fx.core.vfs.service import ROOT_NODE_ID
from fx.settings import FxAppSettings
from fx.ui.file_icon_registry import build_default_file_icon_registry
from fx.ui.tabs.folder_browse_model import FolderTableModel
from fx.ui.tabs.folder_browse_tab import FolderBrowseTab


class _StubBrowseHost(QWidget):
    """只实现 FolderBrowseTab 用到的宿主能力（见 ``fx.presentation.ports.host``）。"""

    def __init__(self) -> None:
        super().__init__()
        self.opened_node_ids: list[str] = []

    def open_tree_node(self, node_id: str) -> None:
        self.opened_node_ids.append(node_id)


class TestFolderBrowseModelDecorationRefresh:
    def test_notify_file_content_synced_refreshes_icon(self, vfs, qapp) -> None:  # noqa: ARG002
        folder = vfs.create_folder(ROOT_NODE_ID, "docs")
        docx = vfs.create_file(folder.id, "report.docx", b"PK\x03\x04")
        icons = build_default_file_icon_registry()
        model = FolderTableModel(vfs, folder.id, icons)
        idx = model.index(0, 0)
        assert model.data(idx, Qt.ItemDataRole.DisplayRole) == "report.docx"
        icon_before = model.data(idx, Qt.ItemDataRole.DecorationRole)

        vfs.merge_node_extra(docx.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT})
        model.notify_file_content_synced(docx.id)
        icon_after = model.data(idx, Qt.ItemDataRole.DecorationRole)
        assert icon_after.cacheKey() != icon_before.cacheKey()


def test_folder_banner_stylesheet_parses(vfs, qapp) -> None:
    """引用目录提示条的样式必须能被 Qt 解析，不能多一个花括号。"""
    from PySide6.QtCore import qInstallMessageHandler

    warnings: list[str] = []

    def _capture(_mode, _context, message: str) -> None:  # noqa: ANN001
        if "stylesheet" in message:
            warnings.append(message)

    previous = qInstallMessageHandler(_capture)
    try:
        tab = FolderBrowseTab(
            ROOT_NODE_ID,
            vfs,
            build_default_file_icon_registry(),
            _StubBrowseHost(),
        )
        tab.show()
        qapp.processEvents()
    finally:
        qInstallMessageHandler(previous)
    assert tab._banner.styleSheet().count("{") == tab._banner.styleSheet().count("}")
    assert warnings == []


def test_go_up_moves_to_parent_when_current_folder_is_visible(vfs, qapp) -> None:
    """非调试模式下，当前目录可见时「上一级」应进入父目录，而不是停在原地。"""
    line = vfs.create_folder(ROOT_NODE_ID, "输电线路")
    templates = vfs.create_folder(line.id, "模板文件")
    settings = FxAppSettings.model_construct(
        debug=False,
        hidden_folders=[],
        hidden_directory_patterns=[],
    )
    policy = DirectoryVisibilityPolicy(settings)
    tab = FolderBrowseTab(
        templates.id,
        vfs,
        build_default_file_icon_registry(),
        _StubBrowseHost(),
        directory_visibility=policy,
    )
    assert tab.folder_id == templates.id
    tab._go_up()  # noqa: SLF001
    assert tab.folder_id == line.id
    tab._go_up()  # noqa: SLF001
    assert tab.folder_id == ROOT_NODE_ID
