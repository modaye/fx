"""证件类型档案的 Excel 读写。

「提取证件信息」的类型和列本来就是两张表。用工作簿承载它们，
用户可以在 Excel 里改列名、字段和关键词，不必手改 JSON。

两张表按表头认列，列顺序可以调，未知列忽略。字段列接受
「显示名（字段键）」、单独的字段键或显示名。坏行记入问题清单，
不让整本工作簿失败。

本模块只做数据转换，不依赖界面，也不决定文件放在哪里。
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from fx_certscan.cert_profile import CertColumn, CertProfile, ProfileSet
from fx_certscan.fields import FIELD_REGISTRY, field_label
from fx_certscan.sheet_style import LEFT_ALIGN, write_header_row

__all__ = [
    "COLUMN_HEADERS",
    "COLUMN_SHEET_TITLE",
    "PROFILE_HEADERS",
    "PROFILE_SHEET_TITLE",
    "ProfileExcelError",
    "ProfileImportResult",
    "profile_set_from_bytes",
    "profile_set_to_bytes",
    "read_profile_set",
    "write_profile_set",
]

PROFILE_SHEET_TITLE = "类型"
"""类型档案所在工作表名。"""

COLUMN_SHEET_TITLE = "列"
"""列定义所在工作表名。"""

PROFILE_HEADERS: tuple[str, ...] = ("类型键", "类型名", "匹配关键词", "启用", "兜底")
COLUMN_HEADERS: tuple[str, ...] = ("类型键", "列名", "字段", "列宽")

_FIELD_SHEET_TITLE = "字段选项"
"""下拉选项所在的隐藏表，避免把长列表写进单元格校验公式。"""

_YES_NO = ("是", "否")
_DROPDOWN_ROWS = 300
_FIELD_TOKEN_RE = re.compile(r"[（(]\s*([A-Za-z_][A-Za-z0-9_]*)\s*[）)]\s*$")
_KEYWORD_SPLIT_RE = re.compile(r"[、,，|]")


class ProfileExcelError(RuntimeError):
    """工作簿无法读取，或两张表都找不到可用表头。"""


@dataclass(frozen=True)
class ProfileImportResult:
    """一次导入的结果：档案集合，以及给人看的问题清单。"""

    profile_set: ProfileSet
    issues: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """是否没有任何需要提示的情况。"""
        return not self.issues


@dataclass
class _Draft:
    """读表过程中的可变类型，收齐列之后再冻成 :class:`CertProfile`。"""

    key: str
    name: str
    keywords: tuple[str, ...] = ()
    enabled: bool = True
    is_generic: bool = False
    columns: list[CertColumn] = field(default_factory=list)


def write_profile_set(profile_set: ProfileSet, path: str | Path) -> None:
    """把档案写成 ``.xlsx``。"""
    Path(path).write_bytes(profile_set_to_bytes(profile_set))


def profile_set_to_bytes(profile_set: ProfileSet) -> bytes:
    """把档案序列化成工作簿字节。"""
    workbook = Workbook()
    type_sheet = workbook.active
    type_sheet.title = PROFILE_SHEET_TITLE
    _write_type_sheet(type_sheet, profile_set)
    column_sheet = workbook.create_sheet(COLUMN_SHEET_TITLE)
    _write_column_sheet(column_sheet, profile_set)
    _write_field_choices(workbook, column_sheet)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def read_profile_set(path: str | Path) -> ProfileImportResult:
    """从磁盘上的 ``.xlsx`` 读档案。"""
    target = Path(path)
    try:
        payload = target.read_bytes()
    except OSError as exc:
        raise ProfileExcelError(f"无法读取文件：{exc}") from exc
    return profile_set_from_bytes(payload)


def profile_set_from_bytes(payload: bytes) -> ProfileImportResult:
    """
    从 Excel 字节还原档案。

    Raises:
        ProfileExcelError: 不是可读工作簿，或类型表、列表都没有表头。
    """
    try:
        workbook = load_workbook(io.BytesIO(payload), data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 的异常类型不统一
        raise ProfileExcelError(f"无法读取 Excel：{exc}") from exc

    issues: list[str] = []
    type_sheet = _sheet_with_headers(workbook, PROFILE_SHEET_TITLE, PROFILE_HEADERS, ("类型名", "类型键"))
    column_sheet = _sheet_with_headers(workbook, COLUMN_SHEET_TITLE, COLUMN_HEADERS, ("字段", "字段键"))
    if type_sheet is None and column_sheet is None:
        raise ProfileExcelError(
            "没有找到「类型」或「列」表头。请先用「导出…」生成模板后再修改。"
        )

    drafts = _read_types(type_sheet, issues) if type_sheet is not None else []
    _read_columns(column_sheet, drafts, issues)
    profiles = [
        CertProfile(
            key=draft.key,
            name=draft.name,
            columns=tuple(draft.columns),
            keywords=draft.keywords,
            enabled=draft.enabled,
            is_generic=draft.is_generic,
        )
        for draft in drafts
    ]
    return ProfileImportResult(profile_set=ProfileSet(profiles=profiles), issues=tuple(issues))


def _write_type_sheet(sheet: Worksheet, profile_set: ProfileSet) -> None:
    """类型表：一行一个证件类型，顺序即匹配优先级。"""
    write_header_row(sheet, PROFILE_HEADERS, (18, 18, 42, 10, 10))
    for row, profile in enumerate(profile_set.profiles, start=2):
        values = (
            profile.key,
            profile.name,
            "、".join(profile.keywords),
            "是" if profile.enabled else "否",
            "是" if profile.is_generic else "否",
        )
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row, column=column, value=value)
            cell.alignment = LEFT_ALIGN
    _add_yes_no(sheet, _column_letter(PROFILE_HEADERS, "启用"))
    _add_yes_no(sheet, _column_letter(PROFILE_HEADERS, "兜底"))


def _write_column_sheet(sheet: Worksheet, profile_set: ProfileSet) -> None:
    """列表：一行一列，用类型键挂回类型表。"""
    write_header_row(sheet, COLUMN_HEADERS, (18, 28, 24, 10))
    row = 2
    for profile in profile_set.profiles:
        for column in profile.columns:
            values = (profile.key, column.header, _field_cell(column.field_key), column.width)
            for index, value in enumerate(values, start=1):
                cell = sheet.cell(row=row, column=index, value=value)
                cell.alignment = LEFT_ALIGN
            row += 1


def _write_field_choices(workbook: Workbook, column_sheet: Worksheet) -> None:
    """把可选字段写到隐藏表，并给「字段」列加下拉。"""
    sheet = workbook.create_sheet(_FIELD_SHEET_TITLE)
    choices = [_field_cell(key) for key in FIELD_REGISTRY]
    for row, choice in enumerate(choices, start=1):
        sheet.cell(row=row, column=1, value=choice)
    sheet.sheet_state = "hidden"
    if not choices:
        return
    letter = _column_letter(COLUMN_HEADERS, "字段")
    validation = DataValidation(
        type="list",
        formula1=f"'{_FIELD_SHEET_TITLE}'!$A$1:$A${len(choices)}",
        allow_blank=False,
    )
    validation.error = "请从列表里选择字段"
    validation.errorTitle = "字段"
    column_sheet.add_data_validation(validation)
    validation.add(f"{letter}2:{letter}{_DROPDOWN_ROWS}")


def _field_cell(field_key: str) -> str:
    """导出单元格：有注册名时写成「姓名（name）」，否则只写键。"""
    spec = FIELD_REGISTRY.get(field_key)
    if spec is None:
        return field_key
    return f"{spec.label}（{field_key}）"


def _add_yes_no(sheet: Worksheet, letter: str) -> None:
    validation = DataValidation(
        type="list",
        formula1='"是,否"',
        allow_blank=True,
    )
    sheet.add_data_validation(validation)
    validation.add(f"{letter}2:{letter}{_DROPDOWN_ROWS}")


def _column_letter(headers: tuple[str, ...], header: str) -> str:
    return get_column_letter(headers.index(header) + 1)


def _sheet_with_headers(
    workbook: Workbook,
    title: str,
    headers: tuple[str, ...],
    required: tuple[str, ...],
) -> Worksheet | None:
    """按表名优先，表名被改过时再按表头找。"""
    if title in workbook.sheetnames and _find_header_row(workbook[title], headers, required):
        return workbook[title]
    for sheet in workbook.worksheets:
        if sheet.title == _FIELD_SHEET_TITLE:
            continue
        if _find_header_row(sheet, headers, required):
            return sheet
    return None


def _find_header_row(
    sheet: Worksheet,
    headers: tuple[str, ...],
    required: tuple[str, ...],
) -> int | None:
    """前 10 行里，命中任一必需列且至少两列表头吻合的那一行。"""
    wanted = set(headers) | {"字段键"}
    needed = set(required)
    for row in range(1, min(sheet.max_row or 1, 10) + 1):
        texts = {
            _text(sheet.cell(row=row, column=col).value)
            for col in range(1, (sheet.max_column or 1) + 1)
        }
        texts.discard("")
        if texts & needed and len(texts & wanted) >= 2:
            return row
    return None


def _header_map(sheet: Worksheet, header_row: int, headers: tuple[str, ...]) -> dict[str, int]:
    """表头文字到列号。``字段键`` 与 ``字段`` 是同一列。"""
    aliases = {"字段键": "字段"}
    known = set(headers)
    found: dict[str, int] = {}
    for col in range(1, (sheet.max_column or 1) + 1):
        raw = _text(sheet.cell(row=header_row, column=col).value)
        header = aliases.get(raw, raw)
        if header in known and header not in found:
            found[header] = col
    return found


def _read_types(sheet: Worksheet, issues: list[str]) -> list[_Draft]:
    header_row = _find_header_row(sheet, PROFILE_HEADERS, ("类型名", "类型键"))
    if header_row is None:
        return []
    columns = _header_map(sheet, header_row, PROFILE_HEADERS)
    drafts: list[_Draft] = []
    seen: dict[str, _Draft] = {}
    for row in range(header_row + 1, (sheet.max_row or header_row) + 1):
        key = _cell(sheet, row, columns.get("类型键"))
        name = _cell(sheet, row, columns.get("类型名"))
        if not key and not name:
            continue
        key = key or _key_from_name(name, len(drafts) + 1)
        name = name or key
        if key in seen:
            issues.append(f"类型键「{key}」重复，只保留第一次出现的类型。")
            continue
        draft = _Draft(
            key=key,
            name=name,
            keywords=_keywords(_cell(sheet, row, columns.get("匹配关键词"))),
            enabled=_yes_no(_cell(sheet, row, columns.get("启用")), default=True),
            is_generic=_yes_no(_cell(sheet, row, columns.get("兜底")), default=False),
        )
        drafts.append(draft)
        seen[key] = draft
    generics = [item for item in drafts if item.is_generic]
    for extra in generics[1:]:
        extra.is_generic = False
        issues.append(f"「{extra.name}」也标成了兜底，已改回普通类型。")
    return drafts


def _read_columns(sheet: Worksheet | None, drafts: list[_Draft], issues: list[str]) -> None:
    if sheet is None:
        issues.append("没有「列」表，导入的类型都没有列。")
        return
    header_row = _find_header_row(sheet, COLUMN_HEADERS, ("字段", "字段键"))
    if header_row is None:
        issues.append("「列」表没有表头，列定义被跳过。")
        return
    columns = _header_map(sheet, header_row, COLUMN_HEADERS)
    by_key = {draft.key: draft for draft in drafts}
    for row in range(header_row + 1, (sheet.max_row or header_row) + 1):
        key = _cell(sheet, row, columns.get("类型键"))
        raw_field = _cell(sheet, row, columns.get("字段"))
        header = _cell(sheet, row, columns.get("列名"))
        if not key and not raw_field and not header:
            continue
        if not key:
            issues.append(f"列表第 {row} 行没有类型键，已跳过。")
            continue
        field_key = _parse_field_key(raw_field)
        if field_key is None:
            issues.append(f"列表第 {row} 行的字段「{raw_field or '（空）'}」无法识别，已跳过。")
            continue
        draft = by_key.get(key)
        if draft is None:
            draft = _Draft(key=key, name=key)
            drafts.append(draft)
            by_key[key] = draft
            issues.append(f"类型键「{key}」只出现在列表，已按普通类型补上。")
        draft.columns.append(
            CertColumn(
                header=header or field_label(field_key),
                field_key=field_key,
                width=max(6, min(120, _as_int(_raw(sheet, row, columns.get("列宽")), 18))),
            )
        )


def _parse_field_key(value: str) -> str | None:
    """从「姓名（name）」、字段键或显示名还原字段键。认不出时返回 ``None``。"""
    text = value.strip()
    if not text:
        return None
    match = _FIELD_TOKEN_RE.search(text)
    if match and match.group(1) in FIELD_REGISTRY:
        return match.group(1)
    if text in FIELD_REGISTRY:
        return text
    labels = [key for key, spec in FIELD_REGISTRY.items() if spec.label == text]
    if len(labels) == 1:
        return labels[0]
    return None


def _keywords(value: str) -> tuple[str, ...]:
    parts = [part.strip() for part in _KEYWORD_SPLIT_RE.split(value) if part.strip()]
    seen: dict[str, None] = {}
    for part in parts:
        seen.setdefault(part, None)
    return tuple(seen)


def _yes_no(value: str, *, default: bool) -> bool:
    if not value:
        return default
    lowered = value.lower()
    if lowered in {"1", "true", "yes", "y", "是"}:
        return True
    if lowered in {"0", "false", "no", "n", "否"}:
        return False
    return default


def _key_from_name(name: str, index: int) -> str:
    slug = re.sub(r"\s+", "_", name.strip())
    return slug or f"profile_{index}"


def _cell(sheet: Worksheet, row: int, column: int | None) -> str:
    if column is None:
        return ""
    return _text(sheet.cell(row=row, column=column).value)


def _raw(sheet: Worksheet, row: int, column: int | None) -> Any:
    if column is None:
        return None
    return sheet.cell(row=row, column=column).value


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _as_int(value: Any, default: int) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
