"""从证件识别文本中抽取结构化字段（姓名、身份证号、编号、有效期…）。

与「判定有效期」是两件事：判定只关心到期日，抽取要为数据源准备整行信息。
所以这里不复用规则引擎，而是按**标签 → 值**取数：

1. 字段注册表 :data:`FIELD_REGISTRY` 定义「字段键 + 显示名 + 同义词」；
2. 同义词按长度降序匹配，并且检查前文——「使用有效期」不能落到「有效期」；
3. 字间距拆开的标签先拼回，值优先取标签右侧的框，再退到下一行，
   仍没有时取右上方、与标签还有垂直重叠的那个框（值写在横线上方）；
4. 身份证号印在卡面上就保留。校验位只决定能不能据此推导性别和出生日期。

抽不到就是空串，由报表留空，绝不写占位符——这些值会被直接复制进数据源。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from loguru import logger

from fx_certscan.dates import extract_date_hits, normalize_text
from fx_certscan.line_layout import ArrangedText, arrange_lines
from fx_certscan.types import OcrLine, Rect

__all__ = [
    "DATE_RANGE_SEPARATOR_RE",
    "ExtractedFields",
    "FieldKind",
    "FieldSpec",
    "FIELD_REGISTRY",
    "ID_CARD_PATTERN",
    "extract_fields",
    "field_label",
    "find_labeled_value",
    "id_card_birth_date",
    "id_card_gender",
    "is_valid_id_card",
    "split_date_range",
]


class FieldKind(str, Enum):
    """字段取值方式。决定如何清洗已抽出的原文。"""

    TEXT = "text"
    """原样保留（证件名称、单位、专业等）。"""

    ID_CARD = "id_card"
    """身份证号：去空格、校正 X 大小写、校验位不过则留空。"""

    DATE = "date"
    """单个日期：写成 ``yyyy-mm-dd``。"""

    DATE_RANGE = "date_range"
    """日期区间：拆成起止两个日期（``A 至 B`` / ``A-B``）。"""

    PERIOD_TEXT = "period_text"
    """期限文字：「长期」「5 年」这类，保留原文不做日期解析。"""


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """一个字段的定义。"""

    key: str
    """字段键，报表列与配置文件用它引用字段（稳定，不随界面文案变化）。"""

    label: str
    """显示名，也是导出表头默认文字。"""

    kind: FieldKind = FieldKind.TEXT
    synonyms: tuple[str, ...] = ()
    """标签同义词（不含默认的 :attr:`label`，取用时自动并入）。"""

    reject_prefixed: bool = True
    """
    是否拒绝被限定语修饰的标签（默认拒绝）。

    「使用有效期至」里的「有效期至」不能被当成普通有效期，
    因此普通字段要拒绝带「使用/注册」前缀的命中；
    而「使用有效期」这类字段本身就是完整标签，设 ``False``。
    """

    @property
    def all_synonyms(self) -> tuple[str, ...]:
        """默认标签 + 显式同义词，按长度降序——长标签先匹配，避免被短标签截断。"""
        return tuple(sorted({self.label, *self.synonyms}, key=len, reverse=True))


FIELD_REGISTRY: dict[str, FieldSpec] = {
    spec.key: spec
    for spec in (
        FieldSpec("name", "姓名", FieldKind.TEXT, ("参保人姓名", "持证人", "姓 名")),
        FieldSpec("gender", "性别"),
        FieldSpec("birth_date", "出生日期", FieldKind.DATE, ("出生年月", "出生日期", "出生")),
        FieldSpec(
            "id_card",
            "身份证号",
            FieldKind.ID_CARD,
            ("公民身份号码", "社会保障号码", "社保号码", "身份证号码", "证件号码", "身份证件号码"),
        ),
        FieldSpec("address", "住址", FieldKind.TEXT, ("地址", "家庭住址", "居住地址")),
        FieldSpec(
            "cert_name",
            "证书名称",
            FieldKind.TEXT,
            ("证件名称", "证书全称", "资格证书名称"),
        ),
        FieldSpec(
            "cert_no",
            "注册编号",
            FieldKind.TEXT,
            ("证书编号", "注册号", "编号", "证号", "证书号码", "注册证书编号", "管理号", "证书"),
        ),
        FieldSpec(
            "employer",
            "聘用企业",
            FieldKind.TEXT,
            ("工作单位", "企业名称", "聘用单位", "所在单位", "单位名称", "服务单位", "参保单位"),
        ),
        FieldSpec(
            "major",
            "注册专业",
            FieldKind.TEXT,
            ("专业系列", "专业名称", "专业", "从事专业", "注册专业类别", "执业专业"),
        ),
        FieldSpec("title", "职称名称", FieldKind.TEXT, ("职称", "专业技术职务", "资格名称")),
        FieldSpec("position", "职务", FieldKind.TEXT, ("岗位", "担任职务")),
        FieldSpec("issue_date", "发证日期", FieldKind.DATE, ("签发日期", "颁发日期", "发证时间")),
        FieldSpec("grant_date", "授予时间", FieldKind.DATE, ("授予日期", "评审时间")),
        FieldSpec(
            "valid_from",
            "有效期起始日期",
            FieldKind.DATE,
            ("有效期自", "有效起始日期", "起始日期", "生效日期"),
        ),
        FieldSpec(
            "valid_to",
            "有效期终止日期",
            FieldKind.DATE,
            ("有效期至", "有效期截止日期", "有效期限至", "截止日期", "到期日期"),
        ),
        FieldSpec(
            "use_valid_from",
            "使用有效期起始日期",
            FieldKind.DATE,
            ("使用有效期自", "使用起始日期", "使用有效期"),
            reject_prefixed=False,
        ),
        FieldSpec(
            "use_valid_to",
            "使用有效期终止日期",
            FieldKind.DATE,
            ("使用有效期至", "使用截止日期"),
            reject_prefixed=False,
        ),
        FieldSpec(
            "valid_period",
            "有效期限",
            FieldKind.PERIOD_TEXT,
            ("有效期", "使用年限", "有效年限"),
        ),
    )
}

_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "valid_period": ("valid_from", "valid_to"),
}
"""一个标签供出两个字段的情况。

