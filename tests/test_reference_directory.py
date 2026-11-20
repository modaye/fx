"""引用目录：按表格列匹配源文件夹，并在树里只读展开。"""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
from PySide6.QtCore import QModelIndex, Qt

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import (
    TARGET_KIND_FILE,
    ReferenceDirSpec,
    match_child_nodes,
    projection_parent_id,
    suggested_directory_name,
)
from fx.domain.types import NodeKind
from fx.domain.windows_filename import windows_filename_problem
from fx.services.reference_directory import ReferenceDirectoryService
from fx.services.reference_live_table import live_tables
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsError, VirtualFsService
from fx.ui.tree_payload_registry import ReferenceLinkPayload


def _node(node_id: str, name: str, *, folder: bool = False) -> NodeDTO:
    now = datetime.now(UTC)
    return NodeDTO(
        id=node_id,
        parent_id="src",
        name=name,
        kind=NodeKind.FOLDER if folder else NodeKind.FILE,
        order_index=0,
        storage_key=None if folder else "blob",
        mime_type="inode/directory" if folder else "text/plain",
        size_bytes=None if folder else 1,
        extra={},
        created_at=now,
        updated_at=now,
    )


def test_match_prefers_exact_name_then_stem_and_skips_duplicates() -> None:
    children = [
        _node("1", "甲.txt"),
        _node("2", "乙"),
        _node("3", "乙.pdf"),
        _node("4", "丙.txt"),
    ]
    matched = match_child_nodes(["甲", "", "乙", "甲", "没有"], children)
    assert [node.id for node in matched] == ["1", "2"]


def test_match_can_limit_kind() -> None:
    children = [_node("f", "甲.txt"), _node("d", "甲", folder=True)]
    files = match_child_nodes(["甲"], children, TARGET_KIND_FILE)
    assert [node.id for node in files] == ["f"]


def test_projection_parent_returns_to_anchor_for_top_match() -> None:
    assert (
        projection_parent_id(
            anchor_id="ref",
            folder_id="hit",
            top_match_ids={"hit"},
            real_parent_id="source",
        )
        == "ref"
    )
    assert (
        projection_parent_id(
            anchor_id="ref",
            folder_id="child",
            top_match_ids={"hit"},
            real_parent_id="hit",
        )
        == "hit"
    )
    assert (
        projection_parent_id(
            anchor_id="ref",
            folder_id="ref",
            top_match_ids={"hit"},
            real_parent_id="root",
        )
        is None
    )


def test_reference_directory_follows_saved_table_and_refuses_writes(vfs: VirtualFsService) -> None:
    source = vfs.create_folder(ROOT_NODE_ID, "源")
    vfs.create_file(source.id, "甲.txt", b"a")
    nested = vfs.create_folder(source.id, "乙")
    vfs.create_file(nested.id, "内.txt", b"b")
    table = vfs.create_file(ROOT_NODE_ID, "名单.csv", "姓名\n甲\n乙\n".encode("utf-8-sig"))
    service = ReferenceDirectoryService(vfs)
    created = service.create(
        ROOT_NODE_ID,
        "引用",
        ReferenceDirSpec(
            table_node_id=table.id,
            column="姓名",
            source_folder_id=source.id,
            sheet_name="名单",
        ),
    )
    assert [node.name for node in service.matches(spec_of(created))] == ["甲.txt", "乙"]
    assert [node.name for node in service.listing(created.id, nested.id)] == ["内.txt"]

    try:
        vfs.create_file(created.id, "不许.txt", b"x")
        raise AssertionError("引用目录里不该能新建文件")
    except VirtualFsError as exc:
        assert "引用目录" in str(exc)


