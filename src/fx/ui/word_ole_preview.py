"""
Windows 下使用 Qt ActiveX（``QAxWidget``）嵌入 Microsoft Word 以预览 ``.docx``。

实现要点参考 PyQt 社区 ``ViewOffice`` 示例：先挂载 ``Word.Application`` 并隐藏独立窗口，
再通过 ``setControl(文档绝对路径)`` 将 OLE 文档嵌入控件（由本机已安装的 Word 负责排版渲染）。

说明：
    - 仅适用于安装 Microsoft Word 的环境；未安装或 COM 注册异常时调用方应回退到 Mammoth/HTML。
    - ActiveX 须在 GUI 线程创建与操作。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QWidget


def is_windows_word_ole_supported() -> bool:
    """当前进程是否具备尝试 Word OLE 嵌入的前提（Windows + 可导入 QtAxContainer）。"""
    if sys.platform != "win32":
        return False
    try:
        __import__("PySide6.QtAxContainer", fromlist=["QAxWidget"])
    except ImportError:
        return False
    return True


def create_word_application_ax_widget(parent: QWidget | None):
    """
    创建已挂载 ``Word.Application``、且不显示独立 Word 主窗口的 ``QAxWidget``。

    Returns:
        成功则返回控件实例；无法加载 Word ActiveX 则返回 ``None`` 并已清理临时对象。
    """
    from PySide6.QtAxContainer import QAxWidget

    ax = QAxWidget(parent)
    if not ax.setControl("Word.Application"):
        ax.deleteLater()
        return None
    _configure_word_application_ax(ax)
    return ax


def _configure_word_application_ax(ax) -> None:
    """隐藏 Word 应用程序窗口并关闭警报对话框（与常见 Office 嵌入示例一致）。"""
    try:
        ax.dynamicCall("SetVisible(bool)", False)
    except Exception:
        try:
            ax.dynamicCall("SetVisible(bool)", "false")
        except Exception:
            pass
    try:
        ax.setProperty("DisplayAlerts", False)
    except Exception:
        pass


def embed_docx_path(ax, docx_path: Path) -> bool:
    """
    将本地 ``.docx`` 嵌入已初始化的 Word ActiveX 控件。

    顺序与 ``ViewOffice.openOffice`` 一致：``clear`` → ``Word.Application`` → 隐藏 → ``setControl(路径)``。
    ``docx_path`` 须为可读的本机绝对路径（通常为临时副本）。
    """
    path_str = str(docx_path.resolve())
    ax.clear()
    if not ax.setControl("Word.Application"):
        return False
    _configure_word_application_ax(ax)
    return bool(ax.setControl(path_str))


__all__ = [
    "create_word_application_ax_widget",
    "embed_docx_path",
    "is_windows_word_ole_supported",
]