身份证写「有效期限 2015.01.01-2035.01.01」，一张表要的是起止两列；
抽完「有效期限」后把区间拆给起止字段，避免让用户再手工拆一遍。
"""

_FIELD_PREFIXES: tuple[str, ...] = (
    "使用",
    "注册",
    "执业",
    "证书",
)
"""
限定语前缀。

「使用有效期」与「有效期」是两个不同字段：匹配「有效期」时必须确认前面
没有「使用」，否则会把使用有效期写进证件有效期，造成数据串列。
"""

_active_registry: ContextVar[Mapping[str, FieldSpec] | None] = ContextVar(
    "fx_certscan_field_registry",
    default=None,
)
"""一次抽取使用的字段表。未设置时用内置 :data:`FIELD_REGISTRY`。"""


def _active_specs() -> Mapping[str, FieldSpec]:
    """当前抽取使用的字段表；调用方没有传入时就是内置注册表。"""
    current = _active_registry.get()
    return FIELD_REGISTRY if current is None else current


def _all_labels() -> tuple[str, ...]:
    """当前字段表里的全部标签与同义词，长的在前，避免短标签截断长标签。"""
    labels: set[str] = set()
    for spec in _active_specs().values():
        labels.update(spec.all_synonyms)
    return tuple(sorted(labels, key=len, reverse=True))


@dataclass
class ExtractedFields:
    """一份材料抽出的一组字段值（键为 :data:`FIELD_REGISTRY` 的 key）。"""

    values: dict[str, str] = field(default_factory=dict)
    """字段键 → 已清洗的文本。空串表示未抽到；不写入不存在的键。"""

    source_text: dict[str, str] = field(default_factory=dict)
    """字段键 → 命中的原始片段，便于人工核对抽得对不对。"""

    def get(self, key: str, default: str = "") -> str:
        """取字段值；未抽到时返回 ``default``。"""
        return self.values.get(key, default)

    def as_row(self, keys: Sequence[str]) -> list[str]:
        """按给定字段键顺序输出一行值，供写入 Excel。"""
        return [self.get(key) for key in keys]

    def filled_count(self) -> int:
        """抽到值的字段数，用于判断这份材料信息是否可用。"""
        return sum(1 for value in self.values.values() if value)

    def has_any(self) -> bool:
        return self.filled_count() > 0


ID_CARD_PATTERN = re.compile(r"(?<!\d)(\d{17}[\dXx])(?![\dXx])")
"""18 位身份证号。15 位老号不参与派生，避免误算出生日期。"""

_ID_WEIGHTS: tuple[int, ...] = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_CODES = "10X98765432"

DATE_RANGE_SEPARATOR_RE = re.compile(r"[至到\-—–－~～]|－|—")
"""区间分隔符，与日期抽取里用的保持一致。"""

_DATE_LIKE_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*[，,]?\s*[年\-./．]\s*(\d{1,2})\s*[，,]?\s*[月\-./．]\s*(\d{1,2})\s*日?"
)
"""把 ``2029年12月31日`` / ``2029-12-31`` 这类写法统一成日期。"""

_COLON_RE = re.compile(r"^[\s:：、,，.。]+")
"""标签与值之间的分隔符（含全角冒号）。"""

_COLON_CHARS_RE = re.compile(r"[:：]")
"""行内是否出现冒号——用于区分「标签:值」与纯标题行。"""

_TITLE_LINE_MAX_LEN = 24
"""证件标题行的长度上限（如「一级建造师注册证书」）。"""

_REJECT_CONTINUATION: dict[str, tuple[str, ...]] = {
    "出生": ("地点", "地", "于"),
    "参保单位": ("编号",),
}
"""短标签后面若是这些字，就不是该字段。``出生地点``、``参保单位编号`` 都要避开。"""

_BLANK_VALUE_RE = re.compile(r"^[\s:：！!？?、,，.。；;]+$")
"""标签和值之间只剩标点时，视为没有同行值（``工作单位！`` 是冒号被认错）。"""

_EMBEDDED_PERIOD_RE = re.compile(r"[（(]\s*有效期\s*[:：][^)）]*[)）]?")
"""注册专业后面括号里的有效期，专业名称本身不保留这段。"""

_YEAR_TERM_RE = re.compile(r"有效期\s*(\d{1,2})\s*年")
"""「本资格证书有效期5年」这种条款，不是一个带冒号的标签。"""

_COMPANY_RE = re.compile(r"[\u4e00-\u9fff]{2,30}有限公司")
"""参保证明脚注里的单位名称。"""

_RANGE_TOKEN_RE = re.compile(r"^[至到\-—–－~～]+$")

_PERSON_NAME_RE = re.compile(r"^[\u4e00-\u9fff·]{1,8}$")

_BARE_LABELS: dict[str, tuple[str, ...]] = {
    "name": ("姓名", "名"),
    "gender": ("别",),
}
"""整框只有这些字时也算标签。OCR 有时把「姓」丢掉，只剩下「名」；「性」并进左边的框后，性别只剩「别：男」。"""


def _is_title_line(text: str) -> bool:
    """
    这一行是否是证件标题（而不是「标签：值」）。

    标题行的特征：没有冒号、较短、并且以「证书 / 证明 / 合格证 / 资格证」等
    结尾。这类行里的「职称」「证书」「专业」都不是字段标签，必须先整体排除，
    否则「职称证书」会被拆成「职称 = 证书」。
    """
    if _COLON_CHARS_RE.search(text):
        return False
    stripped = text.strip()
    if not stripped or len(stripped) > _TITLE_LINE_MAX_LEN:
        return False
    return any(stripped.endswith(suffix) for suffix in _TITLE_SUFFIXES)


_TITLE_SUFFIXES: tuple[str, ...] = (
    "证书",
    "证明",
    "合格证",
    "资格证",
    "登记证",
    "身份证",
    "执业证",
    "许可证",
    "执照",
    "凭证",
)


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def field_label(key: str) -> str:
    """字段键的显示名；未注册的键原样返回，便于容错。"""
    spec = FIELD_REGISTRY.get(key)
    return spec.label if spec is not None else key


def is_valid_id_card(value: str) -> bool:
    """校验 18 位身份证的校验位。"""
    text = re.sub(r"\s+", "", value or "").upper()
    if len(text) != 18 or not text[:17].isdigit() or text[-1] not in "0123456789X":
        return False
    total = sum(int(digit) * weight for digit, weight in zip(text[:17], _ID_WEIGHTS))
    return _ID_CHECK_CODES[total % 11] == text[-1]


def id_card_birth_date(value: str) -> date | None:
    """从身份证号取出生日期；号码或日期非法时返回 ``None``。"""
    text = re.sub(r"\s+", "", value or "").upper()
    if not is_valid_id_card(text):
        return None
    try:
        return date(int(text[6:10]), int(text[10:12]), int(text[12:14]))
    except ValueError:
        return None


def id_card_gender(value: str) -> str:
    """从身份证号取性别（第 17 位奇数为男）；号码非法时返回空串。"""
    text = re.sub(r"\s+", "", value or "").upper()
    if not is_valid_id_card(text):
        return ""
    return "男" if int(text[16]) % 2 == 1 else "女"


def _clean_value(raw: str) -> str:
    """去掉标签后残留的冒号、顿号与首尾空白。"""
    return _COLON_RE.sub("", raw).strip()


def _normalized_lines(lines: Iterable[OcrLine]) -> list[OcrLine]:
    """统一做文本归一化，保持行对象与坐标不变。"""
    return [
        OcrLine(text=normalize_text(line.text), score=line.score, rect=line.rect)
        for line in lines
    ]


def _has_prefix_before(text: str, start: int, synonym: str) -> bool:
    """
    ``text[start:start+len(synonym)]`` 之前是否紧邻限定语（使用 / 注册…）。

    「使用有效期至」中的「有效期至」不应被当作普通有效期。
    """
    before = text[max(0, start - 2) : start]
    return any(before.endswith(prefix) for prefix in _FIELD_PREFIXES)


def _swallowed_by_longer_label(text: str, index: int, synonym: str) -> bool:
    """
    该位置的短标签是否其实是更长标签的开头。

    「有效期至」里的「有效期」被短标签命中时，值会变成「至:2029年12月31日」，
    既污染「有效期限」列，又让人以为原始文本就是这样写的。
    """
    for longer in _all_labels():
        if len(longer) <= len(synonym):
            continue
        if longer.startswith(synonym) and text.startswith(longer, index):
            return True
    return False


def _find_in_text(
    text: str,
    synonyms: Sequence[str],
    *,
    reject_prefixes: bool,
) -> tuple[str, int] | None:
    """
    在一行文本里找可用的标签命中，返回 ``(同义词, 标签结束下标)``。

    三个排除条件依次是：被「使用/注册」等限定语修饰、其实是更长标签的前缀、
    以及**落在更长标签内部**（「身份证号」里的「证号」就是这种，命中它会把
    身份证号写进证书编号列）。
    """
    for synonym in synonyms:
        search_from = 0
        while True:
            index = text.find(synonym, search_from)
            if index < 0:
                break
            end = index + len(synonym)
            search_from = index + 1
            if reject_prefixes and _has_prefix_before(text, index, synonym):
                continue
            if _swallowed_by_longer_label(text, index, synonym):
                continue
            if _inside_longer_label(text, index, synonym):
                continue
            if _rejected_continuation(text, end, synonym):
                continue
            if not _is_anchored_label(text, index, end):
                continue
            return synonym, end
    return None


def _is_anchored_label(text: str, index: int, end: int) -> bool:
    """
    标签要么在行首，要么紧跟着冒号。

    「明持证人已履行」里的「持证人」夹在句子中间，后面也没有冒号，
    取它会把说明文字写进姓名。
    """
    if text[:index].strip() == "":
        return True
    return text[end:].lstrip().startswith((":", "："))


def _rejected_continuation(text: str, end: int, synonym: str) -> bool:
    """短标签被更具体的词接上时放弃，例如「出生」后面是「地点」。"""
    tails = _REJECT_CONTINUATION.get(synonym, ())
    rest = text[end:]
    return any(rest.startswith(tail) for tail in tails)


def _inside_longer_label(text: str, index: int, synonym: str) -> bool:
    """
    命中处是否被某个更长标签**包裹**。

    「身份证号：…」里的「证号」命中后，值会是「码：…」，把身份证号写进
    证书编号列。判断依据：存在一个更长标签，其出现位置覆盖当前命中区间。
    """
    end = index + len(synonym)
    for longer in _all_labels():
        if len(longer) <= len(synonym):
            continue
        search_from = 0
        while True:
            found = text.find(longer, search_from)
            if found < 0:
                break
            if found <= index and end <= found + len(longer):
                return True
            search_from = found + 1
    return False


def _spaceless_positions(text: str) -> tuple[str, list[int]]:
    """
    返回「去空格后的文本」与「每个字符在原文中的下标」。

    这样既能匹配 ``性 别`` 这种被拆开的标签，又能回到原文切出标签后的值。
    """
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            continue
        chars.append(char)
        positions.append(index)
    return "".join(chars), positions


def find_labeled_value(
    lines: Sequence[OcrLine],
    synonyms: Sequence[str],
    *,
    reject_prefixes: bool = True,
) -> tuple[str, str] | None:
    """
    在若干 OCR 行里找「标签 + 值」。

    Args:
        lines: 已归一化的行。
        synonyms: 标签同义词，**应按长度降序**传入。
        reject_prefixes: 是否拒绝被「使用/注册」等限定语修饰的标签。

    Returns:
        ``(值, 原始片段)``；找不到返回 ``None``。
    """
    for line in lines:
        located = _locate_in_line(line.text, synonyms, reject_prefixes=reject_prefixes)
        if located is None:
            continue
        value_end, _matched = located
        value = _clean_value(line.text[value_end:])
        if value:
            return value, line.text
    return None


def _neighbor_below_value(
    lines: Sequence[OcrLine],
    line: OcrLine,
    synonyms: Sequence[str],
) -> str:
    """
    标签行没有值时，取正下方紧邻的那一行。

    只看与标签同一列、距离不超过约一行半的框。最近的一行若是另一个字段的标签，
    就停住：再往下的内容属于那个字段，例如「姓名」下面的「专业」和身份证号。
    """
    height = max(line.rect.height, 16.0)
    nearest: OcrLine | None = None
    best_gap = float("inf")
    for other in lines:
        if other is line or not _shares_label_column(line, other):
            continue
        gap = other.rect.top - line.rect.bottom
        if gap < 0 or gap > max(height * 1.6, 20.0):
            continue
        if any(synonym in other.text for synonym in synonyms):
            continue
        if gap < best_gap:
            nearest, best_gap = other, gap
    if nearest is None or _is_title_line(nearest.text) or _box_is_label(nearest.text):
        return ""
    return _clean_value(nearest.text)


def _shares_label_column(label: OcrLine, other: OcrLine) -> bool:
    """两个框是否落在同一列：对方不在标签左侧，也不远到下一栏。"""
    height = max(label.rect.height, 16.0)
    if other.rect.right < label.rect.left - height * 0.4:
        return False
    return other.rect.left <= label.rect.right + height * 8


def _locate_in_line(
    text: str,
    synonyms: Sequence[str],
    *,
    reject_prefixes: bool,
) -> tuple[int, str] | None:
    """
    在一行里定位标签，返回 ``(标签结束的原文下标, 命中的同义词)``。

    做两件事：
    1. 去空格后再匹配，兼容 OCR 把「性 别」拆成两段的情况；
    2. 把标签结束位置映射回原文下标，供调用方切出「标签之后的值」。
    """
    squashed, positions = _spaceless_positions(text)
    located = _find_in_text(squashed, synonyms, reject_prefixes=reject_prefixes)
    if located is None:
        return None
    synonym, squashed_end = located
    if squashed_end <= 0 or squashed_end > len(positions):
        return None
    return positions[squashed_end - 1] + 1, synonym


def _find_label_line(
    lines: Sequence[OcrLine],
    synonyms: Sequence[str],
    *,
    reject_prefixes: bool,
) -> tuple[str, str, OcrLine] | None:
    """找标签行，并连带返回「同行值（可能为空）」。标题行不参与匹配。"""
    for line in lines:
        if _is_title_line(line.text):
            continue
        located = _locate_in_line(line.text, synonyms, reject_prefixes=reject_prefixes)
        if located is None:
            continue
        value_end, synonym = located
        return synonym, _clean_value(line.text[value_end:]), line
    return None


# --------------------------------------------------------------------------- #
# 值的清洗
# --------------------------------------------------------------------------- #


def _first_date_in(text: str) -> str:
    """取文本里第一个日期并写成 ``yyyy-mm-dd``；没有则返回空串。"""
    match = _DATE_LIKE_RE.search(text or "")
    if match is None:
        return ""
    try:
        value = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return ""
    return value.isoformat()


def split_date_range(text: str) -> tuple[str, str]:
    """
    把日期区间拆成 ``(起始, 终止)``。

    支持 ``2020-05-01 至 2025-05-01``、``2020年5月1日-2025年5月1日``；
    只有一个日期时按「终止」处理（证件上单写的日期多是到期日）；
    「长期 / 永久」这类写法原样落到终止位，起始留空。
    """
    source = text or ""
    matches = list(_DATE_LIKE_RE.finditer(source))
    if len(matches) >= 2:
        return _first_date_in(matches[0].group(0)), _first_date_in(matches[1].group(0))
    if len(matches) == 1:
        return "", _first_date_in(matches[0].group(0))
    if any(word in source for word in ("长期", "永久", "无固定期限")):
        return "", "长期"
    return "", ""


def _normalize_id_card(text: str) -> str:
    """
    从文本里挑出 18 位身份证号。

    校验位正确的优先。校验失败仍返回卡面上的号码——这些值要抄进数据源，
    空着会被当成没识别到。性别和出生日期仍只在校验通过时才推导。
    """
    compact = re.sub(r"(?<=[\dXx])\s+(?=[\dXx])", "", text or "")
    first = ""
    for match in ID_CARD_PATTERN.finditer(compact.upper()):
        candidate = match.group(1)
        if is_valid_id_card(candidate):
            return candidate
        if not first:
            first = candidate
    return first


def _clean_by_kind(raw: str, kind: FieldKind) -> str:
    """按字段类型清洗已抽出的原文。"""
    if kind is FieldKind.ID_CARD:
        return _normalize_id_card(raw)
    if kind is FieldKind.DATE:
        return _first_date_in(raw)
    if kind is FieldKind.DATE_RANGE:
        start, end = split_date_range(raw)
        return f"{start}~{end}".strip("~") if (start or end) else ""
    return raw.strip()

# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #


def extract_fields(
    lines: Sequence[OcrLine],
    *,
    keys: Sequence[str] | None = None,
    registry: Mapping[str, FieldSpec] | None = None,
) -> ExtractedFields:
    """
    从一份材料的 OCR 行中抽取字段。

    Args:
        lines: OCR 行（含坐标）。纯文本行坐标可为 0，纵向相邻判定会退化但仍有值。
        keys: 只抽这些字段键；``None`` 表示抽当前字段表的全部字段。
        registry: 字段表。``None`` 用内置 :data:`FIELD_REGISTRY`；
            设置界面保存的规则由调用方传入，这样同义词不必写死在代码里。

    Returns:
        :class:`ExtractedFields`。未抽到的字段不出现在 ``values`` 里。
    """
    token = _active_registry.set(registry if registry is not None else FIELD_REGISTRY)
    try:
        return _extract_fields(lines, keys)
    finally:
        _active_registry.reset(token)


def _extract_fields(
    lines: Sequence[OcrLine],
    keys: Sequence[str] | None,
) -> ExtractedFields:
    """在已设置的字段表上抽取。标签匹配都读这份表，而不是模块级缓存。"""
    specs = _active_specs()
    normalized = _normalized_lines(lines)
    arranged = arrange_lines(normalized, _all_labels())
    wanted = list(keys) if keys is not None else list(specs)

    result = ExtractedFields()
    for key in wanted:
        spec = specs.get(key)
        if spec is None:
            logger.debug("未知字段键，已跳过: {}", key)
            continue
        found = _extract_one(spec, arranged)
        if found is None:
            continue
        value, raw = found
        if value:
            result.values[key] = value
            result.source_text[key] = raw
    _fill_derived_fields(result, arranged.lines, wanted=wanted)
    return result


def _extract_one(spec: FieldSpec, arranged: ArrangedText) -> tuple[str, str] | None:
    """
    抽单个字段。

    取值顺序：标签同一框里的文字、同一行右侧的框、紧挨着的下一行、
    右上方仍与标签垂直重叠的框。下一行若是另一个字段的标签，跳过，
    避免「姓名」正下方的「专业：」把人名挤掉。
    日期类字段还会把后面单独成框的「至 / 终止日期」拼回来。

    Returns:
        ``(清洗后的值, 触发命中的原始行)``。原始行含标签本身，
        用户看到「姓名：张三」就能立刻判断抽得对不对。
    """
    lines = arranged.lines
    synonyms = spec.all_synonyms
    located = _find_label_line(lines, synonyms, reject_prefixes=spec.reject_prefixed)
    if located is None:
        located = _find_bare_label(spec, arranged)
    if located is None:
        return None
    _synonym, inline_value, label_line = located
    raw = "" if _is_blank_value(inline_value) else inline_value
    anchor = label_line.rect
    if not raw:
        mate = _value_box_on_the_right(arranged, label_line)
        if mate is not None:
            raw = _clean_value(mate.text)
            anchor = mate.rect
        else:
            raw = _neighbor_below_value(lines, label_line, synonyms)
    if _is_blank_value(raw):
        above = _value_box_above_right(arranged, label_line)
        if above is not None:
            raw = _clean_value(above.text)
            anchor = above.rect
    if spec.kind is FieldKind.ID_CARD:
        raw = _extend_id_digits(raw, label_line, arranged)
    if spec.kind in {FieldKind.DATE, FieldKind.DATE_RANGE, FieldKind.PERIOD_TEXT}:
        raw = _extend_date_context(raw, label_line, lines)
    if spec.key == "address":
        raw = _append_wrapped_address(raw, anchor, lines)
    if _is_blank_value(raw):
        return None
    if spec.key == "name" and _compact(label_line.text).startswith("名") and not _compact(
        label_line.text
    ).startswith("姓名"):
        if _PERSON_NAME_RE.fullmatch(raw.strip()) is None:
            return None
    value = _polish_field(spec.key, _clean_by_kind(raw, spec.kind))
    if not value:
        return None
    source = label_line.text if raw in label_line.text else f"{label_line.text} {raw}"
    return value, source


def _fill_derived_fields(
    result: ExtractedFields,
    lines: Sequence[OcrLine],
    *,
    wanted: Sequence[str] | None = None,
) -> None:
    """
    用已抽到的字段补齐派生字段，不覆盖原有值。

    1. 「有效期限」里的区间拆给起止两列；
    2. 「使用有效期」只有起始日写在标签行时，把下一行的终止日补上；
    3. 「有效期 5 年」配上发证日期，推算出到期日；
    4. 标题行（可含上一行的证种说明）作为证书名称；
    5. 参保证明脚注里的「单位名称为」补参保单位；
    6. 只有校验位通过的身份证号才推导性别和出生日期。

    ``wanted`` 给出时，只补其中确实需要的字段。
    """
    allowed = set(wanted) if wanted is not None else None
    _spread_period(result, allowed=allowed)
    _fill_use_valid_to(result, allowed=allowed)
    _fill_year_term(result, lines, allowed=allowed)
    _fill_cert_name(result, lines, allowed=allowed)
    _fill_employer_from_footnote(result, lines, allowed=allowed)
    id_card = result.get("id_card")
    if not id_card or not is_valid_id_card(id_card):
        return
    if not result.get("gender") and _wants("gender", allowed):
        gender = id_card_gender(id_card)
        if gender:
            result.values["gender"] = gender
            result.source_text.setdefault("gender", "由身份证号推导")
    if not result.get("birth_date") and _wants("birth_date", allowed):
        birth = id_card_birth_date(id_card)
        if birth is not None:
            result.values["birth_date"] = birth.isoformat()
            result.source_text.setdefault("birth_date", "由身份证号推导")


def _wants(key: str, allowed: set[str] | None) -> bool:
    """该字段是否在本次抽取范围内。"""
    return allowed is None or key in allowed


def _fill_cert_name(
    result: ExtractedFields,
    lines: Sequence[OcrLine],
    *,
    allowed: set[str] | None = None,
) -> None:
    """
    用证件标题行补齐「证书名称」。

    证件名称写在标题里（居中、无冒号），不会写成「证书名称：X」。
    只有标题行同时是已注册标签集合之外的内容时才算数，避免把
    「职称证书」这类纯分类标题当成具体名称。
    """
    if not _wants("cert_name", allowed) or result.get("cert_name"):
        return
    labels = set(_all_labels())
    ordered = list(lines)
    for index, line in enumerate(ordered):
        text = line.text.strip()
        if not _is_title_line(text) or text in labels:
            continue
        title = text
        if index > 0:
            previous = ordered[index - 1]
            gap = line.rect.top - previous.rect.bottom
            if _is_heading_fragment(previous.text) and gap < max(line.rect.height * 2.5, 36.0):
                title = previous.text.strip() + title
        result.values["cert_name"] = title
        result.source_text["cert_name"] = title
        return


def _is_heading_fragment(text: str) -> bool:
    """标题上方那一行证种说明，例如「建筑施工企业项目负责人」。"""
    if _COLON_CHARS_RE.search(text):
        return False
    stripped = text.strip()
    if not stripped or len(stripped) > 20:
        return False
    cjk = sum(1 for char in stripped if "\u4e00" <= char <= "\u9fff")
    if cjk < max(2, int(len(stripped) * 0.8)):
        return False
    compact = _compact(stripped)
    return not any(compact == label or compact.startswith(label) for label in _all_labels())


def _spread_period(result: ExtractedFields, *, allowed: set[str] | None = None) -> None:
    """把「有效期限」中的区间拆进起止字段（不覆盖已有值）。"""
    raw = result.get("valid_period")
    if not raw:
        return
    start, end = split_date_range(raw)
    for key, value in (("valid_from", start), ("valid_to", end)):
        if not value or result.get(key) or not _wants(key, allowed):
            continue
        result.values[key] = value
        result.source_text[key] = f"由「有效期限」拆分：{raw}"


def _fill_use_valid_to(result: ExtractedFields, *, allowed: set[str] | None) -> None:
    """「使用有效期：起始日」的下一行若还有终止日，补到使用有效期终止。"""
    if result.get("use_valid_to") or not _wants("use_valid_to", allowed):
        return
    source = result.source_text.get("use_valid_from", "")
    found: list[str] = []
    for match in _DATE_LIKE_RE.finditer(source):
        iso = _first_date_in(match.group(0))
        if iso and iso not in found:
            found.append(iso)
    start = result.get("use_valid_from")
    end = next((item for item in found if item != start), "")
    if not end:
        return
    result.values["use_valid_to"] = end
    result.source_text["use_valid_to"] = f"由使用有效期拆分：{source}"


def _fill_year_term(
    result: ExtractedFields,
    lines: Sequence[OcrLine],
    *,
    allowed: set[str] | None,
) -> None:
    """「有效期 5 年」写成期限；有发证日期时推算到期日。"""
    if _wants("valid_period", allowed) and not result.get("valid_period"):
        for line in lines:
            if _is_title_line(line.text):
                continue
            match = _YEAR_TERM_RE.search(line.text)
            if match is None:
                continue
            result.values["valid_period"] = f"{match.group(1)}年"
            result.source_text["valid_period"] = line.text
            break
    if result.get("valid_to") or not _wants("valid_to", allowed):
        return
    years = re.fullmatch(r"(\d{1,2})年", result.get("valid_period"))
    issue = _parse_iso(result.get("issue_date"))
    if years is None or issue is None:
        return
    count = int(years.group(1))
    try:
        expiry = issue.replace(year=issue.year + count)
    except ValueError:
        expiry = issue.replace(year=issue.year + count, day=28)
    result.values["valid_to"] = expiry.isoformat()
    result.source_text["valid_to"] = f"由发证日期加{count}年"


def _fill_employer_from_footnote(
    result: ExtractedFields,
    lines: Sequence[OcrLine],
    *,
    allowed: set[str] | None,
) -> None:
    """参保证明常把单位名称写在脚注，而不是「参保单位：」后面。"""
    if result.get("employer") or not _wants("employer", allowed):
        return
    text = "\n".join(line.text for line in lines)
    if "单位名称" not in text and "参保单位" not in text:
        return
    names: list[str] = []
    for match in _COMPANY_RE.finditer(text):
        name = match.group(0)
        if name not in names:
            names.append(name)
    if not names:
        return
    result.values["employer"] = "、".join(names[:3])
    result.source_text["employer"] = "由单位名称脚注提取"


def _find_bare_label(
    spec: FieldSpec,
    arranged: ArrangedText,
) -> tuple[str, str, OcrLine] | None:
    """整框只剩「名」这类残缺标签时，仍把它当成该字段的标签。"""
    options = _BARE_LABELS.get(spec.key, ())
    if not options:
        return None
    for line in arranged.lines:
        if _is_title_line(line.text):
            continue
        compact = _compact(line.text)
        head = compact.split(":", 1)[0].split("：", 1)[0]
        if head not in options:
            continue
        inline = _clean_value(compact[len(head) :])
        if not _bare_label_value_ok(spec.key, head, inline):
            continue
        return head, inline, line
    return None


def _bare_label_value_ok(key: str, head: str, inline: str) -> bool:
    """
    残缺标签是否可以采纳。

    「别」太常见，只有值是「男 / 女」才当成被拆开的性别。
    值为空时仍采纳，交给右侧或下一行继续找。
    """
    if key == "gender" and head == "别" and inline:
        return _clean_gender(inline) in {"男", "女"}
    return True


def _value_box_above_right(arranged: ArrangedText, label_line: OcrLine) -> OcrLine | None:
    """
    标签右上方、与标签还有垂直重叠的值框。

    质检证把人名写在横线上方。检测框的中心比「姓名」高一截，
    聚行时会被上一行正文带走，同一行右侧就找不到它。
    水平距离限制在大约八个字高以内，避免捞到右栏的另一列。
    """
    anchor = label_line.rect
    height = max(anchor.height, 16.0)
    best: OcrLine | None = None
    best_gap = float("inf")
    for other in arranged.lines:
        if other is label_line:
            continue
        if other.rect.left < anchor.right - height * 0.4:
            continue
        gap = other.rect.left - anchor.right
        if gap > height * 8:
            continue
        if other.rect.bottom < anchor.top - height * 0.5:
            continue
        if other.rect.top >= anchor.center_y:
            continue
        if _is_title_line(other.text) or _box_is_label(other.text):
            continue
        if _is_blank_value(_clean_value(other.text)):
            continue
        if gap < best_gap:
            best = other
            best_gap = gap
    return best


def _value_box_on_the_right(arranged: ArrangedText, label_line: OcrLine) -> OcrLine | None:
    """同一行标签右侧、间隔还没跨到下一列的第一个值框。"""
    previous_right = label_line.rect.right
    height = max(label_line.rect.height, 16.0)
    for mate in arranged.mates_to_the_right(label_line):
        if mate.rect.left - previous_right > height * 10:
            break
        if _is_title_line(mate.text) or _box_is_label(mate.text):
            break
        if _is_blank_value(_clean_value(mate.text)):
            previous_right = mate.rect.right
            continue
        return mate
    return None


def _box_is_label(text: str) -> bool:
    """这一框整段就是某个已注册标签（值在别的框里）。"""
    compact = _compact(text)
    head = compact.split(":", 1)[0].split("：", 1)[0]
    return bool(head) and head in set(_all_labels())


def _extend_id_digits(raw: str, label_line: OcrLine, arranged: ArrangedText) -> str:
    """社会保障号码被章挡住时，右侧相邻的数字框拼回同一串。"""
    compact = re.sub(r"\s+", "", raw or "")
    if len(re.findall(r"\d", compact)) >= 18:
        return compact
    height = max(label_line.rect.height, 16.0)
    previous = label_line.rect.right
    parts = [compact]
    for mate in arranged.mates_to_the_right(label_line):
        if mate.rect.left - previous > height * 3:
            break
        token = re.sub(r"\s+", "", mate.text)
        if re.fullmatch(r"[\dXx]+", token) is None:
            break
        parts.append(token)
        previous = mate.rect.right
        if sum(len(re.findall(r"\d", part)) for part in parts) >= 18:
            break
    return "".join(parts)


def _extend_date_context(raw: str, label_line: OcrLine, lines: Sequence[OcrLine]) -> str:
    """
    标签行只有一个日期时，把同一列下方的「至」和第二个日期并进来。

    不能按阅读顺序碰到什么就停：建造师证右上角的终止日，中间会隔着左列的「姓名」。
    """
    if len(_DATE_LIKE_RE.findall(raw)) >= 2:
        return raw
    parts = [raw] if raw else []
    found = len(_DATE_LIKE_RE.findall(raw))
    candidates: list[OcrLine] = []
    for line in lines:
        if line is label_line or line.rect.center_y + 4 < label_line.rect.center_y:
            continue
        if line.rect.left < label_line.rect.left - 24:
            continue
        vertical = line.rect.top - label_line.rect.bottom
        if vertical > max(label_line.rect.height * 3.0, 48.0):
            continue
        compact = _compact(line.text)
        if not compact:
            continue
        if _starts_new_field(line.text) and _RANGE_TOKEN_RE.fullmatch(compact) is None:
            continue
        if _RANGE_TOKEN_RE.fullmatch(compact) or _DATE_LIKE_RE.search(line.text):
            candidates.append(line)
    candidates.sort(key=lambda item: (item.rect.top, item.rect.left))
    for line in candidates:
        parts.append(line.text.strip())
        found += len(_DATE_LIKE_RE.findall(line.text))
        if found >= 2:
            break
    return " ".join(part for part in parts if part)


def _append_wrapped_address(raw: str, anchor: Rect, lines: Sequence[OcrLine]) -> str:
    """住址换行后的「路 5 号」接到上一行后面。"""
    if not raw:
        return raw
    extras: list[str] = []
    bottom = anchor.bottom
    left = anchor.left
    height = max(anchor.height, 16.0)
    center = anchor.center_y
    for line in lines:
        if line.rect.center_y <= center + 4:
            continue
        gap = line.rect.top - bottom
        if gap > height * 1.8:
            break
        if abs(line.rect.left - left) > height * 2.5:
            continue
        if _starts_new_field(line.text) or _COLON_CHARS_RE.search(line.text):
            break
        extras.append(line.text.strip())
        bottom = line.rect.bottom
        center = line.rect.center_y
        height = max(line.rect.height, 16.0)
    return raw + "".join(extras)


def _starts_new_field(text: str) -> bool:
    """这一行是不是以某个已注册标签开头。"""
    compact = _compact(text)
    return any(compact.startswith(label) for label in _all_labels())


def _is_blank_value(value: str) -> bool:
    """空串，或只剩冒号、感叹号这类分隔符。"""
    return not value or _BLANK_VALUE_RE.fullmatch(value) is not None


def _polish_field(key: str, value: str) -> str:
    """按字段再清一次：性别只留男女，专业去掉括号里的有效期。"""
    if key == "gender":
        return _clean_gender(value)
    if key == "major":
        return _EMBEDDED_PERIOD_RE.sub("", value).strip(" ，,;；")
    if key == "name":
        text = value.strip()
        if _COLON_CHARS_RE.search(text) or _box_is_label(text):
            return ""
        return text
    if key == "valid_period":
        return value.strip().strip(")）")
    return value


def _clean_gender(value: str) -> str:
    """``男民族汉`` 只保留性别。后面不是民族时原样返回。"""
    text = value.strip()
    match = re.match(r"^(男|女)", text)
    if match is None:
        return text
    rest = text[len(match.group(1)) :]
    if rest == "" or rest.startswith(("族", "性", "民族")):
        return match.group(1)
    return text


def _compact(text: str) -> str:
    """去掉全部空白，供标签比较。"""
    return "".join(char for char in text if not char.isspace())


def extract_validity_range(lines: Sequence[OcrLine]) -> tuple[date | None, date | None]:
    """
    取「有效期起止」两个日期，供需要真实日期对象的调用方使用。

    与 :func:`extract_fields` 的区别：这里返回 ``date`` 而不是字符串，
    并且会用到日期打分（``有效期至`` 优先），比字符串解析更耐 OCR 噪声。
    """
    fields = extract_fields(lines, keys=["valid_from", "valid_to"])
    start = _parse_iso(fields.get("valid_from"))
    end = _parse_iso(fields.get("valid_to"))
    if end is None:
        hits, _has_long_term = extract_date_hits(lines)
        if hits:
            end = max(hits, key=lambda hit: hit.value).value
    return start, end


def _parse_iso(text: str) -> date | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text or "")
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
