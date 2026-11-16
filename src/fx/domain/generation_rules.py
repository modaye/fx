"""批量生成文档的表头规则：一条规则同时指定模板列与保存文件名列。

规则的两端都用正则在当前表头里找唯一一列：
- 模板列：这一列里填模板文件名（.docx / .xlsx）；
- 保存文件名列：这一列决定生成结果落在哪、叫什么名字。

两端都必须**唯一命中**该规则才会出现生成按钮，避免宽表里带「模板」二字的列被一起命中。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from fx.domain.template_generation import OUTPUT_FILENAME_COLUMNS

# 工具栏上直接摆出的生成按钮上限，其余收入「更多生成」菜单。
TOOLBAR_GENERATION_BUTTON_LIMIT = 3

BUILTIN_TEMPLATE_RULE_ID = "builtin-template-file"
"""内置规则的稳定 id。未配置过规则时用它保住「模板文件」列的原有入口。"""

BUILTIN_TEMPLATE_HEADER_PATTERN = r"^(模板文件|模版文件)$"
"""与历史列名约定一致：只认这两个表头，避免宽表里带「模板」二字的列被一起命中。"""

BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN = "^(?:{})$".format(
    "|".join(re.escape(name) for name in OUTPUT_FILENAME_COLUMNS),
)
"""保存文件名列的默认表头正则。规则留空时回退到这里，兼容历史数据表。"""


@dataclass(frozen=True, slots=True)
class DocumentGenerationRule:
    """
    一条生成规则：两段正则分别锁定模板列与保存文件名列。

    ``label`` 为空时，按钮文字改用工作表名。
    ``filename_header_pattern`` 为空时按 :data:`BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN`
    识别，因此老配置与老数据表不需要迁移就能继续用。
    """

    id: str
    label: str
    header_pattern: str
    filename_header_pattern: str = ""

    @property
    def effective_filename_pattern(self) -> str:
        """实际生效的保存文件名列正则：留空时用内置默认。"""
        return self.filename_header_pattern.strip() or BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN


@dataclass(frozen=True, slots=True)
class MatchedTemplateColumn:
    """一条规则在当前表头上的可用结果：模板列与保存文件名列都已唯一确定。"""

    rule: DocumentGenerationRule
    column: str
    filename_column: str


@dataclass(frozen=True, slots=True)
class RuleMatchOutcome:
    """
    一条规则在当前表头上的匹配诊断。

    保留命中明细（可能是 0 条或多条），供界面说明「为什么没出现按钮」；
    :attr:`is_usable` 为真时两列都是唯一命中。
    """

    rule: DocumentGenerationRule
    template_hits: tuple[str, ...]
    filename_hits: tuple[str, ...]

    @property
    def template_column(self) -> str | None:
        """模板列；不是唯一命中时为 ``None``。"""
        return self.template_hits[0] if len(self.template_hits) == 1 else None

    @property
    def filename_column(self) -> str | None:
        """保存文件名列；不是唯一命中时为 ``None``。"""
        return self.filename_hits[0] if len(self.filename_hits) == 1 else None

    @property
    def is_usable(self) -> bool:
        """两列都已唯一命中，可以据此显示生成按钮。"""
        return self.template_column is not None and self.filename_column is not None

    def unusable_reason(self) -> str | None:
        """未命中的人话说明；可用时返回 ``None``。"""
        if self.template_column is None:
            return f"模板列「{self.rule.header_pattern}」未唯一命中"
        if self.filename_column is None:
            return f"保存文件名列「{self.rule.effective_filename_pattern}」未唯一命中"
        return None


def default_generation_rules() -> list[DocumentGenerationRule]:
    """没有保存过规则时的列表：只保留原来的模板列，保存列走默认正则。"""
    return [
        DocumentGenerationRule(
            id=BUILTIN_TEMPLATE_RULE_ID,
            label="",
            header_pattern=BUILTIN_TEMPLATE_HEADER_PATTERN,
        ),
    ]


def new_generation_rule_id() -> str:
    """新规则的稳定 id。"""
    return uuid.uuid4().hex[:12]


def generation_button_label(rule_label: str, sheet_label: str, format_name: str) -> str:
    """按钮和菜单项文案。规则没写显示名时用工作表名。"""
    name = rule_label.strip() or sheet_label.strip()
    return f"生成{name}{format_name}文档"


def rule_to_dict(rule: DocumentGenerationRule) -> dict[str, Any]:
    """序列化成可放进 QSettings 的 JSON 对象。"""
    return {
        "id": rule.id,
        "label": rule.label,
        "header_pattern": rule.header_pattern,
        "filename_header_pattern": rule.filename_header_pattern,
    }


def rule_from_dict(raw: dict[str, Any]) -> DocumentGenerationRule | None:
    """
    解析一条规则。缺字段或正则不合法时返回 ``None``。

    老配置没有 ``filename_header_pattern`` 字段时按空串处理，即回退到默认保存列正则。
    """
    try:
        rule_id = str(raw.get("id") or "").strip()
        pattern = str(raw.get("header_pattern") or "").strip()
        if not rule_id or not pattern:
            return None
        re.compile(pattern)
        label = str(raw.get("label") or "").strip()
        filename_pattern = str(raw.get("filename_header_pattern") or "").strip()
        if filename_pattern:
            re.compile(filename_pattern)
    except (TypeError, ValueError, re.error):
        return None
    return DocumentGenerationRule(
        id=rule_id,
        label=label,
        header_pattern=pattern,
        filename_header_pattern=filename_pattern,
    )


def _unique_hits(headers: list[str], pattern: str) -> tuple[str, ...]:
    """按正则挑出表头（先去掉首尾空白）；正则非法时视为没有命中。"""
    try:
        compiled = re.compile(pattern)
    except re.error:
        return ()
    return tuple(header for header in headers if compiled.search(str(header).strip()))


def diagnose_generation_rules(
    headers: list[str],
    rules: list[DocumentGenerationRule],
) -> list[RuleMatchOutcome]:
    """
    逐条规则诊断模板列与保存文件名列的命中情况。

    不做「一列只归一条规则」的去重，保留全部命中明细供界面解释原因；
    需要可直接使用的映射时用 :func:`match_generation_rules`。
    """
    return [
        RuleMatchOutcome(
            rule=rule,
            template_hits=_unique_hits(headers, rule.header_pattern),
            filename_hits=_unique_hits(headers, rule.effective_filename_pattern),
        )
        for rule in rules
    ]


def match_generation_rules(
    headers: list[str],
    rules: list[DocumentGenerationRule],
) -> list[MatchedTemplateColumn]:
    """
    按规则顺序找出可用的（模板列, 保存文件名列）配对。

    一条规则必须两列都正好命中一列（先去掉首尾空白再匹配）。没命中或命中多列则跳过。
    更早的规则已经占用的模板列，后面的规则不再重复占用。
    """
    claimed: set[str] = set()
    matched: list[MatchedTemplateColumn] = []
    for outcome in diagnose_generation_rules(headers, rules):
        if not outcome.is_usable:
            continue
        column = outcome.template_column
        filename_column = outcome.filename_column
        assert column is not None and filename_column is not None
        if column in claimed:
            continue
        claimed.add(column)
        matched.append(
            MatchedTemplateColumn(
                rule=outcome.rule,
                column=column,
                filename_column=filename_column,
            ),
        )
    return matched


__all__ = [
    "BUILTIN_OUTPUT_FILENAME_HEADER_PATTERN",
    "BUILTIN_TEMPLATE_HEADER_PATTERN",
    "BUILTIN_TEMPLATE_RULE_ID",
    "TOOLBAR_GENERATION_BUTTON_LIMIT",
    "DocumentGenerationRule",
    "MatchedTemplateColumn",
    "RuleMatchOutcome",
    "default_generation_rules",
    "diagnose_generation_rules",
    "generation_button_label",
    "match_generation_rules",
    "new_generation_rule_id",
    "rule_from_dict",
    "rule_to_dict",
]
