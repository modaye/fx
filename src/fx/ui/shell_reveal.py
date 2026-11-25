"""在系统文件管理器中显示路径（尽量选中文件）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

# 任务中心明细里的本机路径。前面加前缀，避免和虚拟目录节点 id 混在一起。
LOCAL_OUTPUT_PREFIX = "local:"


def local_output_ref(path: Path | str) -> str:
    """把本机路径记成任务中心可以点开的引用。"""
    return f"{LOCAL_OUTPUT_PREFIX}{path}"


def parse_local_output_ref(value: object) -> Path | None:
    """从任务明细里取出本机路径；不是这种引用时返回 ``None``。"""
    if not isinstance(value, str) or not value.startswith(LOCAL_OUTPUT_PREFIX):
        return None
    text = value[len(LOCAL_OUTPUT_PREFIX) :].strip()
    if not text:
        return None
    return Path(text)


def reveal_file_in_os_file_manager(path: Path) -> None:
    """
    在资源管理器 / Finder / 桌面环境中打开并选中给定文件。

    Windows 使用 ``explorer /select,<路径>``；若文件尚不存在则打开所在文件夹。
    """
    try:
        p = path.expanduser().resolve()
    except OSError:
        p = path.expanduser()
    if sys.platform == "win32":
        if p.exists():
            safe = str(p).replace('"', "")
            subprocess.run(f'explorer /select,"{safe}"', shell=True, check=False)  # noqa: S602
        else:
            folder = p.parent if p.suffix else p
            folder.mkdir(parents=True, exist_ok=True)
            subprocess.run(["explorer", str(folder)], check=False)  # noqa: S603
        return
    if sys.platform == "darwin":
        if p.exists():
            subprocess.Popen(["/usr/bin/open", "-R", str(p)], close_fds=True)  # noqa: S603
        else:
            subprocess.Popen(["/usr/bin/open", str(p.parent)], close_fds=True)  # noqa: S603
        return
    # Linux 等：打开父目录（多数桌面无稳定「选中」API）
    parent = p.parent if p.is_file() else p
    parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(["xdg-open", str(parent)], close_fds=True)  # noqa: S603


__all__ = [
    "LOCAL_OUTPUT_PREFIX",
    "local_output_ref",
    "parse_local_output_ref",
    "reveal_file_in_os_file_manager",
]
