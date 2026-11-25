"""证件类型档案：一类证件 = 一组列 + 一组判定关键词。

「提取证件信息」要按类型输出不同的表（身份证 7 列、建造师证 12 列…），
所以需要一层「类型 → 列定义」的模型。这层模型刻意做成**数据驱动 + 可持久化**：

- 内置档案 :func:`builtin_profiles` 按使用方提供的样例表逐列落定；
- 用户可以在设置界面里增删类型、调整列名与字段映射；
- 存成 ``cert_profiles.json``，与 ``cert_scan_rules.json`` 同一范式。

判定流程：先用关键词给文本打分（最长关键词优先、命中数加权），
得分最高且不为零的类型即为该材料所属类型；都不命中时归入「通用」兜底档案。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

from loguru import logger

from fx_certscan.fields import FIELD_REGISTRY, FieldKind, field_label

__all__ = [
    "GENERIC_PROFILE_KEY",
    "CertColumn",
    "CertProfile",
    "ProfileSet",
    "builtin_profiles",
    "classify",
    "default_profile_set",
    "load_profiles",
    "profile_from_dict",
    "profile_to_dict",
    "save_profiles",
]

GENERIC_PROFILE_KEY = "generic"
"""兜底档案的键。任何材料归不到具体类型时都用它。"""


@dataclass(frozen=True, slots=True)
class CertColumn:
    """报表里的一列。"""

    header: str
    """列名（也是 Excel 表头）。"""

    field_key: str
    """取值字段键，对应 :data:`fx_certscan.fields.FIELD_REGISTRY`。"""

    width: int = 18
    """列宽。"""

    @property
    def kind(self) -> FieldKind:
        """该列字段的取值方式；未注册的字段按普通文本处理。"""
        spec = FIELD_REGISTRY.get(self.field_key)
        return spec.kind if spec is not None else FieldKind.TEXT

    def to_dict(self) -> dict[str, Any]:
        return {"header": self.header, "field_key": self.field_key, "width": self.width}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CertColumn:
        """从字典还原；缺字段时用字段键的显示名兜底，避免整份配置加载失败。"""
        key = str(raw.get("field_key", "")).strip()
        header = str(raw.get("header", "")).strip() or field_label(key)
        return cls(
            header=header,
            field_key=key,
            width=max(6, int(raw.get("width", 18) or 18)),
        )


@dataclass(frozen=True, slots=True)
class CertProfile:
    """一类证件的档案：如何认出它、以及它的报表长什么样。"""

    key: str
    """稳定标识，配置与文件名用它引用。"""

    name: str
    """类型名，也是输出文件名里的片段（如「身份证」）。"""

    columns: tuple[CertColumn, ...] = ()
    keywords: tuple[str, ...] = ()
    """判定关键词。命中越多、关键词越长，得分越高。"""

    enabled: bool = True
    is_generic: bool = False
    """是否为兜底档案。兜底不参与打分，只在没有类型命中时使用。"""

    def score(self, text: str) -> int:
        """
        该类型在给定文本上的得分。

        权重取关键词长度的平方：长关键词（「质量检查员」）是强证据，
        而「职称」「资格证」这类通用词单独出现不足以定性。用线性权重时
        多个通用词会叠加出高分，把具体类型挤下去。
        """
        if not self.enabled or self.is_generic:
            return 0
        total = 0
        for keyword in self.keywords:
            needle = keyword.strip()
            if needle and needle in text:
                total += len(needle) ** 2
        return total

    @property
    def field_keys(self) -> tuple[str, ...]:
        """
        该类型涉及的全部字段键（按列顺序、去重）。

        若列里只要了「有效期起止」中的一个或两个，就把「有效期限」也带上：
        身份证这类证件只在卡面写一个区间（``有效期限 2015.01.01-2035.01.01``），
        起止两列的值要靠拆分它得到，不抽它就会出现两列都空。
        """
        seen: dict[str, None] = {}
        for column in self.columns:
            seen.setdefault(column.field_key, None)
        if any(key in seen for key in ("valid_from", "valid_to")):
            seen.setdefault("valid_period", None)
        return tuple(seen)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "keywords": list(self.keywords),
            "enabled": self.enabled,
            "is_generic": self.is_generic,
            "columns": [column.to_dict() for column in self.columns],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CertProfile:
        columns = tuple(
            CertColumn.from_dict(item)
            for item in raw.get("columns", [])
            if isinstance(item, dict) and str(item.get("field_key", "")).strip()
        )
        keywords = tuple(
            str(item).strip() for item in raw.get("keywords", []) if str(item).strip()
        )
        return cls(
            key=str(raw.get("key", "")).strip() or "unnamed",
            name=str(raw.get("name", "")).strip() or "未命名类型",
            columns=columns,
            keywords=keywords,
            enabled=bool(raw.get("enabled", True)),
            is_generic=bool(raw.get("is_generic", False)),
        )


@dataclass
class ProfileSet:
    """一组证件类型档案，带分类入口。"""

    profiles: list[CertProfile] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._ensure_generic()

    def _ensure_generic(self) -> None:
        """保证始终存在兜底档案，否则未命中类型时无处可去。"""
        if self.generic is None:
            self.profiles.append(_generic_profile())

    @property
    def generic(self) -> CertProfile | None:
        for profile in self.profiles:
            if profile.is_generic:
                return profile
        return None

    @property
    def enabled_profiles(self) -> list[CertProfile]:
        """参与分类的档案（不含兜底与已停用的）。"""
        return [p for p in self.profiles if p.enabled and not p.is_generic]

    def by_key(self, key: str) -> CertProfile | None:
        for profile in self.profiles:
            if profile.key == key:
                return profile
        return None

    def classify(self, text: str) -> CertProfile:
        """
        判断材料属于哪一类证件。

        关键词得分最高者胜出；同分时用配置顺序（靠前的优先），
        因此用户可以把自己常用的类型排到前面。都不命中时返回兜底档案。
        """
        best: CertProfile | None = None
        best_score = 0
        for profile in self.enabled_profiles:
            score = profile.score(text)
            if score > best_score:
                best, best_score = profile, score
        if best is not None:
            return best
        return self.generic or _generic_profile()

    def to_json(self) -> str:
        return json.dumps(
            {
                "version": 1,
                "profiles": [profile.to_dict() for profile in self.profiles],
            },
            ensure_ascii=False,
            indent=2,
        )

    @classmethod
    def from_json(cls, text: str) -> ProfileSet:
        raw = json.loads(text)
        profiles = [
            CertProfile.from_dict(item)
            for item in raw.get("profiles", [])
            if isinstance(item, dict)
        ]
        return cls(profiles=profiles)


def _columns(*specs: tuple[str, str, int]) -> tuple[CertColumn, ...]:
    """按 ``(列名, 字段键, 列宽)`` 三元组快速建列定义。"""
    return tuple(CertColumn(header=header, field_key=key, width=width) for header, key, width in specs)


# --------------------------------------------------------------------------- #
# 内置档案（列顺序严格照使用方给的样例表）
# --------------------------------------------------------------------------- #


def _id_card_profile() -> CertProfile:
    """
    身份证：7 列，照 ``身份证.xlsx``。

    关键词刻意不含裸的「身份证」：建造师证、职称证里都有「身份证号」这一栏，
    用「身份证」会让那些证件被误判成本人身份证。
    """
    return CertProfile(
        key="id_card",
        name="身份证",
        keywords=("居民身份证", "公民身份号码", "签发机关", "签发机关："),
        columns=_columns(
            ("姓名", "name", 12),
            ("性别", "gender", 8),
            ("身份证号", "id_card", 24),
            ("出生日期", "birth_date", 14),
            ("住址", "address", 34),
            ("有效期起始日期", "valid_from", 16),
            ("有效期截止日期", "valid_to", 16),
        ),
    )


def _builder_profile() -> CertProfile:
    """建造师证：12 列，照 ``建造师证.xlsx``。"""
    return CertProfile(
        key="builder",
        name="建造师证",
        keywords=("建造师", "注册证书", "注册编号", "聘用企业", "注册专业"),
        columns=_columns(
            ("姓名", "name", 12),
            ("性别", "gender", 8),
            ("出生日期", "birth_date", 14),
            ("身份证号", "id_card", 24),
            ("证书名称", "cert_name", 30),
            ("注册编号", "cert_no", 22),
            ("聘用企业", "employer", 34),
            ("注册专业", "major", 22),
            ("有效期起始日期", "valid_from", 16),
            ("有效期终止日期", "valid_to", 16),
            ("使用有效期起始日期", "use_valid_from", 18),
            ("使用有效期终止日期", "use_valid_to", 18),
        ),
    )


def _title_profile() -> CertProfile:
    """
    职称证：8 列，照 ``职称证.xlsx``。

    关键词刻意**不含**泛化的「资格证」：安全生产管理资格证、职业资格证都带这三个字，
    但它们不是职称证。宁可让这类材料落到「通用」表，也不要错归到职称证里。
    """
    return CertProfile(
        key="professional_title",
        name="职称证",
        keywords=("职称", "专业技术资格", "专业技术职务", "评审委员会", "职称证书"),
        columns=_columns(
            ("姓名", "name", 12),
            ("性别", "gender", 8),
            ("身份证号", "id_card", 24),
            ("专业", "major", 20),
            ("职称名称", "title", 20),
            ("授予时间", "grant_date", 16),
            ("编号", "cert_no", 22),
            ("有效期限", "valid_period", 20),
        ),
    )


def _inspector_profile() -> CertProfile:
    """质检员证：8 列，照 ``质检员证.xlsx``。"""
    return CertProfile(
        key="inspector",
        name="质检员证",
        keywords=("质量检查员", "质检员", "职业培训", "住建行业技能"),
        columns=_columns(
            ("姓名", "name", 12),
            ("身份证号", "id_card", 24),
            ("专业", "major", 20),
            ("工作单位", "employer", 34),
            ("发证日期", "issue_date", 16),
            ("编号", "cert_no", 22),
            ("有效期限", "valid_period", 20),
            ("到期日期", "valid_to", 16),
        ),
    )


def _social_insurance_profile() -> CertProfile:
    """参保证明：缴费明细型材料，列与其他证件不同。

    「缴费月份」和「缺失月份」不放在这里。它们来自有效期核对，
    写信息表时由报表层追加，避免被当成要从证件标签上抽取的字段。
    """
    return CertProfile(
        key="social_insurance",
        name="参保证明",
        keywords=("参保证明", "社会保险", "养老保险", "医疗保险", "缴费记录"),
        columns=_columns(
            ("姓名", "name", 12),
            ("身份证号", "id_card", 24),
            ("参保单位", "employer", 34),
        ),
    )


def _generic_profile() -> CertProfile:
    """兜底：15 列，照 ``通用-需增加提取信息.xlsx``。"""
    return CertProfile(
        key=GENERIC_PROFILE_KEY,
        name="通用",
        is_generic=True,
        columns=_columns(
            ("姓名", "name", 12),
            ("性别", "gender", 8),
            ("出生日期", "birth_date", 14),
            ("身份证号", "id_card", 24),
            ("住址", "address", 28),
            ("证书名称", "cert_name", 32),
            ("注册编号\\编号\\证号", "cert_no", 24),
            ("聘用企业\\工作单位\\企业名称", "employer", 32),
            ("注册专业\\专业", "major", 22),
            ("职务", "position", 14),
            ("有效期起始日期", "valid_from", 16),
            ("有效期终止日期", "valid_to", 16),
            ("使用有效期起始日期", "use_valid_from", 18),
            ("使用有效期终止日期", "use_valid_to", 18),
            ("使用年限", "valid_period", 14),
        ),
    )


def builtin_profiles() -> list[CertProfile]:
    """内置档案，顺序即分类优先级。"""
    return [
        _builder_profile(),
        _id_card_profile(),
        _title_profile(),
        _inspector_profile(),
        _social_insurance_profile(),
        _generic_profile(),
    ]


def default_profile_set() -> ProfileSet:
    """默认档案集合。"""
    return ProfileSet(profiles=builtin_profiles())


def classify(text: str, profile_set: ProfileSet | None = None) -> CertProfile:
    """把识别文本归类到某类证件（便捷入口）。"""
    return (profile_set or default_profile_set()).classify(text)


# --------------------------------------------------------------------------- #
# 存取
# --------------------------------------------------------------------------- #


def profile_to_dict(profile: CertProfile) -> dict[str, Any]:
    """档案 → 字典（供界面与文件共用）。"""
    return profile.to_dict()


def profile_from_dict(raw: dict[str, Any]) -> CertProfile:
    """字典 → 档案。"""
    return CertProfile.from_dict(raw)


def load_profiles(path: Path) -> ProfileSet:
    """从 JSON 读取类型档案；文件缺失或损坏时退回内置默认。"""
    if not path.is_file():
        return default_profile_set()
    try:
        return ProfileSet.from_json(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取证件类型档案失败，使用内置默认: {} ({})", path, exc)
        return default_profile_set()


def save_profiles(path: Path, profile_set: ProfileSet) -> None:
    """把类型档案写回 JSON；父目录不存在时自动创建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(profile_set.to_json() + "\n", encoding="utf-8")


def with_columns(profile: CertProfile, columns: Iterable[CertColumn]) -> CertProfile:
    """返回替换了列定义的档案（设置界面保存时用）。"""
    return replace(profile, columns=tuple(columns))


def group_columns_by_kind(profile: CertProfile) -> Sequence[tuple[FieldKind, list[CertColumn]]]:
    """按取值方式分组，便于界面提示「这一列是日期/身份证号」。"""
    groups: dict[FieldKind, list[CertColumn]] = {}
    for column in profile.columns:
        groups.setdefault(column.kind, []).append(column)
    return list(groups.items())
