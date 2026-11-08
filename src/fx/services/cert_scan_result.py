"""证件有效期扫描结果：供任务中心展示的一次扫描汇总。

结构刻意与 :class:`~fx.services.docx_integrity.DocxIntegrityTaskResult` 对齐
（``row_details`` + ``row_detail_node_ids``），这样任务中心 Tab 的逐行展示
与「点击定位到树节点」不需要为新的任务类型写分支。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from fx_certscan.types import CertStatus

__all__ = ["CertScanTaskResult"]


@dataclass
class CertScanTaskResult:
    """
    一次证件有效期扫描的结果。

    ``row_details``：每项为 ``(序号 0-based, 状态文案, 说明)``；说明为
    工作区内完整虚拟路径 + 判定依据，便于在任务中心直接定位并复核。

    ``row_detail_node_ids``：与 ``row_details`` 等长的 VFS 节点 id。
    """

    folder_display_path: str = ""
    total: int = 0
    processed: int = 0
    expired_count: int = 0
    urgent_count: int = 0
    valid_count: int = 0
    permanent_count: int = 0
    unrecognized_count: int = 0
    error_count: int = 0
    cancelled: bool = False
    report_display_path: str = ""
    """报告文件在工作区中的展示路径；未生成时为空串。"""

    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    row_detail_node_ids: list[str | None] = field(default_factory=list)

    report_local_path: Path | None = None
    """报告的本机落盘路径，用于「打开报告」；仅当报告同时写到磁盘时非空。"""

    report_node_id: str = ""
    """报告在工作区中的节点 id，便于在树中定位或直接打开。"""

    report_parent_id: str = ""
    """报告所在父节点 id；UI 据此增量刷新该目录，让新文件立刻出现在树里。"""

    @property
    def bad_count(self) -> int:
        """过期 + 即将过期，需要用户处理的数量。"""
        return self.expired_count + self.urgent_count

    def summary_text(self) -> str:
        parts = [
            f"过期 {self.expired_count}",
            f"临期 {self.urgent_count}",
            f"有效 {self.valid_count}",
        ]
        if self.permanent_count:
            parts.append(f"永久 {self.permanent_count}")
        if self.unrecognized_count:
            parts.append(f"未识别 {self.unrecognized_count}")
        if self.error_count:
            parts.append(f"失败 {self.error_count}")
        text = "，".join(parts)
        return f"已取消 — {text}" if self.cancelled else text


def status_label(status: CertStatus) -> str:
    """扫描状态 → 任务中心展示文案。"""
    return status.value
