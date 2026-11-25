"""证件类型档案：内置列定义、分类打分与 JSON 存取。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx_certscan.cert_profile import (
    GENERIC_PROFILE_KEY,
    CertColumn,
    CertProfile,
    ProfileSet,
    builtin_profiles,
    classify,
    default_profile_set,
    group_columns_by_kind,
    load_profiles,
    profile_from_dict,
    profile_to_dict,
    save_profiles,
    with_columns,
)
from fx_certscan.fields import FieldKind


def _sample_text(*lines: str) -> str:
    return "\n".join(lines)


class TestBuiltinProfiles:
    def test_contains_expected_types(self) -> None:
        names = [profile.name for profile in builtin_profiles()]
        assert names == ["建造师证", "身份证", "职称证", "质检员证", "参保证明", "通用"]

    def test_exactly_one_generic(self) -> None:
        generics = [profile for profile in builtin_profiles() if profile.is_generic]
        assert len(generics) == 1
        assert generics[0].key == GENERIC_PROFILE_KEY

    def test_id_card_has_seven_columns(self) -> None:
        """列数与 ``身份证.xlsx`` 一致。"""
        profile = next(p for p in builtin_profiles() if p.key == "id_card")
        assert [column.header for column in profile.columns] == [
            "姓名",
            "性别",
            "身份证号",
            "出生日期",
            "住址",
            "有效期起始日期",
            "有效期截止日期",
        ]

    def test_builder_has_twelve_columns(self) -> None:
        """列数与 ``建造师证.xlsx`` 一致。"""
        profile = next(p for p in builtin_profiles() if p.key == "builder")
        assert len(profile.columns) == 12
        assert profile.columns[6].header == "聘用企业"
        assert profile.columns[11].header == "使用有效期终止日期"

    def test_title_profile_eight_columns(self) -> None:
        profile = next(p for p in builtin_profiles() if p.key == "professional_title")
        assert len(profile.columns) == 8

    def test_inspector_profile_eight_columns(self) -> None:
        profile = next(p for p in builtin_profiles() if p.key == "inspector")
        assert [column.header for column in profile.columns] == [
            "姓名",
            "身份证号",
            "专业",
            "工作单位",
            "发证日期",
            "编号",
            "有效期限",
            "到期日期",
        ]

    def test_generic_profile_fifteen_columns(self) -> None:
        """兜底表照 ``通用-需增加提取信息.xlsx``，含带反斜杠的合并列名。"""
        generic = default_profile_set().generic
        assert generic is not None
        assert len(generic.columns) == 15
        assert generic.columns[6].header == "注册编号\\编号\\证号"


class TestClassify:
    def test_builder_text(self) -> None:
        profile = classify(_sample_text("一级建造师注册证书", "聘用企业：某公司"))
        assert profile.key == "builder"

    def test_id_card_text(self) -> None:
        profile = classify(_sample_text("中华人民共和国居民身份证", "签发机关：某公安局"))
        assert profile.key == "id_card"

    def test_id_card_column_does_not_hijack_other_certificates(self) -> None:
        """建造师证里也有「身份证号」栏，不能被判成身份证。"""
        profile = classify(
            _sample_text(
                "一级建造师注册证书",
                "姓名：李四",
                "身份证号：500101199207075335",
                "注册专业：建筑工程",
            )
        )
        assert profile.key == "builder"

    def test_unknown_text_falls_back_to_generic(self) -> None:
        profile = classify("这是一段与证件无关的文字")
        assert profile.is_generic is True

    def test_longer_keyword_wins(self) -> None:
        """命中「质量检查员」应胜过只命中「职称」。"""
        profile = classify(_sample_text("质量检查员资格证书", "职称：技术员"))
        assert profile.key == "inspector"

    def test_disabled_profile_not_used(self) -> None:
        base = default_profile_set()
        profiles = [
            profile
            for profile in base.profiles
            if not (profile.key == "builder")
        ]
        disabled_builder = CertProfile(
            key="builder",
            name="建造师证",
            keywords=("建造师",),
            enabled=False,
        )
        profile_set = ProfileSet(profiles=[disabled_builder, *profiles])
        assert profile_set.classify("一级建造师注册证书").key != "builder"


class TestScore:
    def test_generic_scores_zero(self) -> None:
        generic = default_profile_set().generic
        assert generic is not None
        assert generic.score("建造师注册证书") == 0

    def test_longer_keyword_scores_higher(self) -> None:
        short = CertProfile(key="a", name="A", keywords=("证书",))
        long = CertProfile(key="b", name="B", keywords=("一级建造师注册证书",))
        text = "一级建造师注册证书"
        assert long.score(text) > short.score(text)

    def test_disabled_scores_zero(self) -> None:
        profile = CertProfile(key="a", name="A", keywords=("建造师",), enabled=False)
        assert profile.score("建造师") == 0


class TestProfileSet:
    def test_adds_generic_automatically(self) -> None:
        """没有兜底档案时自动补一个，否则未命中的材料无处可去。"""
        profile_set = ProfileSet(profiles=[CertProfile(key="x", name="X")])
        assert profile_set.generic is not None

    def test_by_key(self) -> None:
        profile_set = default_profile_set()
        assert profile_set.by_key("builder") is not None
        assert profile_set.by_key("不存在") is None

    def test_enabled_profiles_excludes_generic(self) -> None:
        profile_set = default_profile_set()
        keys = [profile.key for profile in profile_set.enabled_profiles]
        assert GENERIC_PROFILE_KEY not in keys

    def test_field_keys_include_valid_period_when_range_needed(self) -> None:
        """列里要起止日期时，必须一并抽「有效期限」，否则拆不出值。"""
        keys = default_profile_set().by_key("id_card").field_keys
        assert "valid_period" in keys

    def test_field_keys_are_unique_and_ordered(self) -> None:
        keys = default_profile_set().by_key("builder").field_keys
        assert len(keys) == len(set(keys))


class TestPersistence:
    def test_json_roundtrip(self) -> None:
        original = default_profile_set()
        restored = ProfileSet.from_json(original.to_json())

        assert [p.key for p in restored.profiles] == [p.key for p in original.profiles]
        builder = restored.by_key("builder")
        assert builder is not None
        assert len(builder.columns) == 12
        assert builder.keywords == original.by_key("builder").keywords

    def test_roundtrip_keeps_disabled_flag(self) -> None:
        profile_set = ProfileSet(
            profiles=[CertProfile(key="x", name="X", keywords=("甲",), enabled=False)]
        )
        restored = ProfileSet.from_json(profile_set.to_json())
        assert restored.by_key("x").enabled is False

    def test_save_and_load(self, tmp_path: Path) -> None:
        path = tmp_path / "cert_profiles.json"
        save_profiles(path, default_profile_set())

        restored = load_profiles(path)

        assert path.is_file()
        assert restored.by_key("builder") is not None

    def test_missing_file_returns_defaults(self, tmp_path: Path) -> None:
        restored = load_profiles(tmp_path / "none.json")
        assert len(restored.profiles) >= 6

    def test_corrupt_file_returns_defaults(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        restored = load_profiles(path)
        assert restored.by_key("id_card") is not None

    def test_column_without_header_uses_field_label(self) -> None:
        column = CertColumn.from_dict({"field_key": "name"})
        assert column.header == "姓名"

    def test_profile_without_columns_is_kept(self) -> None:
        """缺列的档案仍要能加载，交由界面提示补全，而不是整份配置丢弃。"""
        raw = {"key": "x", "name": "X", "keywords": ["甲"]}
        profile = profile_from_dict(raw)
        assert profile.columns == ()
        assert profile.keywords == ("甲",)

    def test_unnamed_profile_gets_placeholder(self) -> None:
        profile = profile_from_dict({"key": "x"})
        assert profile.name == "未命名类型"


class TestEditing:
    def test_with_columns_replaces_definition(self) -> None:
        profile = default_profile_set().by_key("builder")
        updated = with_columns(profile, [CertColumn(header="姓名", field_key="name")])
        assert len(updated.columns) == 1
        assert updated.keywords == profile.keywords

    def test_group_columns_by_kind(self) -> None:
        profile = default_profile_set().by_key("id_card")
        groups = dict(group_columns_by_kind(profile))
        assert FieldKind.DATE in groups
        assert FieldKind.ID_CARD in groups

    def test_column_kind_unknown_field_defaults_to_text(self) -> None:
        assert CertColumn(header="自定义", field_key="不存在").kind is FieldKind.TEXT
