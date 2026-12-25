"""GenerationTaskCenter：批量 Word 任务记录聚合（无 GUI 表格）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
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


def test_local_cert_results_can_be_selected_from_the_task_center() -> None:
    """导航面板写到本机的报告和信息表，要记在任务上，方便之后在资源管理器里选中。"""
    from fx.features.certificates.domain.info_extract_result import CertInfoExtractResult, CertInfoFile
    from fx.features.certificates.domain.scan_result import CertScanTaskResult
    from fx.ui.local_output_reveal import primary_local_reveal_path

    center = GenerationTaskCenter()
    center.on_task_started("scan", "证件有效期扫描", "证件", 1)
    center.on_task_finished(
        "scan",
        CertScanTaskResult(
            total=1,
            processed=1,
            expired_count=1,
            report_display_path=r"D:\证件扫描结果\有效期.xlsx",
            report_local_path=Path(r"D:\证件扫描结果\有效期.xlsx"),
        ),
    )
    scan = center.get_record("scan")
    assert scan is not None
    assert scan.task_kind == "cert_scan"
    assert scan.output_local_paths == [r"D:\证件扫描结果\有效期.xlsx"]
    assert primary_local_reveal_path(scan.output_local_paths or []) == Path(r"D:\证件扫描结果\有效期.xlsx")

    center.on_task_started("info", "提取证件信息", "证件", 2)
    center.on_task_finished(
        "info",
        CertInfoExtractResult(
            total=2,
            processed=2,
            extracted=2,
            output_location=r"D:\证件扫描结果",
            info_files=[
                CertInfoFile("建造师证", r"D:\证件扫描结果\建造师证.xlsx", "", 2),
                CertInfoFile("身份证", r"D:\证件扫描结果\身份证.xlsx", "", 1),
            ],
        ),
    )
    info = center.get_record("info")
    assert info is not None
    assert info.task_kind == "cert_info_extract"
    assert info.output_local_paths == [
        r"D:\证件扫描结果\建造师证.xlsx",
        r"D:\证件扫描结果\身份证.xlsx",
    ]
    assert Path(info.output_display_path) == Path(r"D:\证件扫描结果")


def test_workspace_cert_info_stays_on_the_tree_node() -> None:
    """工作区里的信息表仍用节点 id 定位，不当成本机路径。"""
    from fx.features.certificates.domain.info_extract_result import CertInfoExtractResult, CertInfoFile

    center = GenerationTaskCenter()
    center.on_task_started("vfs-info", "提取证件信息", "证件", 1)
    center.on_task_finished(
        "vfs-info",
        CertInfoExtractResult(
            total=1,
            processed=1,
            extracted=1,
            output_location="证件扫描结果",
            info_files=[CertInfoFile("建造师证", "建造师证.xlsx", "node-1", 1, parent_id="folder")],
        ),
    )
    record = center.get_record("vfs-info")
    assert record is not None
    assert record.output_local_paths is None
    assert record.output_anchor_node_id == "node-1"
    assert record.output_display_path == "证件扫描结果"
