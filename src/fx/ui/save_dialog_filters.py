"""为系统「另存为」对话框构造按扩展名区分的文件类型过滤器。"""

from __future__ import annotations

from pathlib import PurePath


def build_qfile_save_filters(filename: str) -> str:
    """
    返回供 :meth:`PySide6.QtWidgets.QFileDialog.getSaveFileName` 使用的 ``filter`` 字符串。

    使用 ``;;`` 分隔多个类型；第一项与 ``filename`` 的扩展名对应，末项为「所有文件」。
    """
    name = PurePath(str(filename).strip() or "file").name
    ext = PurePath(name).suffix.lower()
    parts: list[str] = []

    known: dict[str, tuple[str, str]] = {
        ".docx": ("Word 文档", "*.docx"),
        ".doc": ("Word 97-2003 文档", "*.doc"),
        ".xlsx": ("Excel 工作簿", "*.xlsx"),
        ".xls": ("Excel 97-2003 工作簿", "*.xls"),
        ".pdf": ("PDF", "*.pdf"),
        ".csv": ("逗号分隔值", "*.csv"),
        ".tsv": ("制表符分隔值", "*.tsv"),
        ".txt": ("文本文件", "*.txt"),
        ".md": ("Markdown", "*.md"),
        ".json": ("JSON", "*.json"),
        ".py": ("Python 源文件", "*.py"),
        ".html": ("HTML", "*.html"),
        ".htm": ("HTML", "*.htm"),
        ".xml": ("XML", "*.xml"),
        ".png": ("PNG 图像", "*.png"),
        ".jpg": ("JPEG 图像", "*.jpg"),
        ".jpeg": ("JPEG 图像", "*.jpeg"),
        ".gif": ("GIF 图像", "*.gif"),
        ".webp": ("WebP 图像", "*.webp"),
        ".parquet": ("Parquet", "*.parquet"),
        ".zip": ("ZIP 压缩文件", "*.zip"),
    }

    if ext in known:
        label, pat = known[ext]
        parts.append(f"{label} ({pat})")
    elif ext and len(ext) > 1:
        short = ext[1:].upper()
        parts.append(f"{short} 文件 (*{ext})")

    parts.append("所有文件 (*.*)")
    return ";;".join(parts)


__all__ = ["build_qfile_save_filters"]
