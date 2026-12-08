"""VFS 节点在表格里的展示文本：大小、类型标签与本地时间。

这些格式化规则由目录浏览与工作空间筛选两处表格共用，放在与 Qt 无关的独立模块里，
避免子模块反向私有导入父模块。
"""

from __future__ import annotations

from datetime import timezone

from fx.domain.dtos import NodeDTO


def human_size(n: int | None) -> str:
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def type_label(node: NodeDTO) -> str:
    if node.is_folder:
        return "文件夹"
    name = node.name.lower()
    mapping = {
        ".pdf": "PDF",
        ".ovkml": "奥维地图",
        ".kml": "奥维地图",
        ".ovobj": "奥维对象",
        ".docx": "Word 文档",
        ".xlsx": "Excel",
        ".dwg": "CAD 图纸",
        ".dxf": "CAD 图纸",
        ".txt": "文本",
        ".md": "Markdown",
        ".py": "Python",
        ".json": "JSON",
        ".csv": "CSV",
    }
    for ext, label in mapping.items():
        if name.endswith(ext):
            return label
    if "." in name:
        return f"{name[name.rindex('.') + 1 :].upper()} 文件"
    return "文件"


def format_local_datetime(dt) -> str:  # noqa: ANN001
    """将数据库 UTC 时间显示为系统本地时间。"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


__all__ = ["format_local_datetime", "human_size", "type_label"]
