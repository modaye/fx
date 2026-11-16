"""数据表批量生成：与 py-tplx 对齐的列名约定与文件名规则（Word / Excel 模板共用）。"""

from __future__ import annotations

from pathlib import PurePosixPath

from fx.domain.windows_filename import ILLEGAL_FILENAME_CHARS, sanitize_windows_filename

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

# 批量生成可作为模板的受支持后缀（domain 层独立声明，避免依赖 services 的格式枚举）。
# 与 ``fx.services.template_engine.base.TemplateFormat`` 保持一致，新增格式时两处同步。
WORD_TEMPLATE_SUFFIXES: tuple[str, ...] = (".docx",)
EXCEL_TEMPLATE_SUFFIXES: tuple[str, ...] = (".xlsx",)
_KNOWN_TEMPLATE_SUFFIXES: tuple[str, ...] = WORD_TEMPLATE_SUFFIXES + EXCEL_TEMPLATE_SUFFIXES


def template_cell_suffix(raw: object) -> str | None:
    """
    从「模板文件」单元格原文推断受支持的模板后缀（小写、含点号）。

    只做**文本后缀**判断，不访问工作区：用于按行区分 Word / Excel 模板，
    例如同一张数据表里既有 ``a.docx`` 行也有 ``b.xlsx`` 行时，两个生成按钮各自
    只处理自己那部分行。空值、目录路径与未知后缀一律返回 ``None``。
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    suffix = PurePosixPath(text.replace("\\", "/")).suffix.lower()
    return suffix if suffix in _KNOWN_TEMPLATE_SUFFIXES else None

def pick_template_column(columns: list[str] | tuple[str, ...]) -> str | None:
    """返回数据表中表示模板路径/文件名的列（表头可与常量逐字匹配，忽略首尾空白）。"""
    for name in TEMPLATE_FILE_COLUMNS:
        for c in columns:
            if str(c).strip() == name:
                return str(c)
    return None


def pick_output_filename_column(columns: list[str] | tuple[str, ...]) -> str | None:
    """返回输出文件名的列（Word / Excel 通用）；不存在时批量生成使用默认命名规则。"""
    for name in OUTPUT_FILENAME_COLUMNS:
        for c in columns:
            if str(c).strip() == name:
                return str(c)
    return None


def sanitize_filename_segment(segment: str) -> str:
    """单段路径分量：去掉 Windows 不允许出现在文件名中的字符，并保留扩展名。"""
    return sanitize_windows_filename(segment, fallback="_")


def parse_output_relative_path(
    raw: str,
    suffix: str = ".docx",
) -> tuple[list[str], str]:
    """
    将单元格内容解析为（相对目录段, 文件名）。

    禁止盘符绝对路径；仅支持 POSIX 式相对路径。
    ``suffix`` 为最终输出格式的后缀（默认 Word），未以该后缀结尾时自动补上；
    若已带受支持的模板后缀（例如用户在 `` .xlsx`` 模板里写了 ``报告.xlsx``），则原样保留。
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
    fname = align_output_suffix(fname, suffix)
    return list(dirs), fname


def _normalize_suffix(suffix: str) -> str:
    """把后缀规范成带前导点的小写形式；空值时回退到 Word 后缀。"""
    text = str(suffix or "").strip().lower()
    if not text:
        return ".docx"
    return text if text.startswith(".") else f".{text}"


def align_output_suffix(fname: str, suffix: str) -> str:
    """
    让输出文件名以目标后缀结尾。

    若用户写的后缀是另一种受支持的模板后缀（例如 Excel 模板里写了 ``报告.docx``），
    直接替换成目标后缀，避免产出 ``报告.docx.xlsx`` 这类双后缀文件名。
    """
    wanted = _normalize_suffix(suffix)
    lower = fname.lower()
    if lower.endswith(wanted):
        return fname
    for other in (_normalize_suffix(s) for s in _KNOWN_TEMPLATE_SUFFIXES):
        if other != wanted and lower.endswith(other):
            return f"{fname[: -len(other)]}{wanted}"
    return f"{fname}{wanted}"


def image_column_candidates(columns: list[str] | tuple[str, ...]) -> list[str]:
    """表头含「图片」的列视为图片路径列（与 tplx 常见命名习惯一致）。"""
    return [str(c) for c in columns if "图片" in str(c)]


__all__ = [
    "BUCKET_OUTPUTS",
    "DEFAULT_OUTPUT_NAME_RULE",
    "EXCEL_TEMPLATE_SUFFIXES",
    "ILLEGAL_FILENAME_CHARS",
    "OUTPUT_FILENAME_COLUMN",
    "OUTPUT_FILENAME_COLUMNS",
    "TABLE_ROW_KEYWORDS_COLUMN",
    "TEMPLATE_FILE_COLUMNS",
    "WORD_TEMPLATE_SUFFIXES",
    "image_column_candidates",
    "parse_output_relative_path",
    "pick_output_filename_column",
    "pick_template_column",
    "sanitize_filename_segment",
    "template_cell_suffix",
]
