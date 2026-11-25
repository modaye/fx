"""有效期规则的 Excel 读写（替代不方便手改的 JSON）。

规则本来就是「一张表」：一行一条规则、每列一个参数。用 Excel 承载它，
用户可以直接在熟悉的表格里增删改、批量复制、下拉选择枚举，不必面对
JSON 的引号与逗号。

设计要点
--------
- **单一列定义表驱动两向**：:data:`RULE_COLUMNS` 同时生成导出与解析，
  导出多一列、导入少认一列这种事在结构上就不可能发生；
- **按表头文字识别列**：列顺序随意、未知列忽略、缺列取默认值，
  用户手工插列或调序不会导致读错；
- **枚举宽松识别**：单元格写中文标签（界面上看到的那句话）或底层 value
  都能认，写错时记入问题清单而不是整表失败；
- **问题清单**：坏行不丢弃其它行，调用方可以一次性提示用户。

本模块只做数据转换，不依赖 GUI，也不决定文件放在哪里。
"""

from __future__ import annotations

import io
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from loguru import logger
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from fx_certscan.payments import MAX_REQUIRED_MONTHS, PaymentBase
from fx_certscan.rules import (
    DEFAULT_WARN_DAYS,
    MatchMode,
    RuleSet,
    Strategy,
    ValidityRule,
    default_rules,
)

__all__ = [
    "GLOBAL_SHEET_TITLE",
    "INCLUDE_CURRENT_KEYS",
    "INCLUDE_CURRENT_LABELS",
    "MATCH_MODE_LABELS",
    "PAYMENT_BASE_LABELS",
    "RULE_COLUMNS",
    "RULE_HEADERS",
    "RULE_SHEET_TITLE",
    "STRATEGY_LABELS",
    "RuleExcelError",
    "RuleImportResult",
    "include_current_from_key",
    "read_rule_set",
    "rule_set_from_bytes",
    "rule_set_to_bytes",
    "write_rule_set",
]


RULE_SHEET_TITLE = "规则"
"""规则明细所在工作表名。找不到时退回第一个工作表。"""

GLOBAL_SHEET_TITLE = "全局参数"
"""全局参数所在工作表名（``参数 / 值`` 两列）。"""


# --------------------------------------------------------------------------- #
# 枚举标签（Excel 与设置界面共用）
# --------------------------------------------------------------------------- #

MATCH_MODE_LABELS: dict[MatchMode, str] = {
    MatchMode.CONTAINS: "包含字符",
    MatchMode.ANY_OF: "包含任一（用 | 分隔）",
    MatchMode.ALL_OF: "全部包含（用 | 分隔）",
    MatchMode.REGEX: "正则表达式",
}

STRATEGY_LABELS: dict[Strategy, str] = {
    Strategy.EXTRACT_DATE: "识别证件上的有效期",
    Strategy.PERMANENT: "永久有效（忽略纸面日期）",
    Strategy.OFFSET_FROM_ISSUE: "发证日 + 若干年",
    Strategy.OFFSET_FROM_TODAY: "今天 + 若干天（忽略纸面日期）",
    Strategy.RECENT_PAYMENTS: "近 N 个月有缴费记录（社保类）",
}

PAYMENT_BASE_LABELS: dict[PaymentBase, str] = {
    PaymentBase.TODAY: "扫描当天",
    PaymentBase.PRINT_MONTH: "打印/开具月",
}

INCLUDE_CURRENT_LABELS: dict[bool, str] = {
    False: "不包含本月",
    True: "包含本月",
}

INCLUDE_CURRENT_KEYS: dict[bool, str] = {
    False: "exclude",
    True: "include",
}
"""
界面下拉用的稳定键。

``QComboBox`` 会把部分标量降级成整数，布尔直接当 key 容易误命中，
因此下拉里放字符串键，再经 :func:`include_current_from_key` 还原。
"""


def include_current_from_key(value: Any, default: bool) -> bool:
    """把「是否包含本月」下拉的键还原成布尔；未知取值退回默认。"""
    if value == INCLUDE_CURRENT_KEYS[True]:
        return True
    if value == INCLUDE_CURRENT_KEYS[False]:
        return False
    return default


_WARN_DAYS_DEFAULT_LABEL = "默认"
"""规则里「临期天数」留空或写它时表示沿用全局默认。"""

_HEADER_FILL = PatternFill("solid", fgColor="1976D2")
_HEADER_FONT = Font(bold=True, color="FFFFFF", size=10)
_CELL_ALIGN = Alignment(horizontal="left", vertical="center")

