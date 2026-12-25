"""
虚拟目录树核心：VirtualFsService 行为测试。

对应 docs/requirements.md 中「资源模型与树操作」「内容与存储」等与树直接相关的功能点。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session

from fx.persistence.repository import NodeRepository
from fx.core.vfs.service import (
    FX_RECYCLE_BIN_MARKER_KEY,
    FX_TRASHED_FROM_PARENT_ID_KEY,
    ROOT_NODE_ID,
    ImportCancelled,
    VirtualFsError,
    VirtualFsService,
)


class TestTreeInitAndQuery:
    """根节点与列表查询。"""

    def test_root_exists_after_catalog_init(self, vfs: VirtualFsService) -> None:
        root = vfs.get(ROOT_NODE_ID)
        assert root is not None
        assert root.is_folder
        assert root.parent_id is None

    def test_list_children_of_root_empty_initially(self, vfs: VirtualFsService) -> None:
        assert vfs.list_children(ROOT_NODE_ID) == []

    def test_list_children_ordered_by_order_index_then_name(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "b_folder")
        a = vfs.create_folder(ROOT_NODE_ID, "a_folder")
        vfs.create_file(a.id, "z.txt", b"z")
        vfs.create_file(a.id, "a.txt", b"a")
        kids_root = vfs.list_children(ROOT_NODE_ID)
        assert [n.name for n in kids_root] == ["b_folder", "a_folder"]
        kids_a = vfs.list_children(a.id)
        assert [n.name for n in kids_a] == ["z.txt", "a.txt"]


class TestCreateFolder:
    def test_create_folder_under_root(self, vfs: VirtualFsService) -> None:
        f = vfs.create_folder(ROOT_NODE_ID, "Projects")
        assert f.is_folder
        assert f.parent_id == ROOT_NODE_ID
        assert f.name == "Projects"
        kids = vfs.list_children(ROOT_NODE_ID)
        assert len(kids) == 1
        assert kids[0].id == f.id

    def test_create_nested_folders(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(a.id, "b")
        assert vfs.get(b.id) is not None
        assert vfs.list_children(a.id)[0].id == b.id

    def test_create_folder_duplicate_name_fails(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "dup")
        with pytest.raises(VirtualFsError, match="同名"):
            vfs.create_folder(ROOT_NODE_ID, "dup")

    def test_create_folder_under_file_fails(self, vfs: VirtualFsService) -> None:
        fn = vfs.create_file(ROOT_NODE_ID, "f.txt", b"x")
        with pytest.raises(VirtualFsError, match="文件夹"):
            vfs.create_folder(fn.id, "bad")

    def test_create_folder_under_missing_parent_fails(self, vfs: VirtualFsService) -> None:
        with pytest.raises(VirtualFsError, match="父节点"):
            vfs.create_folder("nonexistent-id", "x")


class TestCreateFile:
    def test_create_file_writes_blob_and_metadata(
        self,
        vfs: VirtualFsService,
        workspace_root: Path,
    ) -> None:
        folder = vfs.create_folder(ROOT_NODE_ID, "doc")
        payload = b"hello-\xff-world"
        node = vfs.create_file(folder.id, "readme.bin", payload)
        assert node.is_file
        assert node.storage_key
        assert node.size_bytes == len(payload)
        blob_path = workspace_root / Path(node.storage_key.replace("/", "\\"))
        assert blob_path.is_file()
        assert blob_path.read_bytes() == payload

    def test_create_file_empty_content(self, vfs: VirtualFsService) -> None:
        n = vfs.create_file(ROOT_NODE_ID, "empty.txt", b"")
        assert vfs.read_file_bytes(n.id) == b""

    def test_create_file_duplicate_name_fails(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "a.txt", b"1")
        with pytest.raises(VirtualFsError, match="同名"):
            vfs.create_file(ROOT_NODE_ID, "a.txt", b"2")

    def test_list_children_folders_before_files(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "a.txt", b"1")
        vfs.create_folder(ROOT_NODE_ID, "z_folder")
        assert [n.name for n in vfs.list_children(ROOT_NODE_ID)] == ["z_folder", "a.txt"]

    def test_clone_file_uses_copy_names(self, vfs: VirtualFsService) -> None:
        src = vfs.create_file(ROOT_NODE_ID, "a.txt", b"1")
        c1 = vfs.clone_node_to_parent(src.id, ROOT_NODE_ID)
        c2 = vfs.clone_node_to_parent(src.id, ROOT_NODE_ID)
        assert c1.name == "a copy.txt"
        assert c2.name == "a copy(1).txt"
        assert vfs.read_file_bytes(c1.id) == b"1"


class TestRename:
    def test_rename_file(self, vfs: VirtualFsService) -> None:
        n = vfs.create_file(ROOT_NODE_ID, "old.txt", b"x")
        updated = vfs.rename(n.id, "new.txt")
        assert updated is not None
        assert updated.name == "new.txt"
        got = vfs.get(n.id)
        assert got is not None
        assert got.name == "new.txt"

    def test_rename_root_forbidden(self, vfs: VirtualFsService) -> None:
        with pytest.raises(VirtualFsError, match="重命名根"):
            vfs.rename(ROOT_NODE_ID, "x")

    def test_rename_conflict_fails(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "a.txt", b"")
        b = vfs.create_file(ROOT_NODE_ID, "b.txt", b"")
        with pytest.raises(VirtualFsError, match="同名"):
            vfs.rename(b.id, "a.txt")


class TestDeleteSubtree:
    def test_delete_folder_removes_descendants_and_blobs(
        self,
        vfs: VirtualFsService,
        workspace_root: Path,
    ) -> None:
        d = vfs.create_folder(ROOT_NODE_ID, "to_del")
        f = vfs.create_file(d.id, "x.dat", b"abc")
        key = f.storage_key
        vfs.delete_subtree(d.id)
        assert vfs.get(d.id) is None
        assert vfs.get(f.id) is None
        if key:
            assert not (workspace_root / Path(key.replace("/", "\\"))).is_file()

    def test_delete_root_forbidden(self, vfs: VirtualFsService) -> None:
        with pytest.raises(VirtualFsError, match="删除根"):
            vfs.delete_subtree(ROOT_NODE_ID)


class TestMove:
    def test_move_node_to_other_folder(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(ROOT_NODE_ID, "b")
        f = vfs.create_file(a.id, "movable.txt", b"hi")
        moved = vfs.move(f.id, b.id)
        assert moved.parent_id == b.id
        assert vfs.list_children(a.id) == []
        assert len(vfs.list_children(b.id)) == 1

    def test_move_forbidden_into_descendant(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(a.id, "b")
        with pytest.raises(VirtualFsError, match="子孙"):
            vfs.move(a.id, b.id)

    def test_move_root_forbidden(self, vfs: VirtualFsService) -> None:
        t = vfs.create_folder(ROOT_NODE_ID, "t")
        with pytest.raises(VirtualFsError, match="移动根"):
            vfs.move(ROOT_NODE_ID, t.id)

    def test_move_name_conflict_fails(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(ROOT_NODE_ID, "b")
        vfs.create_file(a.id, "same.txt", b"")
        f2 = vfs.create_file(b.id, "same.txt", b"")
        with pytest.raises(VirtualFsError, match="同名"):
            vfs.move(f2.id, a.id)


class TestRecycleBin:
    """工作空间内软删除：根下回收站目录与 move_node_to_recycle_bin。"""

    def test_ensure_recycle_bin_creates_marked_folder(self, vfs: VirtualFsService) -> None:
        bin_dto = vfs.ensure_recycle_bin_folder()
        assert bin_dto.is_folder
        assert bin_dto.parent_id == ROOT_NODE_ID
        assert bin_dto.extra.get(FX_RECYCLE_BIN_MARKER_KEY) is True
        again = vfs.ensure_recycle_bin_folder()
        assert again.id == bin_dto.id

    def test_ordered_child_ids_puts_recycle_bin_last(self, vfs: VirtualFsService) -> None:
        """与目录树缓存一致：根下列表中回收站须排在末尾（删除时用行号对齐模型）。"""
        vfs.create_folder(ROOT_NODE_ID, "a")
        bin_dto = vfs.ensure_recycle_bin_folder()
        vfs.create_folder(ROOT_NODE_ID, "b")
        ordered = vfs.ordered_child_ids(ROOT_NODE_ID)
        assert ordered[-1] == bin_dto.id
        raw_ids = [n.id for n in vfs.list_children(ROOT_NODE_ID)]
        assert set(raw_ids) == set(ordered)

    def test_move_to_recycle_preserves_content_and_parent_meta(self, vfs: VirtualFsService) -> None:
        d = vfs.create_folder(ROOT_NODE_ID, "work")
        f = vfs.create_file(d.id, "a.txt", b"data")
        vfs.move_node_to_recycle_bin(f.id)
        bin_dto = vfs.find_recycle_bin_folder()
        assert bin_dto is not None
        kids = vfs.list_children(bin_dto.id)
        assert len(kids) == 1
        assert kids[0].name == "a.txt"
        updated = vfs.get(f.id)
        assert updated is not None
        assert updated.parent_id == bin_dto.id
        assert updated.extra.get(FX_TRASHED_FROM_PARENT_ID_KEY) == d.id
        assert vfs.read_file_bytes(f.id) == b"data"

    def test_second_move_with_same_name_renames(self, vfs: VirtualFsService) -> None:
        d = vfs.create_folder(ROOT_NODE_ID, "work")
        f1 = vfs.create_file(d.id, "same.txt", b"1")
        f2 = vfs.create_file(ROOT_NODE_ID, "same.txt", b"2")
        vfs.move_node_to_recycle_bin(f1.id)
        vfs.move_node_to_recycle_bin(f2.id)
        bin_dto = vfs.find_recycle_bin_folder()
        assert bin_dto is not None
        names = {n.name for n in vfs.list_children(bin_dto.id)}
        assert "same.txt" in names
        assert len(names) == 2
        other = names - {"same.txt"}
        assert other.pop().startswith("same_")

    def test_cannot_move_recycle_into_itself(self, vfs: VirtualFsService) -> None:
        b = vfs.ensure_recycle_bin_folder()
        with pytest.raises(VirtualFsError, match="回收站"):
            vfs.move_node_to_recycle_bin(b.id)

    def test_cannot_move_twice(self, vfs: VirtualFsService) -> None:
        f = vfs.create_file(ROOT_NODE_ID, "x.txt", b"")
        vfs.move_node_to_recycle_bin(f.id)
        with pytest.raises(VirtualFsError, match="已在"):
            vfs.move_node_to_recycle_bin(f.id)

    def test_restore_returns_node_to_origin_parent(self, vfs: VirtualFsService) -> None:
        folder = vfs.create_folder(ROOT_NODE_ID, "work")
        node = vfs.create_file(folder.id, "a.txt", b"data")
        vfs.move_node_to_recycle_bin(node.id)
        restored = vfs.restore_node_from_recycle_bin(node.id)
        assert restored.parent_id == folder.id
        assert restored.name == "a.txt"
        assert vfs.read_file_bytes(node.id) == b"data"
        updated = vfs.get(node.id)
        assert updated is not None
        assert not updated.extra.get(FX_TRASHED_FROM_PARENT_ID_KEY)

    def test_restore_nested_selection_returns_top_trashed_item(self, vfs: VirtualFsService) -> None:
        folder = vfs.create_folder(ROOT_NODE_ID, "docs")
        child = vfs.create_file(folder.id, "a.txt", b"x")
        vfs.move_node_to_recycle_bin(folder.id)
        restored = vfs.restore_node_from_recycle_bin(child.id)
        assert restored.id == folder.id
        assert vfs.get(folder.id).parent_id == ROOT_NODE_ID
        assert vfs.get(child.id).parent_id == folder.id

    def test_restore_falls_back_to_root_when_origin_missing(self, vfs: VirtualFsService) -> None:
        folder = vfs.create_folder(ROOT_NODE_ID, "gone")
        node = vfs.create_file(folder.id, "a.txt", b"x")
        vfs.move_node_to_recycle_bin(node.id)
        vfs.delete_subtree(folder.id)
        restored = vfs.restore_node_from_recycle_bin(node.id)
        assert restored.parent_id == ROOT_NODE_ID

    def test_restore_renames_when_origin_has_same_name(self, vfs: VirtualFsService) -> None:
        folder = vfs.create_folder(ROOT_NODE_ID, "work")
        first = vfs.create_file(folder.id, "same.txt", b"1")
        vfs.move_node_to_recycle_bin(first.id)
        vfs.create_file(folder.id, "same.txt", b"2")
        restored = vfs.restore_node_from_recycle_bin(first.id)
        assert restored.parent_id == folder.id
        assert restored.name != "same.txt"
        assert restored.name.startswith("same_")


class TestReorderWithinParent:
    def test_reorder_updates_order_index(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "c")
        vfs.create_folder(ROOT_NODE_ID, "a")
        vfs.create_folder(ROOT_NODE_ID, "b")
        ids_before = [n.id for n in vfs.list_children(ROOT_NODE_ID)]
        new_order = [ids_before[1], ids_before[2], ids_before[0]]
        vfs.reorder_within_parent(ROOT_NODE_ID, new_order)
        names = [n.name for n in vfs.list_children(ROOT_NODE_ID)]
        assert names == ["a", "b", "c"]

    def test_reorder_wrong_set_raises(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "only")
        with pytest.raises(VirtualFsError, match="排序列表"):
            vfs.reorder_within_parent(ROOT_NODE_ID, [])


class TestReadWriteFile:
    def test_read_write_roundtrip(self, vfs: VirtualFsService) -> None:
        n = vfs.create_file(ROOT_NODE_ID, "rw.txt", b"old")
        vfs.write_file_bytes(n.id, b"new-content")
        assert vfs.read_file_bytes(n.id) == b"new-content"
        refreshed = vfs.get(n.id)
        assert refreshed is not None
        assert refreshed.size_bytes == len(b"new-content")

    def test_read_folder_fails(self, vfs: VirtualFsService) -> None:
        d = vfs.create_folder(ROOT_NODE_ID, "d")
        with pytest.raises(VirtualFsError):
            vfs.read_file_bytes(d.id)


class TestImportLocal:
    def test_import_file_copies_bytes(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        src = tmp_path / "source.txt"
        src.write_text("copied", encoding="utf-8")
        node = vfs.import_local_path(src, ROOT_NODE_ID)
        assert node.is_file
        assert vfs.read_file_bytes(node.id).decode("utf-8") == "copied"
        assert node.storage_key is not None
        assert "data/blobs" in node.storage_key

    def test_import_directory_tree(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "root.txt").write_text("r", encoding="utf-8")
        (tree / "sub" / "leaf.txt").write_text("l", encoding="utf-8")
        root_folder = vfs.import_local_path(tree, ROOT_NODE_ID)
        assert root_folder.is_folder
        kids = {n.name: n for n in vfs.list_children(root_folder.id)}
        assert "sub" in kids and "root.txt" in kids
        sub_id = kids["sub"].id
        sub_kids = vfs.list_children(sub_id)
        assert len(sub_kids) == 1
        assert sub_kids[0].name == "leaf.txt"

    def test_import_skips_office_lock_file(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        """单文件导入时 ``~$`` 锁文件直接忽略，不写入 VFS。"""
        lock = tmp_path / "~$Report.docx"
        lock.write_text("x", encoding="utf-8")
        assert vfs.import_local_path(lock, ROOT_NODE_ID) is None
        assert vfs.find_child_file_by_name(ROOT_NODE_ID, lock.name) is None

    def test_import_directory_skips_nested_office_lock(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "ok.txt").write_text("z", encoding="utf-8")
        (tree / "~$x.docx").write_text("lock", encoding="utf-8")
        root_folder = vfs.import_local_path(tree, ROOT_NODE_ID)
        kids = {n.name: n for n in vfs.list_children(root_folder.id)}
        assert "ok.txt" in kids
        assert "~$x.docx" not in kids

    def test_import_cancel_check_raises(self, vfs: VirtualFsService, tmp_path: Path) -> None:
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / "a.txt").write_text("a", encoding="utf-8")
        with pytest.raises(ImportCancelled):
            vfs.import_local_path(tree, ROOT_NODE_ID, cancel_check=lambda: True)

    def test_import_nonexistent_raises(self, vfs: VirtualFsService, tmp_path: Path) -> None:
        with pytest.raises(VirtualFsError, match="不存在"):
            vfs.import_local_path(tmp_path / "nope.txt", ROOT_NODE_ID)

    def test_import_second_time_skip_returns_none(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        src = tmp_path / "dup.txt"
        src.write_text("one", encoding="utf-8")
        n1 = vfs.import_local_path(src, ROOT_NODE_ID, conflict="auto_rename")
        assert n1 is not None
        src.write_text("two", encoding="utf-8")
        skipped = vfs.import_local_path(src, ROOT_NODE_ID, conflict="skip")
        assert skipped is None
        assert vfs.read_file_bytes(n1.id).decode("utf-8") == "one"

    def test_import_second_time_overwrites(
        self,
        vfs: VirtualFsService,
        tmp_path: Path,
    ) -> None:
        src = tmp_path / "ow.txt"
        src.write_text("one", encoding="utf-8")
        n1 = vfs.import_local_path(src, ROOT_NODE_ID, conflict="auto_rename")
        assert n1 is not None
        src.write_text("two", encoding="utf-8")
        n2 = vfs.import_local_path(src, ROOT_NODE_ID, conflict="overwrite")
        assert n2 is not None and n2.id == n1.id
        assert vfs.read_file_bytes(n1.id).decode("utf-8") == "two"


class TestWriteFileResolvingConflict:
    """write_file_resolving_name_conflict 与导入同名策略。"""

    def test_skip_when_file_exists(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "exist.txt", b"old")
        out = vfs.write_file_resolving_name_conflict(
            ROOT_NODE_ID,
            "exist.txt",
            b"new",
            conflict="skip",
        )
        assert out is None
        n = vfs.find_child_file_by_name(ROOT_NODE_ID, "exist.txt")
        assert n is not None and vfs.read_file_bytes(n.id) == b"old"

    def test_overwrite_updates_blob(self, vfs: VirtualFsService) -> None:
        n0 = vfs.create_file(ROOT_NODE_ID, "w.txt", b"a")
        n1 = vfs.write_file_resolving_name_conflict(
            ROOT_NODE_ID,
            "w.txt",
            b"bbb",
            conflict="overwrite",
        )
        assert n1 is not None and n1.id == n0.id
        assert vfs.read_file_bytes(n0.id) == b"bbb"

    def test_auto_rename_when_file_exists(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "u.txt", b"1")
        n2 = vfs.write_file_resolving_name_conflict(
            ROOT_NODE_ID,
            "u.txt",
            b"2",
            conflict="auto_rename",
        )
        assert n2 is not None
        assert n2.name != "u.txt"
        assert vfs.read_file_bytes(n2.id) == b"2"


class TestCreateFolderResolvingConflict:
    """create_folder_resolving_name_conflict 与全局新建文件夹策略对齐。"""

    def test_skip_when_folder_exists(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "dupdir")
        out = vfs.create_folder_resolving_name_conflict(ROOT_NODE_ID, "dupdir", conflict="skip")
        assert out is None

    def test_overwrite_returns_existing_folder(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "same")
        b = vfs.create_folder_resolving_name_conflict(ROOT_NODE_ID, "same", conflict="overwrite")
        assert b is not None and b.id == a.id

    def test_auto_rename_when_folder_exists(self, vfs: VirtualFsService) -> None:
        vfs.create_folder(ROOT_NODE_ID, "d1")
        b = vfs.create_folder_resolving_name_conflict(ROOT_NODE_ID, "d1", conflict="auto_rename")
        assert b is not None
        assert b.name != "d1"

    def test_overwrite_raises_when_file_same_name(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "x", b"")
        with pytest.raises(VirtualFsError, match="同名文件"):
            vfs.create_folder_resolving_name_conflict(ROOT_NODE_ID, "x", conflict="overwrite")


class TestVirtualFsLookupHelpers:
    """ensure_folder / find_child_file_by_name（模板批量生成依赖）。"""

    def test_ensure_folder_idempotent(self, vfs: VirtualFsService) -> None:
        a = vfs.ensure_folder(ROOT_NODE_ID, "out")
        b = vfs.ensure_folder(ROOT_NODE_ID, "out")
        assert a.id == b.id

    def test_find_child_file_by_name(self, vfs: VirtualFsService) -> None:
        vfs.create_file(ROOT_NODE_ID, "t.docx", b"x")
        n = vfs.find_child_file_by_name(ROOT_NODE_ID, "t.docx")
        assert n is not None
        assert n.name == "t.docx"


class TestVirtualFsDepthAndSubtree:
    def test_subtree_node_ids(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(a.id, "b")
        f = vfs.create_file(b.id, "t.txt", b"x")
        s = vfs.subtree_node_ids(a.id)
        assert s == {a.id, b.id, f.id}

    def test_node_depth(self, vfs: VirtualFsService) -> None:
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(a.id, "b")
        assert vfs.node_depth(a.id) == 1
        assert vfs.node_depth(b.id) == 2


class TestRepositoryCollectDescendants:
    """NodeRepository 子树收集（删除等依赖）。"""

    def test_collect_descendant_ids_includes_subtree(
        self,
        vfs_fixture: tuple[VirtualFsService, Session, Path],
    ) -> None:
        vfs, session, _ = vfs_fixture
        repo = NodeRepository(session)
        a = vfs.create_folder(ROOT_NODE_ID, "a")
        b = vfs.create_folder(a.id, "b")
        f = vfs.create_file(b.id, "f.txt", b"")
        ids = set(repo.collect_descendant_ids(a.id))
        assert ids == {a.id, b.id, f.id}
