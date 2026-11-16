"""证件类型档案的 Excel 往返、表头容错和坏字段提示。"""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from fx_certscan.cert_profile import ProfileSet, builtin_profiles
from fx_certscan.profile_excel import (
    COLUMN_SHEET_TITLE,
    PROFILE_SHEET_TITLE,
    ProfileExcelError,
    profile_set_from_bytes,
    profile_set_to_bytes,
)


def test_builtin_profiles_roundtrip() -> None:
    original = ProfileSet(profiles=builtin_profiles())
    restored = profile_set_from_bytes(profile_set_to_bytes(original))
    assert restored.ok
    assert [item.key for item in restored.profile_set.profiles] == [
        item.key for item in original.profiles
    ]
    for left, right in zip(original.profiles, restored.profile_set.profiles, strict=True):
        assert right.name == left.name
        assert right.keywords == left.keywords
        assert right.enabled == left.enabled
        assert right.is_generic == left.is_generic
        assert right.columns == left.columns


def test_field_accepts_label_and_reordered_headers() -> None:
    workbook = Workbook()
    types = workbook.active
    types.title = PROFILE_SHEET_TITLE
    types.append(["启用", "类型名", "类型键", "匹配关键词", "兜底"])
    types.append(["是", "自定义证", "custom", "自定义、样例", "否"])
    columns = workbook.create_sheet(COLUMN_SHEET_TITLE)
    columns.append(["列宽", "字段", "列名", "类型键"])
    columns.append([12, "姓名", "持证人", "custom"])
    columns.append([20, "name", "姓名备份", "custom"])

    result = profile_set_from_bytes(_bytes(workbook))
    profile = result.profile_set.by_key("custom")
    assert profile is not None
    assert profile.keywords == ("自定义", "样例")
    assert [column.header for column in profile.columns] == ["持证人", "姓名备份"]
    assert [column.field_key for column in profile.columns] == ["name", "name"]


def test_unknown_field_is_skipped_with_issue() -> None:
    workbook = Workbook()
    types = workbook.active
    types.title = PROFILE_SHEET_TITLE
    types.append(["类型键", "类型名"])
    types.append(["custom", "自定义证"])
    columns = workbook.create_sheet(COLUMN_SHEET_TITLE)
    columns.append(["类型键", "列名", "字段", "列宽"])
    columns.append(["custom", "姓名", "姓名（name）", 18])
    columns.append(["custom", "备注", "不存在的字段", 18])

    result = profile_set_from_bytes(_bytes(workbook))
    profile = result.profile_set.by_key("custom")
    assert profile is not None
    assert [column.field_key for column in profile.columns] == ["name"]
    assert any("不存在的字段" in item for item in result.issues)


def test_unreadable_workbook_raises() -> None:
    with pytest.raises(ProfileExcelError):
        profile_set_from_bytes(b"not an excel file")


def _bytes(workbook: Workbook) -> bytes:
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
