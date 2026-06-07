"""文件夹浏览表格模型：元数据变更后图标刷新。"""

from __future__ import annotations

from PySide6.QtCore import Qt

from fx.domain.vfs_node_extra import DOCX_INTEGRITY_CORRUPT, FX_DOCX_INTEGRITY_KEY
from fx.services.virtual_fs import ROOT_NODE_ID
from fx.ui.file_icon_registry import build_default_file_icon_registry
from fx.ui.tabs.folder_browse_tab import _FolderTableModel


class TestFolderBrowseModelDecorationRefresh:
    def test_notify_file_content_synced_refreshes_icon(self, vfs, qapp) -> None:  # noqa: ARG002
        folder = vfs.create_folder(ROOT_NODE_ID, "docs")
        docx = vfs.create_file(folder.id, "report.docx", b"PK\x03\x04")
        icons = build_default_file_icon_registry()
        model = _FolderTableModel(vfs, folder.id, icons)
        idx = model.index(0, 0)
        assert model.data(idx, Qt.ItemDataRole.DisplayRole) == "report.docx"
        icon_before = model.data(idx, Qt.ItemDataRole.DecorationRole)

        vfs.merge_node_extra(docx.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT})
        model.notify_file_content_synced(docx.id)
        icon_after = model.data(idx, Qt.ItemDataRole.DecorationRole)
        assert icon_after.cacheKey() != icon_before.cacheKey()
