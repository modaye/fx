"""
虚拟文件树图标：包内 SVG 与系统 ``QFileIconProvider`` 组合。

未命中注册表时，仍可按真实扩展名向系统查询图标（贴近资源管理器体验）。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QFileInfo
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFileIconProvider

from fx.domain.vfs_node_extra import DOCX_INTEGRITY_CORRUPT, FX_DOCX_INTEGRITY_KEY
from fx.ui.icons import Icons


class FileIconRegistry:
    """
    为虚拟节点解析 ``QIcon``：文件夹使用统一 SVG；文件按 MIME、扩展名解析，最后回退系统。
    """

    def __init__(self) -> None:
        self._provider = QFileIconProvider()
        self._by_mime: dict[str, QIcon] = {}
        self._by_ext: dict[str, QIcon] = {}
        self._folder_icon: QIcon = Icons.folder()
        # (kind, mime_norm, ext_norm) → QIcon；避免树视图滚动时对 QFileIconProvider 重复查系统图标。
        self._resolved_icons: dict[tuple[str, str, str], QIcon] = {}

    def set_folder_icon(self, icon: QIcon) -> None:
        """覆盖默认文件夹图标（例如主题切换后更换一整套资源）。"""
        self._folder_icon = icon
        self._resolved_icons.clear()

    def generic_file_icon(self) -> QIcon:
        """通用文件图标（注册表未命中且系统无法解析时的最后回退）。"""
        return Icons.file_text()

    def register_mime(self, mime: str, icon: QIcon) -> None:
        """按 MIME 注册图标（大小写不敏感）。"""
        self._by_mime[mime.lower().strip()] = icon
        self._resolved_icons.clear()

    def register_extension(self, extension: str, icon: QIcon) -> None:
        """
        按扩展名注册（``py`` 或 ``.py`` 均可，统一为小写且带点）。
        """
        ext = extension.lower().strip()
        if not ext.startswith("."):
            ext = f".{ext}"
        self._by_ext[ext] = icon
        self._resolved_icons.clear()

    @staticmethod
    def _suffix_from_name(name: str) -> str:
        lower = name.lower().strip()
        dot = lower.rfind(".")
        if dot <= 0 or dot == len(lower) - 1:
            return ""
        return lower[dot:]

    def icon_for_node(
        self,
        *,
        name: str,
        kind: str,
        mime_type: str | None,
        extra: dict[str, Any] | None = None,
        allow_system_icon: bool = True,
    ) -> QIcon:
        """
        ``kind`` 为 ``folder`` / ``file``（与 ``NodeKind`` 值一致）；``extra`` 可含损坏标记等。

        ``allow_system_icon=False`` 时跳过 ``QFileIconProvider``（Windows 上对未注册扩展名极慢），
        目录树应使用内置/注册 SVG + 通用文件图标。
        """
        if kind == "folder":
            return self._folder_icon

        ex = extra or {}
        low = name.lower()
        if (
            ex.get(FX_DOCX_INTEGRITY_KEY) == DOCX_INTEGRITY_CORRUPT
            and (low.endswith(".docx") or low.endswith(".docm"))
        ):
            return Icons.file_docx_damaged()

        mime_norm = mime_type.lower().strip() if mime_type else ""
        suffix = self._suffix_from_name(name)
        cache_key = (kind, mime_norm, suffix)
        cached = self._resolved_icons.get(cache_key)
        if cached is not None and not cached.isNull():
            return cached

        if mime_type:
            hit = self._by_mime.get(mime_norm)
            if hit is not None and not hit.isNull():
                self._resolved_icons[cache_key] = hit
                return hit

        registered = self._by_ext.get(suffix)
        if registered is not None and not registered.isNull():
            self._resolved_icons[cache_key] = registered
            return registered

        if allow_system_icon:
            # 与 OS 关联的类型图标（Windows 上对未注册扩展名可能极慢，树视图应关闭）
            sys_icon = self._provider.icon(QFileInfo(name))
            if not sys_icon.isNull():
                self._resolved_icons[cache_key] = sys_icon
                return sys_icon

        fallback = self.generic_file_icon()
        self._resolved_icons[cache_key] = fallback
        return fallback


def build_default_file_icon_registry() -> FileIconRegistry:
    """
    预置常见类型 SVG；其余扩展名走系统 ``QFileIconProvider``，再回退通用文本图标。
    """
    reg = FileIconRegistry()
    reg.register_extension("docx", Icons.file_docx())
    reg.register_extension("xlsx", Icons.file_xlsx())
    reg.register_extension("pdf", Icons.file_pdf())
    cad_icon = Icons.file_cad()
    reg.register_extension("dwg", cad_icon)
    reg.register_extension("dxf", cad_icon)
    reg.register_extension("txt", Icons.file_text())
    reg.register_extension("md", Icons.file_text())
    reg.register_extension("csv", Icons.data_file())
    reg.register_extension("json", Icons.data_file())
    reg.register_extension("parquet", Icons.data_file())
    map_icon = Icons.data_file()
    reg.register_extension("ovkml", map_icon)
    reg.register_extension("kml", map_icon)
    reg.register_extension("ovobj", map_icon)
    py_icon = Icons.file_python()
    reg.register_extension("py", py_icon)
    reg.register_mime("text/x-python", py_icon)
    return reg


__all__ = ["FileIconRegistry", "build_default_file_icon_registry"]
