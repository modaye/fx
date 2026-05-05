"""导入/写入文件时与同级节点同名的处理策略（与批量 Word 输出约定一致）。"""

from __future__ import annotations

from enum import StrEnum


class FileConflictStrategy(StrEnum):
    """
    目标目录已存在同名**文件**或新建文件夹时与同名**文件夹**冲突的处理策略。

    对 ``create_folder_resolving_name_conflict``：若同名项为文件夹，``overwrite`` 返回已有文件夹；
    若为文件且选择 ``overwrite`` 则抛出错误（无法用文件夹覆盖文件）。
    """

    OVERWRITE = "overwrite"
    AUTO_RENAME = "auto_rename"
    SKIP = "skip"


def normalize_file_conflict_strategy(value: str | None) -> str:
    """
    将任意配置值规范为 ``FileConflictStrategy`` 取值之一。

    无法识别时回退为 ``auto_rename``。
    """
    if value is None:
        return str(FileConflictStrategy.AUTO_RENAME)
    s = str(value).strip()
    if s in (FileConflictStrategy.OVERWRITE, FileConflictStrategy.AUTO_RENAME, FileConflictStrategy.SKIP):
        return s
    return str(FileConflictStrategy.AUTO_RENAME)


__all__ = ["FileConflictStrategy", "normalize_file_conflict_strategy"]
