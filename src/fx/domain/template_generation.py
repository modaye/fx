"""Word 批量模板生成：与 py-tplx 对齐的列名约定与文件名规则。"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

# 数据中指向 .docx 模板路径或文件名的列（任一路径命中即可）
TEMPLATE_FILE_COLUMNS: tuple[str, ...] = ("模板文件", "模版文件")

# 生成结果的文件名列（可含相对子路径，相对于所选输出根目录）
OUTPUT_FILENAME_COLUMNS: tuple[str, ...] = ("保存文件名", "输出文件名")

# py-tplx constants.OUTPUT_FILENAME_COLUMN：工具栏「可生成」判定仅认此列名（须在可见列中）。
OUTPUT_FILENAME_COLUMN = "保存文件名"

# 若模板表中含占位表格行，可用逗号分隔关键字圈定表格；生成后删除这些表格中「整行单元格均为空白」的行（不再按关键字子串删整行）
TABLE_ROW_KEYWORDS_COLUMN = "需清空行表格所带字符"

# 默认落在数据文件所在目录下的子文件夹名称（与 py-tplx BUCKET_OUTPUTS 一致）
BUCKET_OUTPUTS = "输出"

# 未配置「保存文件名」列时的默认命名规则（tplx 同名）
DEFAULT_OUTPUT_NAME_RULE = "{{行号}}_{{模板名}}"

# 非法文件名字符（Windows / 通用）
ILLEGAL_FILENAME_CHARS = r'[<>:"/\\|?*]'


def pick_template_column(columns: list[str] | tuple[str, ...]) -> str | None:
    """返回数据表中表示模板路径/文件名的列（表头可与常量逐字匹配，忽略首尾空白）。"""
    for name in TEMPLATE_FILE_COLUMNS:
        for c in columns:
            if str(c).strip() == name:
                return str(c)
    return None


def pick_output_filename_column(columns: list[str] | tuple[str, ...]) -> str | None:
    """返回输出 Word 文件名的列；若不存在则批量生成时使用默认命名规则。"""
    for name in OUTPUT_FILENAME_COLUMNS:
        for c in columns:
            if str(c).strip() == name:
                return str(c)
    return None


def sanitize_filename_segment(segment: str) -> str:
    """单段路径分量：去除非法字符。"""
    s = re.sub(ILLEGAL_FILENAME_CHARS, "_", segment.strip())
    return s if s else "_"


def parse_output_relative_path(raw: str) -> tuple[list[str], str]:
    """
    将单元格内容解析为（相对目录段, 文件名）。

    禁止盘符绝对路径；仅支持 POSIX 式相对路径。
    """
    text = str(raw).strip()
    if not text:
        msg = "输出文件名为空"
        raise ValueError(msg)
    t = text.replace("\\", "/").strip("/")
    if len(text) >= 2 and text[0].isalpha() and text[1] == ":":
        msg = "请勿使用本机盘符路径，请填写相对路径或仅文件名"
        raise ValueError(msg)
    parts = [sanitize_filename_segment(p) for p in PurePosixPath(t).parts if p and p not in (".",)]
    if not parts:
        msg = "输出文件名不合法"
        raise ValueError(msg)
    *dirs, fname = parts
    if not fname.lower().endswith(".docx"):
        fname = f"{fname}.docx"
    return list(dirs), fname


def image_column_candidates(columns: list[str] | tuple[str, ...]) -> list[str]:
    """表头含「图片」的列视为图片路径列（与 tplx 常见命名习惯一致）。"""
    return [str(c) for c in columns if "图片" in str(c)]


__all__ = [
    "BUCKET_OUTPUTS",
    "DEFAULT_OUTPUT_NAME_RULE",
    "ILLEGAL_FILENAME_CHARS",
    "OUTPUT_FILENAME_COLUMN",
    "OUTPUT_FILENAME_COLUMNS",
    "TABLE_ROW_KEYWORDS_COLUMN",
    "TEMPLATE_FILE_COLUMNS",
    "image_column_candidates",
    "parse_output_relative_path",
    "pick_output_filename_column",
    "pick_template_column",
    "sanitize_filename_segment",
]
