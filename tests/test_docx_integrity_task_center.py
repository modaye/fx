"""Word 文件校验任务在任务中心的记录与展示。"""

from __future__ import annotations

import pytest

from fx.features.document_ops.infrastructure.docx_integrity import DocxIntegrityTaskResult
from fx.ui.generation_task_center import GenerationTaskCenter


@pytest.fixture
def task_center(qapp):  # noqa: ARG001
    return GenerationTaskCenter()


class TestDocxIntegrityTaskCenter:
    def test_finish_writes_row_details(self, task_center: GenerationTaskCenter) -> None:
        task_center.on_task_started("t1", "Word 文件校验", "项目 / 文档", 2)

        result = DocxIntegrityTaskResult(
            folder_display_path="项目 / 文档",
            total=2,
            processed=2,
            ok_count=1,
            bad_count=1,
            row_details=[(0, "损坏", "项目 / 文档 / b.docx")],
            row_detail_node_ids=["id-b"],
        )
        task_center.on_task_finished("t1", result)
        rec = task_center.get_record("t1")
        assert rec is not None
        assert rec.task_kind == "docx_integrity"
        assert rec.state == "completed"
        assert len(rec.row_details or []) == 1
        assert "b.docx" in rec.row_details[0][2]
        assert "b.docx" in (rec.error_detail or "")
