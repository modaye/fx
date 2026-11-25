"""字段提取规则：标签、同义词和取值方式，可保存、可从设置界面改。

内置 :data:`fx_certscan.fields.FIELD_REGISTRY` 只是默认值。用户在
「证件信息提取设置 → 字段提取规则」里改过的内容存成 JSON，抽取时整表替换内置表，
这样新证件上的标签不用改代码就能认出来。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from fx_certscan.fields import FIELD_REGISTRY, FieldKind, FieldSpec

__all__ = [
    "FieldRuleSet",
    "builtin_field_rules",
    "load_field_rules",
    "save_field_rules",
    "validate_field_rules",
]


_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
"""字段键：字母开头，后面只允许字母、数字和下划线，方便当配置和列映射的稳定 id。"""


@dataclass
class FieldRuleSet:
    """一份完整的字段提取规则。顺序即设置界面里的显示顺序。"""

    fields: list[FieldSpec]

    def as_registry(self) -> dict[str, FieldSpec]:
        """转成抽取函数要的「字段键 → 定义」。后出现的同键覆盖前面的。"""
        return {spec.key: spec for spec in self.fields}

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": 1,
                "fields": [_spec_to_dict(spec) for spec in self.fields],
            },
            ensure_ascii=False,
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> FieldRuleSet:
        raw = json.loads(text)
        items = raw.get("fields", [])
        if not isinstance(items, list):
            raise ValueError("字段规则缺少 fields 列表")
        fields = [_spec_from_dict(item) for item in items if isinstance(item, dict)]
        fields = [spec for spec in fields if spec is not None]
        if not fields:
            raise ValueError("字段规则里没有任何字段")
        return cls(fields=fields)


def builtin_field_rules() -> FieldRuleSet:
    """内置默认：与代码里的字段注册表一致，作为「恢复默认」和首次使用的底稿。"""
    return FieldRuleSet(fields=list(FIELD_REGISTRY.values()))


def load_field_rules(path: Path) -> FieldRuleSet:
    """
    读取字段规则。

    文件不存在或损坏时退回内置默认，避免一次坏配置让信息提取全部抽空。
    """
    if not path.is_file():
        return builtin_field_rules()
    try:
        return FieldRuleSet.from_json(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("读取字段提取规则失败，使用内置默认: {} ({})", path, exc)
        return builtin_field_rules()


def save_field_rules(path: Path, rules: FieldRuleSet) -> None:
    """写回 JSON。父目录不存在时创建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rules.to_json() + "\n", encoding="utf-8")


def validate_field_rules(rules: FieldRuleSet) -> list[str]:
    """
    保存前检查。

    空键、非法键、空显示名、重复键都会让抽取或列映射对不上，这里直接拦住。
    """
    problems: list[str] = []
    seen: set[str] = set()
    if not rules.fields:
        problems.append("至少保留一个字段，否则无法从证件上取值。")
        return problems
    for index, spec in enumerate(rules.fields, start=1):
        key = spec.key.strip()
        label = spec.label.strip()
        where = label or key or f"第 {index} 行"
        if not key:
            problems.append(f"{where}：字段键不能为空。")
        elif not _KEY_RE.fullmatch(key):
            problems.append(f"{where}：字段键「{key}」只能用字母、数字和下划线，且以字母开头。")
        elif key in seen:
            problems.append(f"字段键「{key}」重复。")
        else:
            seen.add(key)
        if not label:
            problems.append(f"字段「{key or index}」的显示名不能为空。")
    return problems


def _spec_to_dict(spec: FieldSpec) -> dict[str, Any]:
    return {
        "key": spec.key,
        "label": spec.label,
        "kind": spec.kind.value,
        "synonyms": list(spec.synonyms),
        "reject_prefixed": spec.reject_prefixed,
    }


def _spec_from_dict(raw: dict[str, Any]) -> FieldSpec | None:
    """单条损坏时跳过，不让整份规则加载失败。"""
    key = str(raw.get("key", "")).strip()
    label = str(raw.get("label", "")).strip()
    if not key or not label:
        return None
    kind_text = str(raw.get("kind", FieldKind.TEXT.value)).strip()
    try:
        kind = FieldKind(kind_text)
    except ValueError:
        kind = FieldKind.TEXT
    synonyms = tuple(
        str(item).strip()
        for item in raw.get("synonyms", [])
        if str(item).strip() and str(item).strip() != label
    )
    return FieldSpec(
        key=key,
        label=label,
        kind=kind,
        synonyms=synonyms,
        reject_prefixed=bool(raw.get("reject_prefixed", True)),
    )