_DROPDOWN_ROWS = 200
"""给枚举列预留的下拉行数，用户往后追加规则时也有选项。"""


class RuleExcelError(RuntimeError):
    """Excel 无法读取或内容完全不可用（如不是工作簿、没有表头）。"""


@dataclass(frozen=True)
class RuleImportResult:
    """一次导入的结果：规则集合 + 给人看的问题清单。"""

    rule_set: RuleSet
    issues: tuple[str, ...] = ()
    """非致命问题（跳过某行、某列取值无法识别等），可直接拼进提示框。"""

    @property
    def ok(self) -> bool:
        """是否没有任何需要提示的情况。"""
        return not self.issues


# --------------------------------------------------------------------------- #
# 单元格取值辅助
# --------------------------------------------------------------------------- #


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _as_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _as_int(value: Any, default: int) -> int:
    """把单元格转成整数；空值或坏值用默认值。"""
    if _is_blank(value):
        return default
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _as_bool(value: Any, default: bool) -> bool:
    """把「启用」这类单元格转成布尔。"""
    if _is_blank(value):
        return default
    if isinstance(value, bool):
        return value
    text = _as_text(value).lower()
    if text in ("1", "true", "yes", "on", "是", "y"):
        return True
    if text in ("0", "false", "no", "off", "否", "n"):
        return False
    return default


def _match_enum(
    enum_cls: type[Enum],
    labels: dict[Any, str],
    value: Any,
    default: Any,
) -> Any:
    """
    宽松匹配枚举：接受底层 value、中文标签，或标签的一部分。

    用户可能把界面上的长标签抄进表格（「包含任一（用 | 分隔）」），
    也可能只写前半句；这两种都认。
    """
    text = _as_text(value)
    if not text:
        return default
    for member in enum_cls:
        if text == member.value:
            return member
    for member, label in labels.items():
        if text == label:
            return member
    for member, label in labels.items():
        if text in label or label in text:
            return member
    return default


def _match_bool_label(value: Any, default: bool) -> bool:
    """
    解析「包含本月」列。

    单独写一个而不是复用 :func:`_match_enum`：布尔不是 ``Enum`` 子类。
    注意「包含本月」是「不包含本月」的子串，必须先判「不包含」。
    """
    text = _as_text(value)
    if not text:
        return default
    lowered = text.lower()
    if lowered in ("include", "included", "true", "yes", "1", "y"):
        return True
    if lowered in ("exclude", "excluded", "false", "no", "0", "n"):
        return False
    if text in ("包含本月", "包含", "是"):
        return True
    if text in ("不包含本月", "不包含", "否"):
        return False
    if "不包含" in text:
        return False
    if "包含" in text:
        return True
    return default


def _replace(rule: ValidityRule, **changes: Any) -> ValidityRule:
    """
    返回替换了若干字段的新规则。

    不能直接用 ``dataclasses.replace``：规则上的 ``payment_window`` 是兼容字段，
    在 ``__post_init__`` 里会反过来覆盖两个轴，必须显式清空它，
    否则「把包含本月从是改成否」会被旧口径盖回去。
    """
    values: dict[str, Any] = {
        "name": rule.name,
        "match_substring": rule.match_substring,
        "match_mode": rule.match_mode,
        "strategy": rule.strategy,
        "offset_years": rule.offset_years,
        "offset_days": rule.offset_days,
        "required_months": rule.required_months,
        "payment_base": rule.payment_base,
        "include_current_month": rule.include_current_month,
        "payment_window": None,
        "warn_days": rule.warn_days,
        "priority": rule.priority,
        "enabled": rule.enabled,
        "note": rule.note,
    }
    values.update(changes)
    return ValidityRule(**values)


# --------------------------------------------------------------------------- #
# 列定义（导出与解析的唯一来源）
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Column:
    """一列的定义：表头、宽度，以及导出 / 解析这一列的两个函数。"""

    header: str
    width: int
    export: Callable[[ValidityRule], Any]
    parse: Callable[[ValidityRule, Any], ValidityRule]


def _parse_name(rule: ValidityRule, value: Any) -> ValidityRule:
    """规则名称：空单元格返回空串，交给读取流程补行号默认名。"""
    return _replace(rule, name=_as_text(value))


def _parse_warn_days(rule: ValidityRule, value: Any) -> ValidityRule:
    """临期天数：空或「默认」表示沿用全局；否则取非负整数。"""
    text = _as_text(value)
    if not text or text == _WARN_DAYS_DEFAULT_LABEL:
        return _replace(rule, warn_days=None)
    return _replace(rule, warn_days=max(0, _as_int(value, DEFAULT_WARN_DAYS)))


