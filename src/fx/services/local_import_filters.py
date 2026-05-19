"""
本机导入路径过滤。

Microsoft Word/Excel 等在文档处于打开状态时，会在同目录生成以 ``~$`` 开头的
临时锁文件（例如 ``~$报告.docx``）。此类文件无导入价值且常处于独占锁定状态，
导入流程应自动忽略。
"""

from __future__ import annotations


def should_skip_local_import_filename(filename: str) -> bool:
    """
    判断本机导入时是否应跳过该文件名（仅看最终路径段，不含目录）。

    :param filename: 文件或路径的 ``name`` 属性（basename）。
    :return: 若为 Office 类 ``~$`` 锁文件则返回 True。
    """
    return filename.startswith("~$")


__all__ = ["should_skip_local_import_filename"]
