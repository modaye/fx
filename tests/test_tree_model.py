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

from fx.domain.vfs_node_extra import DOCX_INTEGRITY_CORRUPT, FX_DOCX_INTEGRITY_KEY
from fx.persistence.session import catalog_engine, init_catalog_db
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx.ui.file_icon_registry import FileIconRegistry
from fx.ui import tree_node_cache as tree_node_cache_module
from fx.ui.tree_drag_drop import MIME_NODE_ID, MIME_NODE_IDS
from fx.ui.tree_model import VfsTreeModel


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

    def test_notify_folder_children_resync_repairs_stale_cache(self, qapp, tree_model_env) -> None:
        """缓存与 VFS 不一致时，单父级 resync 可恢复行数且不 reset 整模型。"""
        model, vfs, _session, _engine, _root = tree_model_env
        folder_idx = model.index(0, 0, QModelIndex())
        folder_id = model.node_id_from_index(folder_idx)
        assert folder_id is not None
        assert model.rowCount(folder_idx) == 1
        # 故意破坏父级子列表缓存（模拟漏信号或外部不一致）
        model._nodes.assign_children(folder_id, [])  # noqa: SLF001
        assert model.rowCount(folder_idx) == 0
        model.notify_folder_children_resync(folder_id)
        assert model.rowCount(folder_idx) == 1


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

    def test_notify_node_removed_three_times_sequential(self, qapp, tmp_path: Path) -> None:
        """连续多次增量删除：回归 Qt removeRows 与父缓存一致性（曾导致重复删除崩溃）。"""
        root = tmp_path / "ws_seq_del"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            model = VfsTreeModel(vfs, FileIconRegistry(), None)
            ids: list[str] = []
            for name in ("a.txt", "b.txt", "c.txt"):
                ids.append(vfs.create_file(ROOT_NODE_ID, name, b"x").id)
            assert model.rowCount(QModelIndex()) == 3
            for nid in ids:
                kids = [n.id for n in vfs.list_children(ROOT_NODE_ID)]
                row = kids.index(nid)
                sub = vfs.subtree_node_ids(nid)
                vfs.delete_subtree(nid)
                model.notify_node_removed(ROOT_NODE_ID, nid, row, sub)
                for _ in range(30):
                    qapp.processEvents()
            assert vfs.list_children(ROOT_NODE_ID) == []
            assert model.rowCount(QModelIndex()) == 0
        finally:
            session.close()
            engine.dispose()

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
        assert model._nodes.peek_children(model.root_id())  # noqa: SLF001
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

    def test_workbook_has_children_without_sheet_cache(
        self, qapp, monkeypatch, tmp_path: Path
    ) -> None:  # noqa: ARG001
        root = tmp_path / "ws"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            sheet_reads: list[str] = []

            def counting_visible_sheet_names(*args, **kwargs):  # noqa: ARG001
                sheet_reads.append("read")
                return []

            monkeypatch.setattr(
                tree_node_cache_module, "visible_sheet_names", counting_visible_sheet_names
            )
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
            assert sheet_reads == []
            assert model.rowCount(wb_idx) == 0
            assert sheet_reads == ["read"]
        finally:
            session.close()
            engine.dispose()


class TestVfsTreeModelMetadataRefresh:
    def test_notify_file_content_synced_refreshes_extra_for_icon(
        self, qapp, tree_model_env
    ) -> None:
        """Word 校验写入 ``extra`` 后应立刻刷新图标，无需整树重建。"""
        model, vfs, _session, _engine, _root = tree_model_env
        kids = vfs.list_children(ROOT_NODE_ID)
        folder = next(n for n in kids if n.is_folder)
        docx = vfs.create_file(folder.id, "report.docx", b"PK\x03\x04")
        model.notify_folder_children_resync(folder.id)
        docx_idx = model.index_for_node_id(docx.id)
        assert docx_idx.isValid()

        icon_before = model.data(docx_idx, Qt.ItemDataRole.DecorationRole)

        vfs.merge_node_extra(docx.id, {FX_DOCX_INTEGRITY_KEY: DOCX_INTEGRITY_CORRUPT})
        model.notify_file_content_synced(docx.id)
        docx_idx = model.index_for_node_id(docx.id)
        assert docx_idx.isValid()
        assert model.node_id_from_index(docx_idx) == docx.id
        refreshed = model.metadata_for_node(docx.id)
        assert refreshed is not None
        assert refreshed.extra.get(FX_DOCX_INTEGRITY_KEY) == DOCX_INTEGRITY_CORRUPT
        ptr_meta = model.metadata_for_node(model.node_id_from_index(docx_idx))
        assert ptr_meta is not None
        assert ptr_meta.extra.get(FX_DOCX_INTEGRITY_KEY) == DOCX_INTEGRITY_CORRUPT
        icon_after = model.data(docx_idx, Qt.ItemDataRole.DecorationRole)
        assert icon_after.cacheKey() != icon_before.cacheKey()


class TestVfsTreeModelExpandPerformance:
    """展开含多个子文件夹的目录时，``hasChildren`` 不应对每个子文件夹单独 ``list_children``。"""

    def test_has_children_on_subfolders_uses_batch_counts(self, qapp, tmp_path: Path) -> None:  # noqa: ARG001
        root = tmp_path / "ws_batch"
        root.mkdir()
        (root / "data").mkdir()
        init_catalog_db(root)
        engine = catalog_engine(root)
        session = Session(engine)
        try:
            vfs = VirtualFsService(session, StoragePort(root))
            parent = vfs.create_folder(ROOT_NODE_ID, "parent")
            for i in range(12):
                sub = vfs.create_folder(parent.id, f"sub{i}")
                vfs.create_file(sub.id, f"f{i}.txt", b"x")
            model = VfsTreeModel(vfs, FileIconRegistry(), None)
            parent_idx = model.index(0, 0, QModelIndex())
            assert model.node_id_from_index(parent_idx) == parent.id
            _ = model.rowCount(parent_idx)
            list_calls = 0
            ordered_calls = 0
            orig = vfs.list_children
            orig_ordered = vfs.list_children_ordered

            def counting_list_children(pid: str | None) -> list:
                nonlocal list_calls
                list_calls += 1
                return orig(pid)

            def counting_list_children_ordered(pid: str) -> list:
                nonlocal ordered_calls
                ordered_calls += 1
                return orig_ordered(pid)

            vfs.list_children = counting_list_children  # type: ignore[method-assign]
            vfs.list_children_ordered = counting_list_children_ordered  # type: ignore[method-assign]
            for r in range(model.rowCount(parent_idx)):
                child_idx = model.index(r, 0, parent_idx)
                assert model.hasChildren(child_idx) is True
            assert list_calls == 0
            assert ordered_calls == 0
        finally:
            session.close()
            engine.dispose()