RULE_COLUMNS: tuple[_Column, ...] = (
    _Column(
        "启用",
        8,
        lambda rule: "是" if rule.enabled else "否",
        lambda rule, value: _replace(rule, enabled=_as_bool(value, rule.enabled)),
    ),
    _Column("规则名称", 30, lambda rule: rule.name, _parse_name),
    _Column(
        "匹配方式",
        20,
        lambda rule: MATCH_MODE_LABELS[rule.match_mode],
        lambda rule, value: _replace(
            rule,
            match_mode=_match_enum(MatchMode, MATCH_MODE_LABELS, value, rule.match_mode),
        ),
    ),
    _Column(
        "匹配字符",
        40,
        lambda rule: rule.match_substring,
        lambda rule, value: _replace(rule, match_substring=_as_text(value)),
    ),
    _Column(
        "有效期策略",
        26,
        lambda rule: STRATEGY_LABELS[rule.strategy],
        lambda rule, value: _replace(
            rule, strategy=_match_enum(Strategy, STRATEGY_LABELS, value, rule.strategy)
        ),
    ),
    _Column(
        "年",
        6,
        lambda rule: rule.offset_years,
        lambda rule, value: _replace(
            rule, offset_years=max(0, _as_int(value, rule.offset_years))
        ),
    ),
    _Column(
        "天",
        8,
        lambda rule: rule.offset_days,
        lambda rule, value: _replace(
            rule, offset_days=max(0, _as_int(value, rule.offset_days))
        ),
    ),
    _Column(
        "近几月",
        10,
        lambda rule: rule.required_months,
        lambda rule, value: _replace(
            rule,
            required_months=min(
                MAX_REQUIRED_MONTHS,
                max(1, _as_int(value, rule.required_months)),
            ),
        ),
    ),
    _Column(
        "基准月",
        16,
        lambda rule: PAYMENT_BASE_LABELS[rule.payment_base],
        lambda rule, value: _replace(
            rule,
            payment_base=_match_enum(
                PaymentBase, PAYMENT_BASE_LABELS, value, rule.payment_base
            ),
        ),
    ),
    _Column(
        "包含本月",
        12,
        lambda rule: INCLUDE_CURRENT_LABELS[bool(rule.include_current_month)],
        lambda rule, value: _replace(
            rule,
            include_current_month=_match_bool_label(value, rule.include_current_month),
        ),
    ),
    _Column(
        "临期天数",
        10,
        lambda rule: _WARN_DAYS_DEFAULT_LABEL
        if rule.warn_days is None
        else rule.warn_days,
        _parse_warn_days,
    ),
    _Column(
        "说明",
        46,
        lambda rule: rule.note,
        lambda rule, value: _replace(rule, note=_as_text(value)),
    ),
)

RULE_HEADERS: tuple[str, ...] = tuple(column.header for column in RULE_COLUMNS)
"""规则表的表头顺序，测试与文档可引用。"""


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #


