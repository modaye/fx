"""
侧边栏目录树：pytest-qt 集成测试（``QTreeView`` / ``VfsDropTreeView`` + ``VfsTreeModel``）。

比纯模型测试更接近主窗口真实路径，用于回归展开工作簿、外部拖放等易出问题的交互。

调试本地或 CI 时可在环境变量中设置 ``FX_SIDEBAR_TREE_DEBUG=1``，配合 ``loguru`` 查看
``VfsTreeModel`` / ``VfsDropTreeView`` 打出的拖放与 MIME 日志。
"""

from __future__ import annotations

from collections.abc import Generator
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QEvent, QPointF, Qt, QMimeData, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QWidget
from sqlalchemy.engine import Engine
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui.tree_model import VfsTreeModel
from fx.ui.vfs_drop_tree_view import VfsDropTreeView


def _minimal_xlsx_bytes(*, sheet2: str = "Beta") -> bytes:
    """生成含两个工作表的最小合法 xlsx 字节（供 ``visible_sheet_names`` 解析）。"""
    buf = BytesIO()
    wb = Workbook()
    wb.active.title = "Alpha"
    wb.create_sheet(sheet2)
    wb.save(buf)
    return buf.getvalue()


class _FakeTreeHost(QWidget):
    """模拟 ``MainWindow`` 上供 ``VfsDropTreeView`` 调用的拖放宿主接口。"""

    def __init__(self) -> None:
        super().__init__()
        self.external_import_calls: list[tuple[tuple[Path, ...], str]] = []

    def folder_id_for_tree_external_drop(self, index) -> str:  # noqa: ANN001
        del index
        return ROOT_NODE_ID

    def run_external_paths_import(self, paths: list[Path], parent_id: str) -> None:
        self.external_import_calls.append((tuple(paths), parent_id))


@pytest.fixture
def sidebar_tree_view_env(
    tmp_path: Path,
) -> Generator[
    tuple[VfsDropTreeView, VfsTreeModel, VirtualFsService, Session, Engine, Path, _FakeTreeHost],
    None,
    None,
]:
    root = tmp_path / "ws_sidebar"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    vfs = VirtualFsService(session, StoragePort(root))
    folder = vfs.create_folder(ROOT_NODE_ID, "Box")
    vfs.create_file(folder.id, "child.txt", b"x")
    icons = FileIconRegistry()
    model = VfsTreeModel(vfs, icons, None)
    host = _FakeTreeHost()
    view = VfsDropTreeView(host, None)
    view.setModel(model)
    view.resize(240, 320)
    try:
        yield view, model, vfs, session, engine, root, host
    finally:
        session.close()
        engine.dispose()


class TestSidebarTreeViewQt:
    def test_tree_view_shows_root_children(self, qapp, sidebar_tree_view_env) -> None:  # noqa: ARG002
        view, model, vfs, *_ = sidebar_tree_view_env
        assert view.model() is model
        assert model.rowCount(view.rootIndex()) == len(vfs.list_children(ROOT_NODE_ID))

    def test_expand_workbook_via_view_then_sheet_rows_exist(self, qapp, sidebar_tree_view_env) -> None:
        view, model, vfs, _s, _e, _root, _host = sidebar_tree_view_env
        wb = vfs.create_file(ROOT_NODE_ID, "book.xlsx", _minimal_xlsx_bytes())
        rq = view.rootIndex()
        wb_idx = None
        for r in range(model.rowCount(rq)):
            idx = model.index(r, 0, rq)
            if model.node_id_from_index(idx) == wb.id:
                wb_idx = idx
                break
        assert wb_idx is not None and wb_idx.isValid()
        assert model.rowCount(wb_idx) == 2
        view.setExpanded(wb_idx, True)
        for _ in range(40):
            qapp.processEvents()
        assert model.rowCount(wb_idx) == 2
        s0 = model.index(0, 0, wb_idx)
        assert s0.isValid()
        sh = model.excel_sheet_from_index(s0)
        assert sh is not None
        assert sh[0] == wb.id
        assert sh[1] == "Alpha"

    def test_expand_collapse_workbook_repeatedly_stable(self, qapp, sidebar_tree_view_env) -> None:
        """快速展开/折叠工作簿：回归视图与模型索引一致性（不断言业务结果，仅不应抛异常）。"""
        view, model, vfs, _s, _e, _root, _host = sidebar_tree_view_env
        wb = vfs.create_file(ROOT_NODE_ID, "rep.xlsx", _minimal_xlsx_bytes(sheet2="Z"))
        rq = view.rootIndex()
        wb_idx = None
        for r in range(model.rowCount(rq)):
            idx = model.index(r, 0, rq)
            if model.node_id_from_index(idx) == wb.id:
                wb_idx = idx
                break
        assert wb_idx is not None
        _ = model.rowCount(wb_idx)
        for _ in range(8):
            view.setExpanded(wb_idx, True)
            for _ in range(15):
                qapp.processEvents()
            view.setExpanded(wb_idx, False)
            for _ in range(15):
                qapp.processEvents()
        assert model.rowCount(wb_idx) == 2

    def test_external_file_drop_calls_host_runner(self, qapp, sidebar_tree_view_env) -> None:
        view, _model, _vfs, _s, _e, root, host = sidebar_tree_view_env
        drop_file = root / "from_os.txt"
        drop_file.write_text("hello", encoding="utf-8")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(drop_file.resolve()))])
        ev = QDropEvent(
            QPointF(8.0, 8.0),
            Qt.DropAction.CopyAction,
            mime,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            QEvent.Type.Drop,
        )
        view.dropEvent(ev)
        for _ in range(20):
            qapp.processEvents()
        assert len(host.external_import_calls) == 1
        paths, parent_id = host.external_import_calls[0]
        assert parent_id == ROOT_NODE_ID
        assert len(paths) == 1
        assert paths[0].resolve() == drop_file.resolve()


__all__: list[str] = []
