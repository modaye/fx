"""批量 Word 生成任务中心领域模型：与会话内 UI 状态栏任务互补的持久化列表记录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(slots=True)
class BatchGenerationTaskRecord:
    """
    单次「从数据表批量生成 Word」任务在任务中心中的一条记录。

    与 :class:`~fx.features.batch_generation.infrastructure.batch_docx.service.BatchDocxBatchResult` 在完成时关联。

    ``row_details``：每项为 ``(数据表行号 0-based, 状态, 说明)``；UI 展示为 1-based 行号。
    「成功」行的说明在完成时由任务中心解析为**相对工作区根的完整虚拟路径**（``文件夹 / … / 文件名``），
    与主表「输出路径」风格一致；跳过/失败等行仍为服务层给出的说明文本。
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
    output_local_paths: list[str] | None = None
    """
    本机结果文件的绝对路径。

    导航面板的证件检查和信息提取不进工作区目录树，任务中心靠这份路径在资源管理器里选中。
    工作区任务保持 ``None``。
    """
    task_kind: str = "batch_generate"
    """
    ``batch_generate``：数据表批量生成 Word；
    ``docx_integrity``：文件夹 Word 校验；
    ``template_marker_validate``：模板 Jinja 标记与数据列对齐校验。
    """


__all__ = ["BatchGenerationTaskRecord"]
