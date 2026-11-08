"""GenerationTaskCenter：批量 Word 任务记录聚合（无 GUI 表格）。"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QObject

from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.generation_task_center import GenerationTaskCenter


def test_generation_task_center_lifecycle() -> None:
    parent = QObject()
    c = GenerationTaskCenter(parent)
    c.on_task_started("tid-a", "生成sales文档", "sales.xlsx", 5)
    recs = c.records_newest_first()
    assert len(recs) == 1
    assert recs[0].state == "running"
    assert recs[0].data_source_name == "sales.xlsx"
    assert recs[0].total_rows == 5

    c.on_task_progress("tid-a", 2, 5, "第 3 行")
    r2 = c.records_newest_first()[0]
    assert r2.current == 2
    assert r2.status_message == "第 3 行"

    result = SimpleNamespace(
        success=4,
        skipped=1,
        failed=0,
        errors=[],
        created_node_ids=["node-a"],
        row_details=[(0, "成功", "a.docx"), (1, "跳过", "skip")],
    )
    c.on_task_finished("tid-a", result)
    r3 = c.records_newest_first()[0]
    assert r3.state == "completed"
    assert "成功 4" in r3.summary
    assert r3.row_details is not None
    assert len(r3.row_details) == 2
    assert r3.row_detail_output_node_ids == ["node-a", None]
    assert c.get_record("tid-a") is r3

    c.on_task_started("tid-b", "生成other文档", "other.csv", 1)
    c.on_task_failed("tid-b", "磁盘满")
    assert c.records_newest_first()[0].task_id == "tid-b"
    assert c.records_newest_first()[0].state == "failed"

    c.clear_finished()
    assert not c.records_newest_first()


def test_vfs_node_display_path_joins_folder_and_file(vfs: VirtualFsService) -> None:
    out = vfs.create_folder(ROOT_NODE_ID, "输出")
    f = vfs.create_file(out.id, "a.docx", b"x")
    p = GenerationTaskCenter.vfs_node_display_path(vfs, f.id)
    assert p == "输出 / a.docx"


def test_on_task_finished_replaces_success_detail_with_virtual_path(vfs: VirtualFsService) -> None:
    """任务中心注入 VFS 提供者时，逐行「成功」说明由文件名扩展为完整虚拟路径。"""

    out = vfs.create_folder(ROOT_NODE_ID, "输出")
    f = vfs.create_file(out.id, "a.docx", b"x")
    c = GenerationTaskCenter(vfs_provider=lambda: vfs)
    c.on_task_started("tid-path", "批量", "data.xlsx", 1)
    result = SimpleNamespace(
        success=1,
        skipped=0,
        failed=0,
        errors=[],
        created_node_ids=[f.id],
        row_details=[(0, "成功", "a.docx")],
        cancelled=False,
    )
    c.on_task_finished("tid-path", result)
    rec = c.get_record("tid-path")
    assert rec is not None
    assert rec.row_details is not None
    assert rec.row_details[0][2] == "输出 / a.docx"
    assert rec.output_display_path == "输出 / a.docx"


def test_on_task_finished_without_vfs_falls_back_to_node_id(vfs: VirtualFsService) -> None:
    """未注入工作区（例如工作空间已关闭）时，输出路径退回节点 id，不访问宿主私有属性。"""
    out = vfs.create_folder(ROOT_NODE_ID, "输出")
    f = vfs.create_file(out.id, "a.docx", b"x")
    c = GenerationTaskCenter()
    c.on_task_started("tid-novfs", "批量", "data.xlsx", 1)
    result = SimpleNamespace(
        success=1,
        skipped=0,
        failed=0,
        errors=[],
        created_node_ids=[f.id],
        row_details=[(0, "成功", "a.docx")],
        cancelled=False,
    )
    c.on_task_finished("tid-novfs", result)
    rec = c.get_record("tid-novfs")
    assert rec is not None
    assert rec.output_display_path == f.id