def rule_set_to_bytes(rule_set: RuleSet) -> bytes:
    """把规则集合写成 Excel 字节；枚举列带下拉，方便手工修改。"""
    workbook = Workbook()
    rules_sheet = workbook.active
    rules_sheet.title = RULE_SHEET_TITLE
    _write_rule_header(rules_sheet)
    for row, rule in enumerate(rule_set.rules, start=2):
        _write_rule_row(rules_sheet, row, rule)
    _add_data_validations(rules_sheet, last_row=max(2, len(rule_set.rules) + _DROPDOWN_ROWS))
    rules_sheet.freeze_panes = "A2"
    if rule_set.rules:
        rules_sheet.auto_filter.ref = (
            f"A1:{get_column_letter(len(RULE_COLUMNS))}{len(rule_set.rules) + 1}"
        )

    _write_global_sheet(workbook.create_sheet(GLOBAL_SHEET_TITLE), rule_set)

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def write_rule_set(rule_set: RuleSet, path: str | Path) -> Path:
    """
    把规则写到磁盘上的 ``.xlsx``。

    Args:
        rule_set: 规则集合。
        path: 目标文件；父目录不存在会自动创建，后缀不是 ``.xlsx`` 时自动补全。

    Returns:
        实际写入的路径。
    """
    target = Path(path)
    if target.suffix.lower() != ".xlsx":
        target = target.with_suffix(".xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(rule_set_to_bytes(rule_set))
    return target


def _write_rule_header(sheet: Worksheet) -> None:
    for column, spec in enumerate(RULE_COLUMNS, start=1):
        cell = sheet.cell(row=1, column=column, value=spec.header)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")
        sheet.column_dimensions[get_column_letter(column)].width = spec.width
    sheet.row_dimensions[1].height = 22


def _write_rule_row(sheet: Worksheet, row: int, rule: ValidityRule) -> None:
    for column, spec in enumerate(RULE_COLUMNS, start=1):
        cell = sheet.cell(row=row, column=column, value=spec.export(rule))
        cell.alignment = _CELL_ALIGN


def _add_data_validations(sheet: Worksheet, *, last_row: int) -> None:
    """给枚举列加下拉，避免用户手打出界面认不出的写法。"""
    specs = (
        (_letter_of("匹配方式"), list(MATCH_MODE_LABELS.values())),
        (_letter_of("有效期策略"), list(STRATEGY_LABELS.values())),
        (_letter_of("基准月"), list(PAYMENT_BASE_LABELS.values())),
        (_letter_of("包含本月"), list(INCLUDE_CURRENT_LABELS.values())),
        (_letter_of("启用"), ["是", "否"]),
    )
    for letter, options in specs:
        validation = DataValidation(
            type="list",
            formula1='"' + ",".join(options) + '"',
            allow_blank=True,
            showDropDown=False,
        )
        sheet.add_data_validation(validation)
        validation.add(f"{letter}2:{letter}{last_row}")


def _letter_of(header: str) -> str:
    """按表头取列字母，避免在代码里写死 ``C``/``E`` 这类位置。"""
    for index, spec in enumerate(RULE_COLUMNS, start=1):
        if spec.header == header:
            return get_column_letter(index)
    raise KeyError(f"没有这一列：{header}")


def _write_global_sheet(sheet: Worksheet, rule_set: RuleSet) -> None:
    """全局参数表：``参数 / 值 / 说明`` 三列，为后续参数留位。"""
    sheet["A1"] = "参数"
    sheet["B1"] = "值"
    sheet["C1"] = "说明"
    for cell in ("A1", "B1", "C1"):
        sheet[cell].font = Font(bold=True)
    sheet["A2"] = "全局临期提醒天数"
    sheet["B2"] = max(0, int(rule_set.default_warn_days))
    sheet["C2"] = "剩余天数小于等于该值的证件判为「即将过期」；0 表示只有当天到期才提醒。"
    sheet["C2"].alignment = _CELL_ALIGN
    sheet.column_dimensions["A"].width = 22
    sheet.column_dimensions["B"].width = 10
    sheet.column_dimensions["C"].width = 66


# --------------------------------------------------------------------------- #
# 导入
# --------------------------------------------------------------------------- #


def rule_set_from_bytes(payload: bytes) -> RuleImportResult:
    """
    从 Excel 字节还原规则集合。

    Raises:
        RuleExcelError: 不是可读工作簿，或找不到表头（完全没有可用列）。
    """
    try:
        workbook = load_workbook(io.BytesIO(payload), data_only=True)
    except Exception as exc:  # noqa: BLE001 - openpyxl 的异常类型不统一
        raise RuleExcelError(f"无法读取 Excel：{exc}") from exc

    sheet = _pick_rule_sheet(workbook)
    header_row = _find_header_row(sheet)
    if header_row is None:
        raise RuleExcelError(
            "没有找到规则表头。请确认某一行包含「规则名称」「匹配字符」等列名，"
            f"或先用「导出…」生成模板（当前工作表：{sheet.title}）。"
        )
    issues: list[str] = []
    columns = _map_columns(sheet, header_row, issues)
    rules = _read_rules(sheet, header_row, columns, issues)
    warn_days = _read_default_warn_days(workbook, issues)
    return RuleImportResult(
        rule_set=RuleSet(rules=rules, default_warn_days=warn_days),
        issues=tuple(issues),
    )


def read_rule_set(path: str | Path) -> RuleImportResult:
    """从磁盘上的 ``.xlsx`` 读规则。"""
    target = Path(path)
    try:
        payload = target.read_bytes()
    except OSError as exc:
        raise RuleExcelError(f"无法读取文件：{exc}") from exc
    return rule_set_from_bytes(payload)


def _pick_rule_sheet(workbook) -> Worksheet:  # noqa: ANN001 - openpyxl Workbook
    """优先取名为「规则」的工作表；被改名时退回第一张。"""
    if RULE_SHEET_TITLE in workbook.sheetnames:
        return workbook[RULE_SHEET_TITLE]
    return workbook.worksheets[0]


def _find_header_row(sheet: Worksheet) -> int | None:
    """
    找到表头所在行。

    从第一行开始找，最多看前 10 行：用户偶尔会在上面加标题说明，
    允许他们把表头往下挪，但不会无限往下猜。
    """
    wanted = set(RULE_HEADERS)
    for row in range(1, min(sheet.max_row, 10) + 1):
        texts = {
            _as_text(sheet.cell(row=row, column=col).value)
            for col in range(1, sheet.max_column + 1)
        }
        # 「规则名称」是必需列，再加上任意一列命中就认这是表头
        if "规则名称" in texts and len(texts & wanted) >= 2:
            return row
    return None


def _map_columns(
    sheet: Worksheet,
    header_row: int,
    issues: list[str],
) -> dict[int, _Column]:
    """表头文字 → 列定义。未知列忽略，缺失列不报错（用默认值）。"""
    by_header = {spec.header: spec for spec in RULE_COLUMNS}
    mapping: dict[int, _Column] = {}
    unknown: list[str] = []
    for col in range(1, sheet.max_column + 1):
        header = _as_text(sheet.cell(row=header_row, column=col).value)
        if not header:
            continue
        spec = by_header.get(header)
        if spec is None:
            unknown.append(header)
            continue
        if spec in mapping.values():
            issues.append(f"表头「{header}」重复出现，只使用最左边那一列。")
            continue
        mapping[col] = spec
    if unknown:
        issues.append("以下列不是可识别的规则参数，已忽略：" + "、".join(unknown))
    missing = [spec.header for spec in RULE_COLUMNS if spec not in mapping.values()]
    if missing:
        issues.append("以下列未出现，按默认值处理：" + "、".join(missing))
    return mapping


def _read_rules(
    sheet: Worksheet,
    header_row: int,
    columns: dict[int, _Column],
    issues: list[str],
) -> list[ValidityRule]:
    """逐行读出规则；空行跳过，坏值记问题但保留该行其余列。"""
    rules: list[ValidityRule] = []
    for row in range(header_row + 1, sheet.max_row + 1):
        if all(_is_blank(sheet.cell(row=row, column=col).value) for col in columns):
            continue
        rule = ValidityRule(name="")
        for col, spec in columns.items():
            raw = sheet.cell(row=row, column=col).value
            try:
                rule = spec.parse(rule, raw)
            except Exception as exc:  # noqa: BLE001 - 单列坏值不能拖垮整表
                logger.warning("读取规则第 {} 行「{}」失败: {}", row, spec.header, exc)
                issues.append(f"第 {row} 行「{spec.header}」的值无法识别，已用默认值。")
        if not rule.name.strip():
            rule = _replace(rule, name=f"未命名规则（第 {row} 行）")
        rules.append(rule)
    return _renumber(rules)


def _renumber(rules: list[ValidityRule]) -> list[ValidityRule]:
    """
    用行序决定匹配优先级（上面的先匹配），与设置界面保持一致。

    旧配置里手写的优先级数字不再参与，避免「表格顺序」与「优先级」两套顺序打架。
    """
    total = len(rules)
    return [
        _replace(rule, priority=(total - index) * 10)
        for index, rule in enumerate(rules)
    ]


def _read_default_warn_days(workbook, issues: list[str]) -> int:  # noqa: ANN001
    """从「全局参数」表读临期天数；没有该表或值不可用时用默认。"""
    if GLOBAL_SHEET_TITLE not in workbook.sheetnames:
        return DEFAULT_WARN_DAYS
    sheet = workbook[GLOBAL_SHEET_TITLE]
    for row in range(1, sheet.max_row + 1):
        label = _as_text(sheet.cell(row=row, column=1).value)
        if not label:
            continue
        if "临期" not in label and "提醒" not in label:
            continue
        raw = sheet.cell(row=row, column=2).value
        if _is_blank(raw):
            return DEFAULT_WARN_DAYS
        try:
            return max(0, min(3650, int(float(str(raw).strip()))))
        except (TypeError, ValueError):
            issues.append(
                f"「全局临期提醒天数」的值「{raw}」无法识别，"
                f"已用默认 {DEFAULT_WARN_DAYS} 天。"
            )
            return DEFAULT_WARN_DAYS
    return DEFAULT_WARN_DAYS


def default_rule_set_for_template() -> RuleSet:
    """新建模板时使用的规则集合（当前内置默认规则）。"""
    return default_rules()
