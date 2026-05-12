"""GenerationTaskCenter：批量 Word 任务记录聚合（无 GUI 表格）。"""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QObject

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
