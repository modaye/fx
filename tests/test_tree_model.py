"""
QTreeView 数据模型：VfsTreeModel 与目录树展示/拖拽协议测试。

依赖 pytest-qt 提供 ``qapp``（QApplication）fixture。
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QModelIndex, Qt
from sqlalchemy.engine import Engine
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.storage.port import StoragePort
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui.tree_model import MIME_NODE_ID, MIME_NODE_IDS, VfsTreeModel


@pytest.fixture
def tree_model_env(
    tmp_path: Path,
) -> Generator[tuple[VfsTreeModel, VirtualFsService, Session, Engine, Path], None, None]:
    """构建一棵小树；在 fixture 结束时关闭 DB 连接并释放引擎。"""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    vfs = VirtualFsService(session, StoragePort(root))
    folder = vfs.create_folder(ROOT_NODE_ID, "MyFolder")
    vfs.create_file(folder.id, "child.txt", b"x")
    icons = FileIconRegistry()
    model = VfsTreeModel(vfs, icons, None)
    try:
        yield model, vfs, session, engine, root
    finally:
        session.close()
        engine.dispose()


class TestVfsTreeModelStructure:
    def test_row_count_top_level_matches_root_children(self, qapp, tree_model_env) -> None:
        model, vfs, _session, _engine, _root = tree_model_env
        assert model.rowCount(QModelIndex()) == len(vfs.list_children(ROOT_NODE_ID))

    def test_top_level_index_and_parent(self, qapp, tree_model_env) -> None:
        model, vfs, _session, _engine, _root = tree_model_env
        root_index = QModelIndex()
        assert model.rowCount(root_index) >= 1
        idx0 = model.index(0, 0, root_index)
        assert idx0.isValid()
        nid = model.node_id_from_index(idx0)
        assert nid is not None
        node = vfs.get(nid)
        assert node is not None
        assert node.parent_id == ROOT_NODE_ID
        parent_of_top = model.parent(idx0)
        assert not parent_of_top.isValid()

    def test_nested_parent_index(self, qapp, tmp_path: Path) -> None:
        root = tmp_path / "ws2"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            a = vfs.create_folder(ROOT_NODE_ID, "a")
            b = vfs.create_folder(a.id, "b")
            model = VfsTreeModel(vfs, FileIconRegistry(), None)
            idx_a = model.index(0, 0, QModelIndex())
            assert model.node_id_from_index(idx_a) == a.id
            assert model.rowCount(idx_a) == 1
            idx_b = model.index(0, 0, idx_a)
            assert model.node_id_from_index(idx_b) == b.id
            p = model.parent(idx_b)
            assert p.isValid()
            assert model.node_id_from_index(p) == a.id
        finally:
            session.close()
            engine.dispose()

    def test_display_role_and_decoration(self, qapp, tree_model_env) -> None:
        model, _vfs, _session, _engine, _root = tree_model_env
        idx = model.index(0, 0, QModelIndex())
        name = model.data(idx, Qt.ItemDataRole.DisplayRole)
        assert name == "MyFolder"
        deco = model.data(idx, Qt.ItemDataRole.DecorationRole)
        assert deco is not None


class TestVfsTreeModelDragDrop:
    def test_mime_data_contains_node_id(self, qapp, tree_model_env) -> None:
        model, _vfs, _session, _engine, _root = tree_model_env
        idx = model.index(0, 0, QModelIndex())
        md = model.mimeData([idx])
        assert md.hasFormat(MIME_NODE_IDS)
        assert md.hasFormat(MIME_NODE_ID)
        transferred = bytes(md.data(MIME_NODE_IDS)).decode("utf-8").strip()
        assert transferred == model.node_id_from_index(idx)
        assert bytes(md.data(MIME_NODE_ID)).decode("utf-8") == model.node_id_from_index(idx)

    def test_drop_moves_two_files_into_folder(self, qapp, tmp_path: Path) -> None:
        """多选拖入同一文件夹：应对全部选中项执行移动。"""
        root = tmp_path / "ws_multi_drop"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            box = vfs.create_folder(ROOT_NODE_ID, "box")
            f1 = vfs.create_file(ROOT_NODE_ID, "a.txt", b"")
            f2 = vfs.create_file(ROOT_NODE_ID, "b.txt", b"")
            model = VfsTreeModel(vfs, FileIconRegistry(), None)

            def row_for(nid: str) -> int:
                rq = QModelIndex()
                for r in range(model.rowCount(rq)):
                    if model.node_id_from_index(model.index(r, 0, rq)) == nid:
                        return r
                raise AssertionError(nid)

            idx_box = model.index(row_for(box.id), 0, QModelIndex())
            md = model.mimeData(
                [
                    model.index(row_for(f1.id), 0, QModelIndex()),
                    model.index(row_for(f2.id), 0, QModelIndex()),
                ]
            )
            assert md.hasFormat(MIME_NODE_IDS)
            ok = model.dropMimeData(md, Qt.DropAction.MoveAction, -1, -1, idx_box)
            assert ok
            for _ in range(30):
                qapp.processEvents()
            assert vfs.get(f1.id) is not None and vfs.get(f1.id).parent_id == box.id
            assert vfs.get(f2.id) is not None and vfs.get(f2.id).parent_id == box.id
        finally:
            session.close()
            engine.dispose()

    def test_drop_moves_node_to_root(self, qapp, tmp_path: Path) -> None:
        root = tmp_path / "ws3"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            folder = vfs.create_folder(ROOT_NODE_ID, "box")
            f = vfs.create_file(folder.id, "move_me.txt", b"")
            model = VfsTreeModel(vfs, FileIconRegistry(), None)
            md = QMimeData()
            md.setData(MIME_NODE_ID, str(f.id).encode("utf-8"))
            ok = model.dropMimeData(md, Qt.DropAction.MoveAction, -1, -1, QModelIndex())
            assert ok
            for _ in range(20):
                qapp.processEvents()
            refreshed = vfs.get(f.id)
            assert refreshed is not None
            assert refreshed.parent_id == ROOT_NODE_ID
        finally:
            session.close()
            engine.dispose()

    def test_can_drop_rejects_wrong_mime(self, qapp, tree_model_env) -> None:
        model, _vfs, _session, _engine, _root = tree_model_env
        md = QMimeData()
        md.setText("not-a-node")
        assert not model.canDropMimeData(md, Qt.DropAction.MoveAction, -1, -1, QModelIndex())


class TestVfsTreeModelIncrementalNotify:
    def test_notify_node_inserted_emits_row(self, qapp, tree_model_env) -> None:
        model, vfs, _session, _engine, _root = tree_model_env
        _ = model.rowCount(QModelIndex())
        n0 = model.rowCount(QModelIndex())
        dto = vfs.create_folder(ROOT_NODE_ID, "Fresh")
        model.notify_node_inserted(ROOT_NODE_ID, dto.id)
        assert model.rowCount(QModelIndex()) == n0 + 1

    def test_notify_node_removed(self, qapp, tree_model_env) -> None:
        model, vfs, _session, _engine, _root = tree_model_env
        folder = vfs.list_children(ROOT_NODE_ID)[0]
        _ = model.rowCount(model.index(0, 0, QModelIndex()))
        sub = vfs.subtree_node_ids(folder.id)
        kids = [n.id for n in vfs.list_children(ROOT_NODE_ID)]
        row = kids.index(folder.id)
        vfs.delete_subtree(folder.id)
        model.notify_node_removed(ROOT_NODE_ID, folder.id, row, sub)
        assert vfs.get(folder.id) is None
        assert model.rowCount(QModelIndex()) == 0


class TestVfsTreeModelInvalidation:
    def test_invalidate_and_reset_refreshes_row_count(self, qapp, tree_model_env) -> None:
        model, vfs, _session, _engine, _root = tree_model_env
        _ = model.rowCount(QModelIndex())
        assert model._cache  # noqa: SLF001
        vfs.create_folder(ROOT_NODE_ID, "NewSib")
        model.invalidate_and_reset()
        assert model.rowCount(QModelIndex()) == 2


class TestVfsTreeModelSetVfs:
    def test_set_vfs_swaps_backend(self, qapp, tmp_path: Path) -> None:
        """切换工作空间后模型应指向新 vfs。"""
        root1 = tmp_path / "w1"
        root2 = tmp_path / "w2"
        for r in (root1, root2):
            r.mkdir()
            (r / "data").mkdir()
            init_catalog_db(r)
        eng1 = catalog_engine(root1)
        eng2 = catalog_engine(root2)
        s1 = Session(eng1)
        s2 = Session(eng2)
        try:
            vfs1 = VirtualFsService(s1, StoragePort(root1))
            vfs2 = VirtualFsService(s2, StoragePort(root2))
            vfs1.create_folder(ROOT_NODE_ID, "only_in_1")
            model = VfsTreeModel(vfs1, FileIconRegistry(), None)
            assert model.rowCount(QModelIndex()) == 1
            model.set_vfs(vfs2)
            assert model.rowCount(QModelIndex()) == 0
        finally:
            s1.close()
            s2.close()
            eng1.dispose()
            eng2.dispose()


class TestVfsTreeModelWorkbookLazy:
    """
    回归：未展开工作簿前不应触发 openpyxl 读字节（原 QAbstractItemModel.hasChildren 会间接 rowCount）。
    """

    def test_workbook_has_children_without_sheet_cache(self, qapp, tmp_path: Path) -> None:  # noqa: ARG001
        root = tmp_path / "ws"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            dto = vfs.create_file(ROOT_NODE_ID, "book.xlsx", b"not-a-real-ooxml")
            model = VfsTreeModel(vfs, FileIconRegistry(), None)
            wb_idx = QModelIndex()
            for row in range(model.rowCount(wb_idx)):
                idx = model.index(row, 0, wb_idx)
                if model.node_id_from_index(idx) == dto.id:
                    wb_idx = idx
                    break
            assert wb_idx.isValid()
            assert model.hasChildren(wb_idx) is True
            assert dto.id not in model._excel_sheet_cache  # noqa: SLF001
        finally:
            session.close()
            engine.dispose()
