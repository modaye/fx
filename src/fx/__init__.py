"""FX：PySide6 虚拟文件资源管理（逻辑树 + SQLModel + fsspec 存储）。"""

from __future__ import annotations


def main() -> None:
    """控制台入口：启动 GUI。"""
    from fx.ui.main_window import launch

    launch()
