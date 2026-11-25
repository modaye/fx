"""工作空间全局筛选：扁平淡存与可见性批量计算。"""

from __future__ import annotations

from fx.services.directory_visibility import DirectoryVisibilityPolicy
from fx.services.virtual_fs import ROOT_NODE_ID
from fx.services.workspace_search_catalog import WorkspaceSearchCatalog
from fx.settings import FxAppSettings


def _policy_with_hidden(*names: str) -> DirectoryVisibilityPolicy:
    settings = FxAppSettings.model_construct(
        debug=False,
        hidden_folders=list(names),
        hidden_directory_patterns=[],
    )
    return DirectoryVisibilityPolicy(settings)


def test_list_all_nodes_single_query(vfs_fixture) -> None:
    vfs, session, _root = vfs_fixture
    root = vfs.create_folder(ROOT_NODE_ID, "proj")
    vfs.create_file(root.id, "a.txt", b"x")
    vfs.create_file(root.id, "b.txt", b"y")
    session.commit()

    all_nodes = vfs.list_all_nodes()
    names = {n.name for n in all_nodes}
    assert "proj" in names
    assert "a.txt" in names
    assert "b.txt" in names
    assert len(all_nodes) >= 4  # root + proj + 2 files


def test_obscured_ids_for_nodes_hides_subtree(vfs_fixture) -> None:
    vfs, session, _root = vfs_fixture
    hidden = vfs.create_folder(ROOT_NODE_ID, ".fx-cache")
    child = vfs.create_folder(hidden.id, "inner")
    vfs.create_file(child.id, "secret.docx", b"PK")
    visible = vfs.create_file(ROOT_NODE_ID, "readme.txt", b"hi")
    session.commit()

    nodes = vfs.list_all_nodes()
    policy = _policy_with_hidden(".fx-cache")
    obscured = policy.obscured_ids_for_nodes(nodes)
    assert hidden.id in obscured
    assert child.id in obscured
    assert visible.id not in obscured


def test_workspace_search_catalog_builds_labels(vfs_fixture) -> None:
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "docs")
    vfs.create_file(folder.id, "report.docx", b"PK")
    session.commit()

    catalog = WorkspaceSearchCatalog.build(vfs)
    assert len(catalog.nodes) == 2
    file_node = next(n for n in catalog.nodes if n.name == "report.docx")
    assert catalog.folder_labels[file_node.id] == "docs"
    assert "report" in catalog.name_lower[file_node.id]


def test_workspace_search_catalog_respects_hidden(vfs_fixture) -> None:
    vfs, session, _root = vfs_fixture
    hidden = vfs.create_folder(ROOT_NODE_ID, ".git")
    vfs.create_file(hidden.id, "config", b"x")
    vfs.create_file(ROOT_NODE_ID, "ok.txt", b"y")
    session.commit()

    policy = _policy_with_hidden(".git")
    catalog = WorkspaceSearchCatalog.build(vfs, directory_visibility=policy)
    names = {n.name for n in catalog.nodes}
    assert "ok.txt" in names
    assert "config" not in names
