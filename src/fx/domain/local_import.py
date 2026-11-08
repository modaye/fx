"""本机导入时的文件名规则。"""

from __future__ import annotations


def should_skip_local_import_filename(filename: str) -> bool:
    """
    判断本机导入时是否应跳过该文件名（只看最后一段，不含目录）。

    Microsoft Word/Excel 打开文档时会在同目录生成以 ``~$`` 开头的临时锁文件。
    这类文件没有导入价值，并且经常被独占锁定。
    """
    return filename.startswith("~$")


__all__ = ["should_skip_local_import_filename"]
