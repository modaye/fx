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


@dataclass(slots=True)
class TemplateMarkerValidationResult:
    """
    模板标记校验任务结果，供任务中心展示。

    ``row_details``：每项为 ``(数据表行号 0-based, 状态, 说明)``。
    """

    data_source_name: str
    total: int
    processed: int
    ok_count: int
    bad_count: int
    cancelled: bool = False
    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    errors: list[tuple[int, str]] = field(default_factory=list)

    def summary_text(self) -> str:
        """一行摘要，供状态栏 / 对话框标题区使用。"""
        text = f"通过 {self.ok_count}，不匹配或失败 {self.bad_count}"
        if self.cancelled:
            return f"已取消 — {text}"
        return text

    def format_report(self) -> str:
        """
        生成便于阅读与复制的多行报告。

        每行结果单独成块，缺失占位符已在说明内分行列出。
        """
        lines: list[str] = [
            self.summary_text(),
            f"数据源：{self.data_source_name or '—'}",
            f"已处理：{self.processed}/{self.total}",
            "",
        ]
        if not self.row_details:
            lines.append("（无逐行结果）")
            return "\n".join(lines).rstrip() + "\n"

        if self.errors:
            lines.append("—— 问题明细 ——")
            for row_index, err in self.errors:
                lines.append("")
                lines.append(f"【数据行 {row_index + 1}】")
                lines.append(err)
            lines.append("")

        lines.append("—— 全部逐行结果 ——")
        for row_index, status, detail in self.row_details:
            lines.append("")
            lines.append(f"【数据行 {row_index + 1}】{status}")
            lines.append(detail)
        return "\n".join(lines).rstrip() + "\n"
