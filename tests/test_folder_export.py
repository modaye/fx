"""文件夹导出：多选去重与相对路径收集。"""

from __future__ import annotations

from pathlib import Path

from fx.domain.dtos import NodeDTO
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.document_actions.folder_export import (
    collect_files_for_folder_export,
    folder_export_disk_label,
    normalize_folder_export_roots,
    resolve_folder_export_base,
    vfs_relative_path_within_folder,
)


def _folder(vfs: VirtualFsService, name: str, parent_id: str = ROOT_NODE_ID) -> NodeDTO:
    return vfs.create_folder(parent_id, name)


def _file(vfs: VirtualFsService, name: str, parent_id: str, data: bytes = b"x") -> NodeDTO:
    return vfs.create_file(parent_id, name, data=data)


def test_normalize_removes_nested_folder_selection(vfs: VirtualFsService) -> None:
    parent = _folder(vfs, "parent")
    child = _folder(vfs, "child", parent.id)
    roots = normalize_folder_export_roots(vfs, [parent, child])
    assert len(roots) == 1
    assert roots[0].id == parent.id


def test_normalize_keeps_sibling_folders(vfs: VirtualFsService) -> None:
    a = _folder(vfs, "a")
    b = _folder(vfs, "b")
    roots = normalize_folder_export_roots(vfs, [a, b])
    assert {n.id for n in roots} == {a.id, b.id}


def test_collect_files_nested_paths(vfs: VirtualFsService) -> None:
    root = _folder(vfs, "proj")
    sub = _folder(vfs, "sub", root.id)
    f1 = _file(vfs, "a.txt", root.id)
    f2 = _file(vfs, "b.txt", sub.id)
    items = collect_files_for_folder_export(vfs, root)
    by_id = {n.id: rel for n, rel in items}
    assert by_id[f1.id] == Path("a.txt")
    assert by_id[f2.id] == Path("sub") / "b.txt"


def test_vfs_relative_path_within_root(vfs: VirtualFsService) -> None:
    root = _folder(vfs, "r")
    f = _file(vfs, "doc.pdf", root.id)
    assert vfs_relative_path_within_folder(vfs, f.id, root.id) == Path("doc.pdf")


def test_normalize_includes_workspace_root(vfs: VirtualFsService) -> None:
    root_node = vfs.get(ROOT_NODE_ID)
    assert root_node is not None
    child = _folder(vfs, "only")
    roots = normalize_folder_export_roots(vfs, [root_node, child])
    assert len(roots) == 1
    assert roots[0].id == ROOT_NODE_ID


def test_resolve_folder_export_base_creates_named_subdir(
    vfs: VirtualFsService, tmp_path: Path
) -> None:
    """单选文件夹时亦应在目标目录下创建同名子文件夹，而非摊平内容。"""
    proj = _folder(vfs, "我的项目")
    base = resolve_folder_export_base(tmp_path, proj)
    assert base == tmp_path / "我的项目"
    base.mkdir()
    again = resolve_folder_export_base(tmp_path, proj)
    assert again == tmp_path / "我的项目 (2)"


def test_folder_export_disk_label_for_workspace_root(vfs: VirtualFsService) -> None:
    root_node = vfs.get(ROOT_NODE_ID)
    assert root_node is not None
    assert folder_export_disk_label(root_node) == "工作空间"