def test_plan_picks_the_column_and_nearby_folder_with_more_hits(vfs: VirtualFsService) -> None:
    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    source = vfs.create_folder(parent.id, "人员")
    far = vfs.create_folder(ROOT_NODE_ID, "别处")
    vfs.create_file(source.id, "甲.txt", b"a")
    vfs.create_file(source.id, "乙.txt", b"b")
    vfs.create_file(far.id, "甲.txt", b"a")
    table = vfs.create_file(parent.id, "名单.csv", "编号,姓名\n1,甲\n2,乙\n".encode())
    plan = ReferenceDirectoryService(vfs).plan_for(
        table,
        vfs.read_file_bytes(table.id),
        place_parent_id=parent.id,
    )
    assert plan.column == "姓名"
    assert plan.source_folder_id == source.id
    assert plan.directory_name == "本次人员"
    assert plan.place_parent_id == ROOT_NODE_ID
    column = plan.column_option("名单", "姓名")
    assert column is not None
    assert column.best_folder is not None
    assert column.best_folder.match_count == 2
    assert column.best_folder.sample_names == ("甲.txt", "乙.txt")


def test_plan_prefers_the_table_folder_when_hit_counts_tie(vfs: VirtualFsService) -> None:
    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    far = vfs.create_folder(ROOT_NODE_ID, "别处")
    vfs.create_file(parent.id, "甲.txt", b"a")
    vfs.create_file(parent.id, "乙.txt", b"b")
    vfs.create_file(far.id, "甲.txt", b"a")
    vfs.create_file(far.id, "乙.txt", b"b")
    table = vfs.create_file(parent.id, "名单.csv", "姓名\n甲\n乙\n".encode("utf-8-sig"))
    plan = ReferenceDirectoryService(vfs).plan_for(
        table,
        vfs.read_file_bytes(table.id),
        place_parent_id=parent.id,
    )
    assert plan.source_folder_id == parent.id


def test_suggested_name_is_personnel_folder() -> None:
    assert suggested_directory_name("部门/姓名") == "本次人员"
    assert windows_filename_problem(suggested_directory_name()) is None


def test_slash_in_column_name_still_creates_the_directory(vfs: VirtualFsService) -> None:
    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    source = vfs.create_folder(parent.id, "人员")
    vfs.create_file(source.id, "甲.txt", b"a")
    table = vfs.create_file(parent.id, "名单.csv", "部门/姓名\n甲\n".encode())
    service = ReferenceDirectoryService(vfs)
    plan = service.plan_for(table, vfs.read_file_bytes(table.id), place_parent_id=parent.id)
    assert plan.column == "部门/姓名"
    assert "/" not in plan.directory_name
    created = service.create(
        plan.place_parent_id,
        plan.directory_name,
        ReferenceDirSpec(
            table_node_id=table.id,
            column=plan.column,
            source_folder_id=plan.source_folder_id,
            sheet_name=plan.sheet_name,
        ),
    )
    assert created.name == "本次人员"
    assert created.parent_id == ROOT_NODE_ID
    assert [node.name for node in service.matches(spec_of(created))] == ["甲.txt"]


def test_plan_places_the_directory_at_workspace_root(vfs: VirtualFsService) -> None:
    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    table = vfs.create_file(parent.id, "名单.csv", "姓名\n甲\n".encode("utf-8-sig"))
    plan = ReferenceDirectoryService(vfs).plan_for(
        table,
        vfs.read_file_bytes(table.id),
        place_parent_id=parent.id,
    )
    assert plan.place_parent_id == ROOT_NODE_ID
    assert plan.directory_name == "本次人员"


def test_reference_directory_operations_see_matched_files(vfs: VirtualFsService) -> None:
    from fx.services.docx_integrity import collect_docx_files_in_subtree
    from fx.ui.document_actions.folder_export import collect_files_for_folder_export

    source = vfs.create_folder(ROOT_NODE_ID, "本次人员")
    vfs.create_file(source.id, "甲.txt", b"a")
    person = vfs.create_folder(source.id, "乙")
    vfs.create_file(person.id, "内.txt", b"b")
    vfs.create_file(person.id, "证.docx", b"c")
    vfs.create_file(source.id, "丙.txt", b"d")
    table = vfs.create_file(ROOT_NODE_ID, "名单.csv", "姓名\n甲\n乙\n".encode("utf-8-sig"))
    service = ReferenceDirectoryService(vfs)
    created = service.create(
        ROOT_NODE_ID,
        "引用",
        ReferenceDirSpec(
            table_node_id=table.id,
            column="姓名",
            source_folder_id=source.id,
            sheet_name="名单",
        ),
    )
    names = {vfs.get(node_id).name for node_id in service.content_node_ids(created.id)}
    assert names == {"甲.txt", "乙", "内.txt", "证.docx"}
    assert [node.name for node in collect_docx_files_in_subtree(vfs, created.id)] == ["证.docx"]
    exported = {path.as_posix(): node.name for node, path in collect_files_for_folder_export(vfs, created)}
    assert exported == {"甲.txt": "甲.txt", "乙/内.txt": "内.txt", "乙/证.docx": "证.docx"}


