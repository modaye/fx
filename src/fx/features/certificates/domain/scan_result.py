"""证件有效期扫描结果：供任务中心展示的一次扫描汇总。

结构刻意与 :class:`~fx.features.document_ops.infrastructure.docx_integrity.DocxIntegrityTaskResult` 对齐
（``row_details`` + ``row_detail_node_ids``），这样任务中心 Tab 的逐行展示
与「点击定位到树节点」不需要为新的任务类型写分支。

计数口径：独立图片一张算一条，Word 文档一份算一条。``docx_image_count``
只说明这些文档里识别了多少张内嵌图片，它们已经和正文、表格合并进同一条结论。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from fx_certscan.types import CertStatus

__all__ = ["CertScanTaskResult", "status_label"]


@dataclass
class CertScanTaskResult:
    """
    一次证件有效期扫描的结果。

    ``row_details``：每项为 ``(序号 0-based, 状态文案, 说明)``；说明为
    工作区内完整虚拟路径（Word 内嵌图片则为「文档名 [图片 i/n]」）+ 判定依据，
    便于在任务中心直接定位并复核。

    ``row_detail_node_ids``：与 ``row_details`` 等长的 VFS 节点 id。
    """

    folder_display_path: str = ""
    total: int = 0
    processed: int = 0
    expired_count: int = 0
    urgent_count: int = 0
    valid_count: int = 0
    permanent_count: int = 0
    not_qualified_count: int = 0
    """规则可判定但不满足要求（如缴费记录未覆盖最近三个月）。"""

    needs_review_count: int = 0
    """命中规则但缺少判定数据（如未读出缴费月份），需人工复核。"""

    unrecognized_count: int = 0
    error_count: int = 0
    cancelled: bool = False
    report_display_path: str = ""
    """报告文件在工作区中的展示路径；未生成时为空串。"""

    docx_image_count: int = 0
    """Word 文档中被 OCR 的内嵌图片张数（已合并进对应文档的那一条结论）。"""

    docx_file_count: int = 0
    """按整份判定的 Word 文档个数。"""

    duplicate_skipped: int = 0
    """因内容完全相同而被跳过的图片数（如证件既存图片又插进 Word）。"""

    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    row_detail_node_ids: list[str | None] = field(default_factory=list)

    report_local_path: Path | None = None
    """报告的本机落盘路径，用于「打开报告」；仅当报告同时写到磁盘时非空。"""

    report_node_id: str = ""
    """报告在工作区中的节点 id，便于在树中定位或直接打开。"""

    report_parent_id: str = ""
    """报告所在父节点 id（「证件扫描结果」文件夹）；UI 据此刷新该目录。"""

    report_container_id: str = ""
    """结果文件夹的父节点。新建文件夹时要连这个节点一起刷新，否则树上看不到目录。"""

    @property
    def bad_count(self) -> int:
        """过期 + 临期 + 不合格 + 待核对，需要用户处理的数量。"""
        return (
            self.expired_count
            + self.urgent_count
            + self.not_qualified_count
            + self.needs_review_count
        )

    @property
    def image_file_count(self) -> int:
        """独立图片文件的张数（总数减去 Word 文档条数）。"""
        return max(0, self.total - self.docx_file_count)

    def summary_text(self) -> str:
        parts = [
            f"过期 {self.expired_count}",
            f"临期 {self.urgent_count}",
            f"有效 {self.valid_count}",
        ]
        if self.not_qualified_count:
            parts.append(f"不合格 {self.not_qualified_count}")
        if self.needs_review_count:
            parts.append(f"待核对 {self.needs_review_count}")
        if self.permanent_count:
            parts.append(f"永久 {self.permanent_count}")
        if self.unrecognized_count:
            parts.append(f"未识别 {self.unrecognized_count}")
        if self.error_count:
            parts.append(f"失败 {self.error_count}")
        text = "，".join(parts)
        return f"已取消 — {text}" if self.cancelled else text

    def scope_text(self) -> str:
        """扫描范围的简短说明，用于结果提示与任务中心。"""
        found = self.total + self.duplicate_skipped
        if self.duplicate_skipped:
            text = f"共找到 {found} 项，去重后扫描 {self.total} 项"
        else:
            text = f"共扫描 {self.total} 项"
        if self.docx_file_count:
            text += (
                f"（其中 Word 文档 {self.docx_file_count} 份，"
                "正文、表格与图片合并判定）"
            )
        return text


def status_label(status: CertStatus) -> str:
    """扫描状态 → 任务中心展示文案。"""
    return status.value
