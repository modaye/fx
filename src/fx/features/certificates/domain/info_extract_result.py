"""证件信息提取结果：供任务中心展示的一次「提取证件信息」汇总。

与 :class:`~fx.features.certificates.domain.scan_result.CertScanTaskResult` 刻意保持同一套
``row_details`` + ``row_detail_node_ids`` 契约，任务中心不需要为这个新任务
再加分支。

与有效期扫描的区别只在产物：这里交付的是**按证件类型分文件的信息表**，
每个文件对应一个 :class:`~fx_certscan.info_report.InfoSheetData`。
"""

from __future__ import annotations

from dataclasses import dataclass, field

__all__ = ["CertInfoFile", "CertInfoExtractResult"]


@dataclass(frozen=True, slots=True)
class CertInfoFile:
    """一个已写入工作区的信息表文件。"""

    type_name: str
    """证件类型名（如「建造师证」），用于提示与日志。"""

    file_name: str
    """工作区里的文件名。"""

    node_id: str
    """VFS 节点 id，便于在树中定位或打开。"""

    row_count: int
    """该文件里的数据行数（不含表头与汇总行）。"""

    parent_id: str = ""
    """所在父节点 id；UI 据此增量刷新目录。"""


@dataclass
class CertInfoExtractResult:
    """一次证件信息提取的结果。"""

    folder_display_path: str = ""
    total: int = 0
    """发现的材料总数（图片张数 + Word 文档份数，去重后）。"""

    processed: int = 0
    extracted: int = 0
    """成功抽出至少一个字段的材料数。"""

    empty_count: int = 0
    """OCR 有文字但一个字段都没抽到的材料数，最需要人工核对。"""

    unrecognized_count: int = 0
    """OCR 完全没有文字的材料数。"""

    error_count: int = 0
    duplicate_skipped: int = 0
    cancelled: bool = False

    info_files: list[CertInfoFile] = field(default_factory=list)
    """已生成的信息表文件。同一类型只会有一份（一次提取一份）。"""

    output_container_id: str = ""
    """「证件扫描结果」文件夹的父节点。刷新树时要带上，新建目录才会出现。"""

    output_location: str = ""
    """结果所在位置的说明，用于完成提示。工作区里是文件夹名，本机扫描时是完整路径。"""

    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    """``(序号 0-based, 证件类型, 说明)``：用于任务中心逐条查看。"""

    row_detail_node_ids: list[str | None] = field(default_factory=list)
    """与 ``row_details`` 等长的 VFS 节点 id，供任务中心点击定位。"""

    def add_detail(self, node_id: str | None, type_name: str, message: str) -> None:
        """追加一条明细，保持两个列表等长。"""
        self.row_details.append((len(self.row_details), type_name, message))
        self.row_detail_node_ids.append(node_id)

    @property
    def file_count(self) -> int:
        return len(self.info_files)

    @property
    def bad_count(self) -> int:
        """需要人工核对的数量：没抽到字段、OCR 失败、识别失败。"""
        return self.empty_count + self.unrecognized_count + self.error_count

    def summary_text(self) -> str:
        parts = [
            f"提取 {self.extracted} 份",
            f"生成 {self.file_count} 个类型表",
        ]
        if self.empty_count:
            parts.append(f"未抽到字段 {self.empty_count}")
        if self.unrecognized_count:
            parts.append(f"未识别 {self.unrecognized_count}")
        if self.error_count:
            parts.append(f"失败 {self.error_count}")
        text = "，".join(parts)
        return f"已取消 — {text}" if self.cancelled else text

    def scope_text(self) -> str:
        found = self.total + self.duplicate_skipped
        if self.duplicate_skipped:
            return f"共找到 {found} 项，去重后处理 {self.total} 项"
        return f"共处理 {self.total} 项"

    def file_names(self) -> list[str]:
        """已生成文件名，供完成提示逐行列出。"""
        return [item.file_name for item in self.info_files]
