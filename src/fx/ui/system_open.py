"""虚拟文件字节落盘与使用系统默认程序打开（与平台 Shell 关联一致）。"""

from __future__ import annotations

import os
import platform
import tempfile
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices


def write_temp_copy(suggested_name: str, data: bytes, *, prefix: str = "fx_open_") -> Path:
    """
    将字节写入带原始扩展名的临时文件，便于系统按类型关联。

    调用方负责在适当时机删除文件（例如预览 Tab 关闭时）。
    """
    suffix = Path(suggested_name).suffix
    fd, path_str = tempfile.mkstemp(prefix=prefix, suffix=suffix)
    os.close(fd)
    path = Path(path_str)
    path.write_bytes(data)
    return path


def open_local_default(path: str | Path) -> None:
    """
    使用操作系统默认关联打开本地路径。

    Windows：``os.startfile``；其余：``QDesktopServices.openUrl``。
    """
    resolved = Path(path).resolve()
    if platform.system() == "Windows":
        os.startfile(str(resolved))
        return
    url = QUrl.fromLocalFile(str(resolved))
    if not QDesktopServices.openUrl(url):
        msg = "无法使用系统默认程序打开该文件"
        raise OSError(msg)


__all__ = ["open_local_default", "write_temp_copy"]
