"""Word 正文比较与嵌入渲染预览。

文字比较只覆盖可见段落 / 表格单元格。渲染预览由 ``fx_word_diff.preview_docx``
用 rdocx 在进程内排版，按原文位置高亮，不启动外部程序，也不在页面上搜索文字。
标记稿复制左侧原文后写入 ``w:ins`` / ``w:del``，不是法律 blackline。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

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


def ensure_word_diff_available() -> None:
    """确认扩展可导入；失败时抛出带安装提示的异常。"""
    try:
        import fx_word_diff  # noqa: F401
    except ImportError as exc:
        raise WordCompareUnavailableError(
            "未安装 fx-word-diff。请确认 thirdparty/ 中有预编译 wheel，"
            "然后执行：uv sync --reinstall-package fx-word-diff"
        ) from exc


def compare_docx_paths(left: Path, right: Path) -> WordCompareResult:
    """比较两份本机 ``.docx`` / ``.docm`` 的可见文字。

    Args:
        left: 原文（第一份）。
        right: 改稿（第二份）。

    Returns:
        结构化比较结果。

    Raises:
        WordCompareUnavailableError: 扩展未安装。
        OSError / RuntimeError: 文件无法读取或引擎报错。
    """
    ensure_word_diff_available()
    import fx_word_diff

    report = fx_word_diff.compare_docx(str(left), str(right))
    changes = tuple(
        WordChangeItem(
            location=item.location,
            status=item.status,
            before=item.before,
            after=item.after,
        )
        for item in report.changes
    )
    return WordCompareResult(
        identical=bool(report.identical),
        summary=str(report.summary),
        added=int(report.added),
        removed=int(report.removed),
        changed=int(report.changed),
        changes=changes,
    )


def export_marked_docx(left: Path, right: Path, output: Path) -> int:
    """以左侧原文为底写出带修订标记的新 DOCX。

    Returns:
        未能绑定到原文位置的条数。
    """
    ensure_word_diff_available()
    import fx_word_diff

    output.parent.mkdir(parents=True, exist_ok=True)
    return int(fx_word_diff.export_marked_docx(str(left), str(right), str(output)))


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


def build_embedded_preview(left: Path, right: Path) -> WordPreview:
    """在进程内排版并光栅化含差异的页面。

    Raises:
        WordCompareUnavailableError: 扩展未安装。
        RuntimeError: 排版失败。
    """
    ensure_word_diff_available()
    import fx_word_diff

    preview = fx_word_diff.preview_docx(str(left), str(right))
    pages = tuple(
        WordPreviewPage(
            side=str(page.side),
            page=int(page.page),
            width=int(page.width),
            height=int(page.height),
            png=bytes(page.png),
        )
        for page in preview.pages
    )
    boxes = tuple(
        WordPreviewBox(
            change_index=int(box.change_index),
            side=str(box.side),
            page=int(box.page),
            x=float(box.x),
            y=float(box.y),
            w=float(box.w),
            h=float(box.h),
            kind=str(box.kind),
        )
        for box in preview.boxes
    )
    notes = tuple(str(note) for note in preview.notes)
    return WordPreview(pages=pages, boxes=boxes, notes=notes)


def format_change_list(result: WordCompareResult) -> str:
    """把比较结果格式化成可读纯文本，便于复制与导出。"""
    lines = [result.summary, ""]
    if result.identical:
        lines.append("未发现可见文字差异。")
        return "\n".join(lines)
    for index, item in enumerate(result.changes, start=1):
        lines.append(f"{index}. [{item.status_label}] {item.location}")
        if item.before:
            lines.append(f"   之前：{item.before}")
        if item.after:
            lines.append(f"   之后：{item.after}")
        lines.append("")
    lines.append("能力边界：")
    for note in result.limitations:
        lines.append(f"- {note}")
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "WORD_COMPARE_LIMITATIONS",
    "WordChangeItem",
    "WordCompareResult",
    "WordCompareUnavailableError",
    "WordPreview",
    "WordPreviewBox",
    "WordPreviewPage",
    "build_embedded_preview",
    "compare_docx_paths",
    "ensure_word_diff_available",
    "export_marked_docx",
    "format_change_list",
]
