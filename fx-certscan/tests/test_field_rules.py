"""字段提取规则：保存、读取，以及用自定义同义词抽取。"""

from __future__ import annotations

import json
from pathlib import Path

from fx_certscan.field_rules import (
    FieldRuleSet,
    builtin_field_rules,
    load_field_rules,
    save_field_rules,
    validate_field_rules,
)
from fx_certscan.fields import FieldKind, FieldSpec, extract_fields
from fx_certscan.types import OcrLine, Rect


def _line(text: str) -> OcrLine:
    return OcrLine(text=text, score=0.99, rect=Rect(0, 0, 300, 20))


def test_missing_file_uses_builtin(tmp_path: Path) -> None:
    rules = load_field_rules(tmp_path / "missing.json")
    assert rules.as_registry().keys() == builtin_field_rules().as_registry().keys()


def test_roundtrip_keeps_synonym(tmp_path: Path) -> None:
    rules = builtin_field_rules()
    name = rules.as_registry()["name"]
    replaced = FieldSpec(name.key, name.label, name.kind, ("持证人", "人员姓名"), name.reject_prefixed)
    rules.fields = [
        replaced if spec.key == "name" else spec for spec in rules.fields
    ]
    path = tmp_path / "rules.json"
    save_field_rules(path, rules)

    loaded = load_field_rules(path)
    assert "人员姓名" in loaded.as_registry()["name"].synonyms
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1


def test_custom_synonym_extracts_value() -> None:
    """用户新增的同义词要能从证件文字里取出值，而不是只认代码里的标签。"""
    spec = FieldSpec("employee_no", "工号", FieldKind.TEXT, ("员工编号",))
    found = extract_fields(
        [_line("员工编号：A001")],
        keys=["employee_no"],
        registry={"employee_no": spec},
    )
    assert found.get("employee_no") == "A001"


def test_validate_rejects_duplicate_and_blank_label() -> None:
    rules = builtin_field_rules()
    rules.fields.append(FieldSpec("name", "又一个姓名"))
    problems = validate_field_rules(rules)
    assert any("重复" in item for item in problems)

    empty_label = FieldRuleSet(fields=[FieldSpec("custom_1", "")])
    assert any("显示名" in item for item in validate_field_rules(empty_label))