def test_plan_avoids_an_existing_directory_name(vfs: VirtualFsService) -> None:
    vfs.create_folder(ROOT_NODE_ID, "本次人员")
    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    table = vfs.create_file(parent.id, "名单.csv", "姓名\n甲\n".encode("utf-8-sig"))
    plan = ReferenceDirectoryService(vfs).plan_for(
        table,
        vfs.read_file_bytes(table.id),
        place_parent_id=parent.id,
    )
    assert plan.place_parent_id == ROOT_NODE_ID
    assert plan.directory_name == "本次人员 (2)"


def test_dialog_opens_with_the_suggested_binding(qapp, vfs: VirtualFsService) -> None:
    from fx.ui.dialogs.reference_directory_dialog import ReferenceDirectoryDialog

    parent = vfs.create_folder(ROOT_NODE_ID, "项目")
    source = vfs.create_folder(parent.id, "人员")
    vfs.create_file(source.id, "甲.txt", b"a")
    vfs.create_file(source.id, "乙.txt", b"b")
    table = vfs.create_file(parent.id, "名单.csv", "编号,姓名\n1,甲\n2,乙\n".encode())
    dialog = ReferenceDirectoryDialog(vfs, table, default_parent_id=parent.id)
    dialog.ensure_planned_for_tests()
    spec = dialog.spec()
    assert dialog.directory_name() == "本次人员"
    assert dialog.place_parent_id() == ROOT_NODE_ID
    assert spec.column == "姓名"
    assert spec.source_folder_id == source.id
    assert spec.target_kind == "any"
    assert not dialog._form.isRowVisible(dialog._sheet)


def test_plan_prefers_requested_sheet_over_higher_hit_count(vfs: VirtualFsService) -> None:
    """右键点在「本次人员」时，不能因另一张表命中更多而默认换表。"""
    import io

    import openpyxl

    source = vfs.create_folder(ROOT_NODE_ID, "人员")
    for name in ("甲", "乙", "丙"):
        vfs.create_file(source.id, f"{name}.txt", b"x")
    book = openpyxl.Workbook()
    yj = book.active
    assert yj is not None
    yj.title = "yj"
    yj["A1"] = "姓名身份证"
    yj["A2"] = "甲"
    yj["A3"] = "乙"
    yj["A4"] = "丙"
    current = book.create_sheet("本次人员")
    current["A1"] = "姓名身份证"
    current["A2"] = "甲"
    buf = io.BytesIO()
    book.save(buf)
    table = vfs.create_file(ROOT_NODE_ID, "date.xlsx", buf.getvalue())
    service = ReferenceDirectoryService(vfs)
    auto = service.plan_for(table, vfs.read_file_bytes(table.id), place_parent_id=ROOT_NODE_ID)
    assert auto.sheet_name == "yj"
    preferred = service.plan_for(
        table,
        vfs.read_file_bytes(table.id),
        place_parent_id=ROOT_NODE_ID,
        preferred_sheet_name="本次人员",
    )
    assert preferred.sheet_name == "本次人员"
    column = preferred.column_option("本次人员", "姓名身份证")
    assert column is not None
    assert column.best_folder is not None
    assert column.best_folder.match_count == 1


def test_plan_uses_live_table_snapshot_for_match_counts(vfs: VirtualFsService) -> None:
    """打开中的表格删到只剩一行时，规划预览应跟着变，而不是沿用磁盘旧数据。"""
    source = vfs.create_folder(ROOT_NODE_ID, "人员")
    vfs.create_file(source.id, "甲.txt", b"a")
    vfs.create_file(source.id, "乙.txt", b"b")
    table = vfs.create_file(ROOT_NODE_ID, "名单.csv", "姓名\n甲\n乙\n".encode("utf-8-sig"))
    live_tables().clear()
    live_tables().publish_frame(table.id, "名单", pd.DataFrame({"姓名": ["甲"]}))
    try:
        plan = ReferenceDirectoryService(vfs).plan_for(
            table,
            vfs.read_file_bytes(table.id),
            place_parent_id=ROOT_NODE_ID,
            preferred_sheet_name="名单",
        )
        column = plan.column_option("名单", "姓名")
        assert column is not None
        assert column.best_folder is not None
        assert column.best_folder.match_count == 1
    finally:
        live_tables().clear()


