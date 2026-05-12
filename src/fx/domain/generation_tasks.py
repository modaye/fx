"""批量 Word 生成任务中心领域模型：与会话内 UI 状态栏任务互补的持久化列表记录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class BatchGenerationTaskRecord:
    """
    单次「从数据表批量生成 Word」任务在任务中心中的一条记录。

    与 :class:`~fx.services.batch_docx_generation.BatchDocxBatchResult` 在完成时关联。

    ``row_details``：每项为 ``(数据表行号 0-based, 状态, 说明)``；UI 展示为 1-based 行号。
    ``row_detail_output_node_ids``：与 ``row_details`` 等长，仅「成功」项为对应输出文件节点 id。
    旧记录或失败任务可能为 ``None``。
    """

    task_id: str
    title: str
    data_source_name: str
    state: str
    """``running`` | ``completed`` | ``failed``"""
    started_at: datetime
    finished_at: datetime | None = None
    total_rows: int = 0
    current: int = 0
    status_message: str = ""
    summary: str = ""
    error_detail: str | None = None
    row_details: list[tuple[int, str, str]] | None = None
    row_detail_output_node_ids: list[str | None] | None = None
    output_anchor_node_id: str | None = None
    """首个成功生成文件的 VFS 节点 id；供摘要等场景使用。"""
    output_display_path: str = ""
    """相对工作区的展示路径（``名称 / 子文件夹 / 文件``）；无输出时为 ``—``。"""


__all__ = ["BatchGenerationTaskRecord"]
