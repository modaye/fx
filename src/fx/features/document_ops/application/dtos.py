"""文档操作稳定 DTO。"""

from __future__ import annotations

from dataclasses import dataclass, field

WORD_COMPARE_LIMITATIONS: tuple[str, ...] = (
    "Word 文字比较只覆盖可见段落与表格单元格；格式、样式、页眉页脚和媒体不在范围内。",
    "导出的标记稿复制左侧原文后写入 w:ins / w:del，对不上的变更会标明未能定位；不是法律 blackline。",
    "嵌入预览按位置标签高亮字形；对不上的变更会标明未能定位，不会在页面上搜索相同文字。",
    "超过 16 MiB 或差异跨页过多时只保留文字结果，或只画出部分页面。分页不是 Microsoft Word。",
)

_STATUS_LABELS = {
    "added": "新增",
    "removed": "删除",
    "changed": "修改",
}


class WordCompareUnavailableError(RuntimeError):
    """未安装或无法加载 ``fx_word_diff`` 扩展。"""


@dataclass(frozen=True, slots=True)
class WordChangeItem:
    """一处正文差异。"""

    location: str
    status: str
    before: str | None
    after: str | None

    @property
    def status_label(self) -> str:
        """中文状态名。"""
        return _STATUS_LABELS.get(self.status, self.status)


@dataclass(frozen=True, slots=True)
class WordCompareResult:
    """两份文档的正文比较结果。"""

    identical: bool
    summary: str
    added: int
    removed: int
    changed: int
    changes: tuple[WordChangeItem, ...]
    limitations: tuple[str, ...] = WORD_COMPARE_LIMITATIONS

    @property
    def total(self) -> int:
        """差异条数。"""
        return self.added + self.removed + self.changed


@dataclass(frozen=True, slots=True)
class WordPreviewPage:
    """一页已光栅化的预览。``side`` 为 ``left`` 或 ``right``。"""

    side: str
    page: int
    width: int
    height: int
    png: bytes


@dataclass(frozen=True, slots=True)
class WordPreviewBox:
    """一处高亮，坐标单位是预览图像像素。"""

    change_index: int
    side: str
    page: int
    x: float
    y: float
    w: float
    h: float
    kind: str


@dataclass(frozen=True, slots=True)
class WordPreview:
    """嵌入预览：差异页图像、高亮框和未能定位说明。"""

    pages: tuple[WordPreviewPage, ...]
    boxes: tuple[WordPreviewBox, ...]
    notes: tuple[str, ...]


@dataclass(slots=True)
class DocxIntegrityTaskResult:
    """
    文件夹 Word 校验任务结果，供任务中心展示逐文件状态。

    ``row_details``：仅含异常文件；每项为 ``(序号 0-based, 状态, 工作区内完整虚拟路径)``。
    ``row_detail_node_ids``：与 ``row_details`` 等长的 VFS 节点 id（供在树中定位）。
    """

    folder_display_path: str
    total: int
    processed: int
    ok_count: int
    bad_count: int
    cancelled: bool = False
    row_details: list[tuple[int, str, str]] = field(default_factory=list)
    row_detail_node_ids: list[str | None] = field(default_factory=list)