def test_open_table_snapshot_overrides_saved_bytes(vfs: VirtualFsService) -> None:
    live_tables().clear()
    source = vfs.create_folder(ROOT_NODE_ID, "源")
    vfs.create_file(source.id, "甲.txt", b"a")
    vfs.create_file(source.id, "丙.txt", b"c")
    table = vfs.create_file(ROOT_NODE_ID, "名单.csv", "姓名\n甲\n".encode("utf-8-sig"))
    service = ReferenceDirectoryService(vfs)
    spec = ReferenceDirSpec(
        table_node_id=table.id,
        column="姓名",
        source_folder_id=source.id,
        sheet_name="名单",
    )
    assert [node.name for node in service.matches(spec)] == ["甲.txt"]
    live_tables().publish_frame(table.id, "名单", pd.DataFrame({"姓名": ["丙"]}))
    assert [node.name for node in service.matches(spec)] == ["丙.txt"]
    live_tables().clear()


def test_tree_shows_read_only_projection(qapp, vfs: VirtualFsService) -> None:
    from fx.ui.file_icon_registry import FileIconRegistry
    from fx.ui.tree_model import VfsTreeModel

    model = VfsTreeModel(vfs, FileIconRegistry(), None)
    live_tables().clear()
    source = vfs.create_folder(ROOT_NODE_ID, "源")
    vfs.create_file(source.id, "甲.txt", b"a")
    nested = vfs.create_folder(source.id, "乙")
    vfs.create_file(nested.id, "内.txt", b"b")
    table = vfs.create_file(ROOT_NODE_ID, "名单.csv", "姓名\n甲\n乙\n".encode("utf-8-sig"))
    ReferenceDirectoryService(vfs).create(
        ROOT_NODE_ID,
        "引用",
        ReferenceDirSpec(
            table_node_id=table.id,
            column="姓名",
            source_folder_id=source.id,
            sheet_name="名单",
        ),
    )
    model.invalidate_and_reset()
    anchor = _index_named(model, QModelIndex(), "引用")
    assert anchor is not None
    assert "引用目录" in str(model.data(anchor, Qt.ItemDataRole.ToolTipRole))
    assert model.rowCount(anchor) == 2
    assert model.resolve_drop_parent(anchor) == ""

    first = model.index(0, 0, anchor)
    assert isinstance(first.internalPointer(), ReferenceLinkPayload)
    assert not (model.flags(first) & Qt.ItemFlag.ItemIsDragEnabled)
    assert model.data(first, Qt.ItemDataRole.FontRole) is None

    folder = _index_named(model, anchor, "乙")
    assert folder is not None
    assert model.rowCount(folder) == 1
    inner = model.index(0, 0, folder)
    assert model.data(inner) == "内.txt"
    assert model.parent(inner) == folder

    live_tables().publish_frame(table.id, "名单", pd.DataFrame({"姓名": ["甲"]}))
    anchor_id = model.node_id_from_index(anchor)
    assert anchor_id is not None
    model.refresh_references_for_table(table.id)
    anchor = model.index_for_node_id(anchor_id)
    assert model.rowCount(anchor) == 1
    assert model.data(model.index(0, 0, anchor)) == "甲.txt"
    live_tables().clear()


def _index_named(model, parent: QModelIndex, name: str) -> QModelIndex | None:
    for row in range(model.rowCount(parent)):
        index = model.index(row, 0, parent)
        if model.data(index) == name:
            return index
    return None


def spec_of(node: NodeDTO) -> ReferenceDirSpec:
    from fx.domain.reference_directory import spec_from_extra

    spec = spec_from_extra(node.extra)
    assert spec is not None
    return spec
