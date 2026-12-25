"""批量生成稳定 DTO。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BatchDocxBatchResult:
    """
    单次批量任务的统计结果。

    ``row_details``：每项为 ``(数据表行号 0-based, 状态, 说明)``，与勾选行处理顺序一致。

    ``cancelled``：用户在处理中途请求中断（未处理行不再执行）。
    """

    success: int = 0
    skipped: int = 0
    failed: int = 0
    errors: list[tuple[int, str]] = field(default_factory=list)
    created_node_ids: list[str] = field(default_factory=list)
    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    cancelled: bool = False
