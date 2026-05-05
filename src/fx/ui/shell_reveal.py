"""在系统文件管理器中显示路径（尽量选中文件）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def reveal_file_in_os_file_manager(path: Path) -> None:
    """
    在资源管理器 / Finder / 桌面环境中打开并选中给定文件。

    Windows 使用 ``explorer /select,<路径>``；若文件尚不存在则打开所在文件夹。
    """
    p = path.expanduser().resolve()
    if sys.platform == "win32":
        if p.is_file():
            safe = str(p).replace('"', "")
            subprocess.run(f'explorer /select,"{safe}"', shell=True, check=False)  # noqa: S602
        else:
            folder = p.parent if p.suffix else p
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.run(["explorer", str(folder)], check=False)  # noqa: S603
        return
    if sys.platform == "darwin":
        if p.is_file():
            subprocess.Popen(["/usr/bin/open", "-R", str(p)], close_fds=True)  # noqa: S603
        else:
            subprocess.Popen(["/usr/bin/open", str(p.parent)], close_fds=True)  # noqa: S603
        return
    # Linux 等：打开父目录（多数桌面无稳定「选中」API）
    parent = p.parent if p.is_file() else p
    parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(["xdg-open", str(parent)], close_fds=True)  # noqa: S603


__all__ = ["reveal_file_in_os_file_manager"]
