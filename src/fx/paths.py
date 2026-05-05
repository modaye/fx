"""应用数据目录解析。"""

from __future__ import annotations

from pathlib import Path


def get_app_data_dir() -> Path:
    """
    返回应用数据根目录：当前进程工作目录下的 ``.fx`` 文件夹。

    与工作空间所在磁盘无关；在何处启动程序，数据即落在该目录下的 ``.fx``。
    """
    return Path.cwd().resolve() / ".fx"
