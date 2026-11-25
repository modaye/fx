"""虚拟文件字节落盘与使用系统默认程序打开（与平台 Shell 关联一致）。"""

from __future__ import annotations

import os
import platform
import tempfile
import uuid
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

from fx.domain.windows_filename import safe_filename_suffix, sanitize_windows_filename


def write_temp_copy(suggested_name: str, data: bytes, *, prefix: str = "fx_open_") -> Path:
    """
    将字节写入带原始扩展名的临时文件，便于系统按类型关联。

    临时文件名只保留扩展名。显示名里的 ``*`` 等字符不会进入临时路径。
    调用方负责在适当时机删除文件（例如预览 Tab 关闭时）。
    """
    suffix = safe_filename_suffix(suggested_name)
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


def unique_disk_path(out_dir: Path, filename: str) -> Path:
    """
    在目录下生成不与已存在文件冲突、且可在 Windows 上创建的目标路径。

    先规范文件名，再依次尝试 ``名称 (2)``、``名称 (3)``……；一万次仍冲突时退回随机后缀。
    """
    cleaned = sanitize_windows_filename(filename, fallback="未命名")
    p = out_dir / cleaned
    if not p.exists():
        return p
    stem = Path(cleaned).stem
    suf = Path(cleaned).suffix
    for i in range(2, 10_000):
        cand = out_dir / f"{stem} ({i}){suf}"
        if not cand.exists():
            return cand
    return out_dir / f"{stem}_{uuid.uuid4().hex[:8]}{suf}"


__all__ = ["open_local_default", "unique_disk_path", "write_temp_copy"]
