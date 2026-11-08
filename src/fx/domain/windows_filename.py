"""Windows 文件名约束。

工作区里的显示名存在目录记录中，不经过本机文件系统，因此可以先出现
``* ? " < > |`` 以及 ``\\ / :``。这些字符一旦被原样交给保存对话框或临时
PDF 路径，Windows 会拒绝创建文件，转换也会中断。

本模块是唯一的判定与替换入口：

- 用户新建、重命名时用 :func:`windows_filename_problem` 说明原因并拒绝保存。
- 另存为、转 PDF、文件夹导出用 :func:`sanitize_windows_filename` 得到可落盘的名字，
  已有的不合规显示名因此仍能导出。
"""

from __future__ import annotations

import re
from pathlib import PurePath, PureWindowsPath

# 与 Windows 文件名禁止字符一致；控制字符另在下方单独处理。
ILLEGAL_FILENAME_CHARS = r'[<>:"/\\|?*]'

_ILLEGAL_RE = re.compile(ILLEGAL_FILENAME_CHARS)
_CONTROL_RE = re.compile(r"[\x00-\x1f]")
_MAX_COMPONENT_LENGTH = 255
_FORBIDDEN_DISPLAY = '\\ / : * ? " < > |'

_RESERVED_STEMS = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def windows_filename_problem(name: str) -> str | None:
    """
    判断 ``name`` 能否作为 Windows 文件或文件夹名。

    能则返回 ``None``。不能则返回可直接展示给用户的说明。
    """
    text = (name or "").strip()
    if not text or text in {".", ".."}:
        return "请填写文件名。"
    illegal = _unique_chars(_ILLEGAL_RE.findall(text))
    if illegal or _CONTROL_RE.search(text):
        shown = " ".join(illegal) if illegal else "控制字符"
        return (
            f"文件名不能包含这些字符：{_FORBIDDEN_DISPLAY}。\n"
            f"当前名称中有：{shown}"
        )
    if text.endswith((" ", ".")):
        return "文件名不能以空格或英文句点结尾。"
    stem, _suffix = _split_stem_and_suffix(text)
    reserved = _reserved_head(stem)
    if reserved:
        return f"文件名不能使用 Windows 保留名称：{reserved}"
    if len(text) > _MAX_COMPONENT_LENGTH:
        return f"文件名不能超过 {_MAX_COMPONENT_LENGTH} 个字符。"
    return None


def sanitize_windows_filename(name: str, *, fallback: str = "_") -> str:
    """
    得到可在 Windows 上创建的单个路径分量。

    非法字符换成下划线，去掉末尾空格和句点，避开保留设备名，并保留原扩展名。
    结果为空时使用 ``fallback``（``fallback`` 本身也会再走一遍同样的规则）。
    """
    cleaned = _sanitize_once(name)
    if cleaned:
        return cleaned
    fallback_cleaned = _sanitize_once(fallback)
    return fallback_cleaned or "_"


def sanitize_windows_relative_path(relative: PurePath | str) -> PurePath:
    """把相对路径的每一段换成可写入 Windows 的名称，不引入盘符或上级目录。"""
    parts = [sanitize_windows_filename(part, fallback="_") for part in PureWindowsPath(relative).parts]
    parts = [part for part in parts if part not in {"", ".", ".."}]
    if not parts:
        return PureWindowsPath("_")
    return PureWindowsPath(*parts)


def safe_filename_suffix(suggested_name: str) -> str:
    """
    从建议名中取出可传给 ``tempfile.mkstemp(suffix=...)`` 的扩展名。

    只保留扩展名，避免把 ``*说明.docx`` 的星号写进临时路径。
    扩展名本身含非法字符时替换为下划线；没有扩展名时返回空字符串。
    """
    suffix = PureWindowsPath(suggested_name or "").suffix
    if not suffix or suffix == ".":
        return ""
    body = sanitize_windows_filename(suffix[1:], fallback="bin")
    if body.startswith("."):
        body = body[1:] or "bin"
    return "." + body


def _sanitize_once(name: str) -> str:
    raw = (name or "").strip()
    if not raw or raw in {".", ".."}:
        return ""
    stem, suffix = _split_stem_and_suffix(raw)
    stem = _ILLEGAL_RE.sub("_", stem)
    stem = _CONTROL_RE.sub("_", stem).rstrip(".")
    if not suffix:
        stem = stem.rstrip(" ")
    if not stem or stem in {".", ".."}:
        return ""
    stem = _escape_reserved(stem)
    return _fit_component(stem, suffix)


def _split_stem_and_suffix(name: str) -> tuple[str, str]:
    """拆出最后一段扩展名。``.gitignore`` 这类隐藏名不拆扩展名。"""
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    if "." not in name[1:]:
        return name, ""
    stem, ext = name.rsplit(".", 1)
    if not ext or _ILLEGAL_RE.search(ext) or _CONTROL_RE.search(ext):
        return name, ""
    return stem, "." + ext


def _reserved_head(stem: str) -> str | None:
    """Windows 按第一个句点之前的部分识别 CON、COM1 等设备名。"""
    head = stem.split(".", 1)[0]
    if head.upper() in _RESERVED_STEMS:
        return head
    return None


def _escape_reserved(stem: str) -> str:
    head, sep, rest = stem.partition(".")
    if head.upper() in _RESERVED_STEMS:
        head = f"{head}_"
    return head + sep + rest


def _fit_component(stem: str, suffix: str) -> str:
    room = _MAX_COMPONENT_LENGTH - len(suffix)
    if room < 1:
        return suffix[:_MAX_COMPONENT_LENGTH] or "_"
    if len(stem) > room:
        stem = stem[:room].rstrip(" .") or "_"
    result = stem + suffix
    return result.rstrip(" .") or "_"


def _unique_chars(chars: list[str]) -> list[str]:
    seen: list[str] = []
    for char in chars:
        if char not in seen:
            seen.append(char)
    return seen


__all__ = [
    "ILLEGAL_FILENAME_CHARS",
    "safe_filename_suffix",
    "sanitize_windows_filename",
    "sanitize_windows_relative_path",
    "windows_filename_problem",
]
