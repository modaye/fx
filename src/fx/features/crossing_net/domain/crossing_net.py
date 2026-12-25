"""跨越封网：命名规则、点位字段、几何采样与字号公式（纯领域，无 Qt）。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from enum import Enum
#: 默认场景根文件夹名。
DEFAULT_SCENE_FOLDER_NAME = "跨越封网"
#: 默认初始/结果子目录名。
DEFAULT_SOURCE_FOLDER_NAME = "初始"
DEFAULT_RESULT_FOLDER_NAME = "结果"
#: 点位数据 sheet / 档号列。
DEFAULT_WORKBOOK_SHEET_NAME = "跨越封网"
DEFAULT_SPAN_COLUMN_HEADER = "档号"
DEFAULT_SCALE_X_HEADER = "图纸比例X"
DEFAULT_SCALE_Y_HEADER = "图纸比例Y"
#: 承载索离散点数与控制点上限。
DEFAULT_CURVE_SAMPLE_COUNT = 20
DEFAULT_MAX_CONTROL_POINTS = 5
#: A4 目标纸面字高（毫米）与参考打印比例（图面单位 / 纸面 mm 的启发式）。
DEFAULT_TARGET_PAPER_TEXT_MM = 3.0
DEFAULT_REFERENCE_PLOT_SCALE = 100.0
#: 吊索默认间距 / 无网锚时的下挂长度（图面单位）。
DEFAULT_HANGER_SPACING = 5.0
DEFAULT_HANGER_DROP = 8.0
#: 承载索弧垂。0 表示按档距的 5% 自动取值，单位与图面坐标相同。
DEFAULT_BEARING_SAG = 0.0
DEFAULT_RESULT_DOCX_NAME = "封网示意图.docx"

#: 索力列（本模块自定表头；表中没有时建列，有值则绘图标注）。
HEADER_GUIDE_ROPE_TON = "导引绳张力吨"
HEADER_HAUL_ROPE_TON = "牵引绳张力吨"
HEADER_HAUL_ROPE_TON_2 = "牵引绳张力吨2"
HEADER_CONDUCTOR_TON = "导线张力吨"
ROPE_TENSION_HEADERS: tuple[str, ...] = (
    HEADER_GUIDE_ROPE_TON,
    HEADER_HAUL_ROPE_TON,
    HEADER_HAUL_ROPE_TON_2,
    HEADER_CONDUCTOR_TON,
)

#: 封网图层名。
LAYER_BEARING = "封网-承载索"
LAYER_ANCHOR = "封网-承锚"
LAYER_HANGER = "封网-吊索"
LAYER_LABEL = "封网-标注"
LAYER_CONTROL = "封网-控制点"
LAYER_SYMBOL = "封网-符号"
LAYER_PLAN = "封网-投影"


@dataclass(frozen=True, slots=True)
class RopeTensionField:
    """索力列定义：表头、图上显示名前缀、沿承载索的标注位置比例。"""

    header: str
    label_prefix: str
    curve_t: float


#: 绘图时按此顺序标注；``curve_t`` 为沿承载索弧长比例（0~1）。
ROPE_TENSION_FIELDS: tuple[RopeTensionField, ...] = (
    RopeTensionField(HEADER_GUIDE_ROPE_TON, "导引绳", 0.28),
    RopeTensionField(HEADER_HAUL_ROPE_TON, "牵引绳", 0.48),
    RopeTensionField(HEADER_HAUL_ROPE_TON_2, "牵引绳", 0.62),
    RopeTensionField(HEADER_CONDUCTOR_TON, "导线", 0.78),
)


class CrossingPointKind(str, Enum):
    """可拾取的关键点种类。"""

    LEFT_TOWER = "left_tower"
    RIGHT_TOWER = "right_tower"
    LEFT_SUPPORT = "left_support"
    RIGHT_SUPPORT = "right_support"
    LEFT_BEARING_ANCHOR = "left_bearing_anchor"
    RIGHT_BEARING_ANCHOR = "right_bearing_anchor"
    LEFT_NET_ANCHOR = "left_net_anchor"
    RIGHT_NET_ANCHOR = "right_net_anchor"
    CONTROL_A = "control_a"
    CONTROL_B = "control_b"
    CONTROL_C = "control_c"
    CONTROL_D = "control_d"
    CONTROL_E = "control_e"


@dataclass(frozen=True, slots=True)
class CrossingPointField:
    """点位与 Excel 表头的对应关系。"""

    kind: CrossingPointKind
    label: str
    header_x: str
    header_y: str
    required_for_draw: bool = False
    group: str = "left"


#: 点位字段表（顺序即面板按钮顺序）。
POINT_FIELDS: tuple[CrossingPointField, ...] = (
    CrossingPointField(
        CrossingPointKind.LEFT_TOWER, "左塔挂点", "左塔挂点X坐标", "左塔挂点Y坐标", True, "left"
    ),
    CrossingPointField(
        CrossingPointKind.LEFT_SUPPORT, "左承托点", "左承托点X坐标", "左承托点Y坐标", True, "left"
    ),
    CrossingPointField(
        CrossingPointKind.LEFT_BEARING_ANCHOR,
        "左承锚点",
        "左承锚点X坐标",
        "左承锚点Y坐标",
        True,
        "left",
    ),
    CrossingPointField(
        CrossingPointKind.LEFT_NET_ANCHOR, "左网锚点", "左网锚点X坐标", "左网锚点Y坐标", False, "left"
    ),
    CrossingPointField(
        CrossingPointKind.RIGHT_TOWER, "右塔挂点", "右塔挂点X坐标", "右塔挂点Y坐标", True, "right"
    ),
    CrossingPointField(
        CrossingPointKind.RIGHT_SUPPORT, "右承托点", "右承托点X坐标", "右承托点Y坐标", True, "right"
    ),
    CrossingPointField(
        CrossingPointKind.RIGHT_BEARING_ANCHOR,
        "右承锚点",
        "右承锚点X坐标",
        "右承锚点Y坐标",
        True,
        "right",
    ),
    CrossingPointField(
        CrossingPointKind.RIGHT_NET_ANCHOR,
        "右网锚点",
        "右网锚点X坐标",
        "右网锚点Y坐标",
        False,
        "right",
    ),
    CrossingPointField(
        CrossingPointKind.CONTROL_A, "A控制点", "A控制点X坐标", "A控制点Y坐标", False, "control"
    ),
    CrossingPointField(
        CrossingPointKind.CONTROL_B, "B控制点", "B控制点X坐标", "B控制点Y坐标", False, "control"
    ),
    CrossingPointField(
        CrossingPointKind.CONTROL_C, "C控制点", "C控制点X坐标", "C控制点Y坐标", False, "control"
    ),
    CrossingPointField(
        CrossingPointKind.CONTROL_D, "D控制点", "D控制点X坐标", "D控制点Y坐标", False, "control"
    ),
    CrossingPointField(
        CrossingPointKind.CONTROL_E, "E控制点", "E控制点X坐标", "E控制点Y坐标", False, "control"
    ),
)


@dataclass(frozen=True, slots=True)
class CrossingNetPrefs:
    """跨越封网命名与绘制偏好。"""

    scene_folder_name: str = DEFAULT_SCENE_FOLDER_NAME
    source_folder_name: str = DEFAULT_SOURCE_FOLDER_NAME
    result_folder_name: str = DEFAULT_RESULT_FOLDER_NAME
    result_dwg_name_template: str = "{span}.dwg"
    result_docx_name: str = DEFAULT_RESULT_DOCX_NAME
    workbook_sheet_name: str = DEFAULT_WORKBOOK_SHEET_NAME
    span_column_header: str = DEFAULT_SPAN_COLUMN_HEADER
    scale_x_header: str = DEFAULT_SCALE_X_HEADER
    scale_y_header: str = DEFAULT_SCALE_Y_HEADER
    curve_sample_count: int = DEFAULT_CURVE_SAMPLE_COUNT
    max_control_points: int = DEFAULT_MAX_CONTROL_POINTS
    target_paper_text_mm: float = DEFAULT_TARGET_PAPER_TEXT_MM
    reference_plot_scale: float = DEFAULT_REFERENCE_PLOT_SCALE
    confirm_overwrite_point: bool = True
    data_folder_name: str = "数据文件"
    draw_hangers: bool = True
    hanger_spacing: float = DEFAULT_HANGER_SPACING
    hanger_drop: float = DEFAULT_HANGER_DROP
    bearing_sag: float = DEFAULT_BEARING_SAG
    draw_clearance_labels: bool = True
    draw_tower_distance: bool = True
    draw_rope_labels: bool = True
    draw_support_symbols: bool = True
    draw_plan_projection: bool = True
    plan_offset_ratio: float = 0.35


@dataclass(frozen=True, slots=True)
class CrossingSceneMatch:
    """DWG 节点相对「跨越封网」规则的解析结果。"""

    matched: bool
    reason: str = ""
    scene_folder_id: str | None = None
    span_name: str | None = None
    span_folder_id: str | None = None
    role: str | None = None  # "source" | "result" | None
    role_folder_id: str | None = None
    dwg_node_id: str | None = None


@dataclass(frozen=True, slots=True)
class XY:
    """图面二维点。"""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class RopeTensionValue:
    """一条索力标注的解析结果。"""

    field: RopeTensionField
    tons: float

    def display_text(self) -> str:
        """图面文字，如「导引绳 2.41吨」。"""
        return format_rope_label(self.field.label_prefix, self.tons)


def field_for_kind(kind: CrossingPointKind) -> CrossingPointField:
    """按种类取字段定义。"""
    for item in POINT_FIELDS:
        if item.kind == kind:
            return item
    raise KeyError(kind)


def visible_point_fields(prefs: CrossingNetPrefs) -> tuple[CrossingPointField, ...]:
    """按控制点上限裁剪后的字段列表。"""
    limit = max(0, min(int(prefs.max_control_points), 5))
    control_kinds = {
        CrossingPointKind.CONTROL_A,
        CrossingPointKind.CONTROL_B,
        CrossingPointKind.CONTROL_C,
        CrossingPointKind.CONTROL_D,
        CrossingPointKind.CONTROL_E,
    }
    controls = [f for f in POINT_FIELDS if f.kind in control_kinds][:limit]
    keep = {f.kind for f in controls}
    return tuple(
        f for f in POINT_FIELDS if f.kind not in control_kinds or f.kind in keep
    )


def normalize_prefs(raw: CrossingNetPrefs | None = None) -> CrossingNetPrefs:
    """清洗偏好：空名回退默认，离散点数至少 3。"""
    base = raw or CrossingNetPrefs()
    samples = max(3, int(base.curve_sample_count or DEFAULT_CURVE_SAMPLE_COUNT))
    raw_controls = DEFAULT_MAX_CONTROL_POINTS if base.max_control_points is None else int(base.max_control_points)
    controls = max(0, min(5, raw_controls))
    return replace(
        base,
        scene_folder_name=(base.scene_folder_name or DEFAULT_SCENE_FOLDER_NAME).strip()
        or DEFAULT_SCENE_FOLDER_NAME,
        source_folder_name=(base.source_folder_name or DEFAULT_SOURCE_FOLDER_NAME).strip()
        or DEFAULT_SOURCE_FOLDER_NAME,
        result_folder_name=(base.result_folder_name or DEFAULT_RESULT_FOLDER_NAME).strip()
        or DEFAULT_RESULT_FOLDER_NAME,
        workbook_sheet_name=(base.workbook_sheet_name or DEFAULT_WORKBOOK_SHEET_NAME).strip()
        or DEFAULT_WORKBOOK_SHEET_NAME,
        span_column_header=(base.span_column_header or DEFAULT_SPAN_COLUMN_HEADER).strip()
        or DEFAULT_SPAN_COLUMN_HEADER,
        curve_sample_count=samples,
        max_control_points=controls,
        target_paper_text_mm=max(0.5, float(base.target_paper_text_mm or DEFAULT_TARGET_PAPER_TEXT_MM)),
        reference_plot_scale=max(
            1.0, float(base.reference_plot_scale or DEFAULT_REFERENCE_PLOT_SCALE)
        ),
        result_dwg_name_template=(base.result_dwg_name_template or "{span}.dwg").strip()
        or "{span}.dwg",
        result_docx_name=(base.result_docx_name or DEFAULT_RESULT_DOCX_NAME).strip()
        or DEFAULT_RESULT_DOCX_NAME,
        data_folder_name=(base.data_folder_name or "数据文件").strip() or "数据文件",
        hanger_spacing=max(0.1, float(base.hanger_spacing or DEFAULT_HANGER_SPACING)),
        hanger_drop=max(0.1, float(base.hanger_drop or DEFAULT_HANGER_DROP)),
        bearing_sag=max(0.0, float(base.bearing_sag or 0.0)),
        plan_offset_ratio=min(2.0, max(0.05, float(base.plan_offset_ratio or 0.35))),
    )


def match_scene_from_names(
    ancestor_names_root_to_leaf: list[str],
    prefs: CrossingNetPrefs,
    *,
    dwg_node_id: str | None = None,
    ancestor_ids_root_to_leaf: list[str] | None = None,
) -> CrossingSceneMatch:
    """根据「根→叶」文件夹名列表判断是否命中跨越封网场景。

    期望形态：``… / 跨越封网 / <档号> / 初始|结果 / xxx.dwg``。
    """
    prefs = normalize_prefs(prefs)
    if not ancestor_names_root_to_leaf:
        return CrossingSceneMatch(False, "节点路径为空")

    scene = prefs.scene_folder_name
    try:
        scene_index = next(
            i for i, name in enumerate(ancestor_names_root_to_leaf) if name == scene
        )
    except StopIteration:
        return CrossingSceneMatch(False, f"路径中未找到场景文件夹「{scene}」")

    after = ancestor_names_root_to_leaf[scene_index + 1 :]
    if len(after) < 2:
        return CrossingSceneMatch(
            False,
            f"场景「{scene}」下需为「档号 / {prefs.source_folder_name}|{prefs.result_folder_name}」",
            scene_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index),
        )

    span_name = after[0].strip()
    role_name = after[1].strip()
    if not span_name:
        return CrossingSceneMatch(False, "档号文件夹名为空")

    if role_name == prefs.source_folder_name:
        role = "source"
    elif role_name == prefs.result_folder_name:
        role = "result"
    else:
        return CrossingSceneMatch(
            False,
            f"档号下应为「{prefs.source_folder_name}」或「{prefs.result_folder_name}」，实际为「{role_name}」",
            scene_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index),
            span_name=span_name,
            span_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index + 1),
        )

    return CrossingSceneMatch(
        matched=True,
        reason="ok",
        scene_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index),
        span_name=span_name,
        span_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index + 1),
        role=role,
        role_folder_id=_id_at(ancestor_ids_root_to_leaf, scene_index + 2),
        dwg_node_id=dwg_node_id,
    )


def _id_at(ids: list[str] | None, index: int) -> str | None:
    if ids is None or index < 0 or index >= len(ids):
        return None
    return ids[index]


def result_dwg_filename(span_name: str, prefs: CrossingNetPrefs) -> str:
    """按模板生成结果 DWG 文件名。"""
    prefs = normalize_prefs(prefs)
    safe = re.sub(r'[<>:"/\\|?*]', "_", span_name.strip()) or "span"
    name = prefs.result_dwg_name_template.replace("{span}", safe)
    if not name.lower().endswith((".dwg", ".dxf")):
        name = f"{name}.dwg"
    return name


#: 图面字高相对档距的上限。放线图「图纸比例X」常为 10000，不能直接当作出图比例。
MAX_TEXT_HEIGHT_SPAN_RATIO = 0.035
#: 图面字高相对档距的下限，避免缩到看不清。
MIN_TEXT_HEIGHT_SPAN_RATIO = 0.012
#: 必填点相对左右塔档距允许偏离的倍数。
POINT_SPAN_LIMIT = 2.5


def drawing_span(left: XY, right: XY) -> float:
    """左右承托之间的图面档距。"""
    return math.hypot(right.x - left.x, right.y - left.y)


def drawing_text_height(
    *,
    scale_x: float | None,
    target_paper_mm: float,
    reference_plot_scale: float,
    span: float | None = None,
) -> float:
    """由图纸比例估算图面字高。

    启发式：``字高_图面 ≈ 目标纸面mm × (图纸比例X 或 参考打印比例) / 参考打印比例基线``。
    当 ``scale_x`` 缺失时退回 ``target_paper_mm * reference_plot_scale / 100``。
    放线断面的「图纸比例X」经常是 10000 这类水平比例，图面坐标已经是图纸单位；
    若原样代入，字高会到几百，滑车和点标记会盖住整档。给出档距时，把字高收在档距的
    ``MIN_TEXT_HEIGHT_SPAN_RATIO``～``MAX_TEXT_HEIGHT_SPAN_RATIO`` 之间。
    """
    paper = max(0.5, float(target_paper_mm))
    ref = max(1.0, float(reference_plot_scale))
    if scale_x is None or not math.isfinite(scale_x) or scale_x <= 0:
        raw = paper * ref / 100.0
    else:
        # 比例越大，同样纸面字高对应的图面高度越大。
        raw = paper * float(scale_x) / 100.0
    if span is None or not math.isfinite(span) or span <= 0:
        return raw
    ceiling = span * MAX_TEXT_HEIGHT_SPAN_RATIO
    floor = span * MIN_TEXT_HEIGHT_SPAN_RATIO
    if raw > ceiling:
        return ceiling
    if raw < floor:
        return floor
    return raw


def sample_bearing_curve(
    left: XY,
    right: XY,
    *,
    control: XY | None = None,
    sample_count: int = DEFAULT_CURVE_SAMPLE_COUNT,
    sag: float | None = None,
) -> list[XY]:
    """生成承载索折线点列。

    左右承托是端点。弧垂沿弦的法向叠加成抛物线，跨中下垂量等于 ``sag``。
    ``sag`` 为空或非正时，按档距的 5% 取值。控制点只决定弧垂朝哪一侧，
    曲线不穿过危险点，危险点留给间隙 ``H``。
    """
    n = max(3, int(sample_count))
    dx = right.x - left.x
    dy = right.y - left.y
    span = math.hypot(dx, dy)
    if span < 1e-9:
        return [left, right]

    # 沿档距参数 t∈[0,1] 的弦线 + 垂直于弦的下垂。
    ux, uy = dx / span, dy / span
    nx, ny = -uy, ux  # 法向（指向弦的「上方」一侧；下垂取负法向）

    sag_value = float(sag) if sag is not None and sag > 0 else 0.05 * span
    direction = -1.0
    if control is not None:
        offset_c = (control.x - left.x) * nx + (control.y - left.y) * ny
        if offset_c > 0:
            direction = 1.0
    peak = direction * sag_value

    def offset_at(t: float) -> float:
        return 4.0 * peak * t * (1.0 - t)

    points: list[XY] = []
    for i in range(n):
        t = i / (n - 1)
        ox = offset_at(t)
        x = left.x + ux * span * t + nx * ox
        y = left.y + uy * span * t + ny * ox
        points.append(XY(x, y))
    return points


def missing_required_points(
    points: dict[CrossingPointKind, XY],
) -> list[CrossingPointField]:
    """绘图前缺失的必填点。"""
    missing: list[CrossingPointField] = []
    for field_def in POINT_FIELDS:
        if field_def.required_for_draw and field_def.kind not in points:
            missing.append(field_def)
    return missing


def suspicious_point_kinds(
    points: dict[CrossingPointKind, XY],
    *,
    reference: XY | None = None,
) -> tuple[CrossingPointKind, ...]:
    """
    找出明显不像图纸绝对坐标的点位。

    现场样本里见过成批的 ``(4.639, 8.021)``：公式算出的相对偏移被当成坐标留在表里。
    这类值会被绘图前校验拦下，但在面板上仍显示成"已拾取"，容易误判。

    判定方式：
    * 有左右塔挂点时，以档距为尺度——离塔超过 ``POINT_SPAN_LIMIT`` 倍档距的点
      与绘图校验同一口径，不会把正常的大档距误判。
    * 没有塔挂点可参照时，退回绝对量级判断：坐标绝对值小于
      ``SUSPICIOUS_COORD_ABS`` 的多半是相对偏移（图纸绝对坐标不会这么小）。

    Args:
        points: 已读到的点位。
        reference: 参照点。通常传左塔挂点。

    Returns:
        可疑点位的种类，按 ``POINT_FIELDS`` 顺序。
    """
    if not points:
        return ()
    left_tower = points.get(CrossingPointKind.LEFT_TOWER)
    right_tower = points.get(CrossingPointKind.RIGHT_TOWER)
    tower_span = 0.0
    if left_tower is not None and right_tower is not None:
        tower_span = distance_between(left_tower, right_tower)
    anchor = reference or left_tower or right_tower
    limit = tower_span * POINT_SPAN_LIMIT if tower_span > 1e-9 else 0.0

    flagged: list[CrossingPointKind] = []
    for field_def in POINT_FIELDS:
        point = points.get(field_def.kind)
        if point is None:
            continue
        if limit > 0 and anchor is not None and field_def.kind not in {
            CrossingPointKind.LEFT_TOWER,
            CrossingPointKind.RIGHT_TOWER,
        }:
            if distance_between(point, anchor) > limit:
                flagged.append(field_def.kind)
            continue
        if abs(point.x) < SUSPICIOUS_COORD_ABS and abs(point.y) < SUSPICIOUS_COORD_ABS:
            flagged.append(field_def.kind)
    return tuple(flagged)


#: 图纸绝对坐标的量级下限。小于它的点位多半是相对偏移或残留值。
SUSPICIOUS_COORD_ABS = 100.0


def inconsistent_draw_points(points: dict[CrossingPointKind, XY]) -> str | None:
    """必填点若明显偏离左右塔档距，返回原因；否则 ``None``。

    承托点若落到图面原点一类远处，承载索会拉过整张图，看起来像曲线炸开。
    """
    left_tower = points.get(CrossingPointKind.LEFT_TOWER)
    right_tower = points.get(CrossingPointKind.RIGHT_TOWER)
    left_support = points.get(CrossingPointKind.LEFT_SUPPORT)
    right_support = points.get(CrossingPointKind.RIGHT_SUPPORT)
    if (
        left_tower is None
        or right_tower is None
        or left_support is None
        or right_support is None
    ):
        return None
    tower_span = distance_between(left_tower, right_tower)
    if tower_span < 1e-9:
        return "左右塔挂点重合，无法绘图。"
    support_span = distance_between(left_support, right_support)
    if (
        support_span > tower_span * POINT_SPAN_LIMIT
        or support_span < tower_span / POINT_SPAN_LIMIT
    ):
        return (
            "左右承托点档距与塔距相差过大，"
            f"塔距 {tower_span:.3f}，承托档距 {support_span:.3f}。请重新拾取承托点。"
        )
    checks = (
        (left_support, left_tower, "左承托点", "左塔挂点"),
        (right_support, right_tower, "右承托点", "右塔挂点"),
        (
            points.get(CrossingPointKind.LEFT_BEARING_ANCHOR),
            left_tower,
            "左承锚点",
            "左塔挂点",
        ),
        (
            points.get(CrossingPointKind.RIGHT_BEARING_ANCHOR),
            right_tower,
            "右承锚点",
            "右塔挂点",
        ),
    )
    for point, anchor, point_label, anchor_label in checks:
        if point is None:
            continue
        gap = distance_between(point, anchor)
        if gap > tower_span * POINT_SPAN_LIMIT:
            return f"{point_label}离{anchor_label}过远（{gap:.3f}），请重新拾取。"
    return None


def _span_parameter(curve: list[XY], point: XY) -> float:
    """点沿档距主方向的站位，范围收在 ``[0, 1]``。

    断面图里档距通常沿 X 展开。网锚在索下方时，若按弦线垂足取站位，
    斜档上的垂足会滑出档端。
    """
    left = curve[0]
    right = curve[-1]
    dx = right.x - left.x
    dy = right.y - left.y
    if abs(dx) >= abs(dy):
        if abs(dx) < 1e-12:
            return 0.0
        t = (point.x - left.x) / dx
    else:
        if abs(dy) < 1e-12:
            return 0.0
        t = (point.y - left.y) / dy
    if t < 0.0:
        return 0.0
    if t > 1.0:
        return 1.0
    return t


def _distance_along_curve(curve: list[XY], point: XY) -> float | None:
    """把网锚换成承载索上的弧长。

    按档距主方向取站位，再落到折线弧长。网锚通常在索的下方，
    若取欧氏最近点或弦线垂足，站位会吸到档端，吊索就会从承托附近一直挂出去。
    """
    if len(curve) < 2:
        return None
    target = _span_parameter(curve, point)
    walked = 0.0
    previous = _span_parameter(curve, curve[0])
    for index in range(1, len(curve)):
        current = _span_parameter(curve, curve[index])
        segment = math.hypot(
            curve[index].x - curve[index - 1].x,
            curve[index].y - curve[index - 1].y,
        )
        low = previous if previous <= current else current
        high = current if previous <= current else previous
        if low - 1e-12 <= target <= high + 1e-12:
            span = current - previous
            local = 0.0 if abs(span) < 1e-12 else (target - previous) / span
            local = 0.0 if local < 0.0 else 1.0 if local > 1.0 else local
            return walked + segment * local
        walked += segment
        previous = current
    return walked if target >= previous else 0.0


def polyline_length(points: list[XY]) -> float:
    """折线总长。"""
    total = 0.0
    for i in range(1, len(points)):
        total += math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y)
    return total


def point_on_polyline_at_distance(points: list[XY], distance: float) -> XY | None:
    """沿折线累计弧长取点；超出范围返回端点。"""
    if len(points) < 2:
        return points[0] if points else None
    if distance <= 0:
        return points[0]
    remain = distance
    for i in range(1, len(points)):
        seg = math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y)
        if seg < 1e-12:
            continue
        if remain <= seg:
            t = remain / seg
            return XY(
                points[i - 1].x + (points[i].x - points[i - 1].x) * t,
                points[i - 1].y + (points[i].y - points[i - 1].y) * t,
            )
        remain -= seg
    return points[-1]


def sample_hanger_segments(
    curve: list[XY],
    *,
    spacing: float,
    left_net: XY | None,
    right_net: XY | None,
    drop: float,
) -> list[tuple[XY, XY]]:
    """沿承载索按间距生成吊索线段。

    有左右网锚时，只在两网锚投影到承载索的区间内挂索，下端落在网锚连线上；
    否则自曲线点竖直下挂 ``drop``，并仍覆盖整段承载索。
    """
    if len(curve) < 2 or spacing <= 0:
        return []
    length = polyline_length(curve)
    if length < spacing:
        return []
    # 两端各留半个间距，避免与承托点重叠。
    start = min(spacing * 0.5, length * 0.1)
    end = max(length - start, start)
    net_from: float | None = None
    net_to: float | None = None
    net_left = left_net
    net_right = right_net
    if left_net is not None and right_net is not None:
        left_at = _distance_along_curve(curve, left_net)
        right_at = _distance_along_curve(curve, right_net)
        if left_at is not None and right_at is not None:
            if left_at <= right_at:
                net_from, net_to = left_at, right_at
            else:
                net_from, net_to = right_at, left_at
                net_left, net_right = right_net, left_net
            start = max(start, net_from)
            end = min(end, net_to)
            if end - start < spacing * 0.5:
                return []
    segments: list[tuple[XY, XY]] = []
    d = start
    index = 0
    net_span = None if net_from is None or net_to is None else net_to - net_from
    while d <= end + 1e-9:
        top = point_on_polyline_at_distance(curve, d)
        if top is None:
            break
        if net_left is not None and net_right is not None and net_from is not None and net_span and net_span > 1e-9:
            # 吊索下端落在左右网锚连线上，参数按网段而不是整条承载索。
            t = min(1.0, max(0.0, (d - net_from) / net_span))
            bottom = XY(
                net_left.x + (net_right.x - net_left.x) * t,
                net_left.y + (net_right.y - net_left.y) * t,
            )
        else:
            bottom = XY(top.x, top.y - abs(drop))
        segments.append((top, bottom))
        index += 1
        d = start + index * spacing
    return segments


def clearance_height(control: XY, curve: list[XY]) -> float | None:
    """控制点到承载索的竖直净空：索上最近点的 Y − 控制点 Y。"""
    if not curve:
        return None
    nearest = min(curve, key=lambda p: abs(p.x - control.x))
    return nearest.y - control.y


def distance_between(a: XY, b: XY) -> float:
    """两点图面距离。"""
    return math.hypot(b.x - a.x, b.y - a.y)


def dim_line_offset_point(a: XY, b: XY, *, offset_ratio: float = 0.08) -> XY:
    """对齐标注的尺寸线位置：弦中点沿法向偏移。"""
    dx = b.x - a.x
    dy = b.y - a.y
    span = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / span, dx / span
    mid = XY((a.x + b.x) / 2.0, (a.y + b.y) / 2.0)
    offset = span * offset_ratio
    return XY(mid.x + nx * offset, mid.y + ny * offset)


def result_docx_filename(prefs: CrossingNetPrefs) -> str:
    """结果 Word 文件名。"""
    prefs = normalize_prefs(prefs)
    name = prefs.result_docx_name.strip() or DEFAULT_RESULT_DOCX_NAME
    if not name.lower().endswith(".docx"):
        name = f"{name}.docx"
    return name


def prefs_to_dict(prefs: CrossingNetPrefs) -> dict[str, object]:
    """序列化偏好。"""
    prefs = normalize_prefs(prefs)
    return {
        "scene_folder_name": prefs.scene_folder_name,
        "source_folder_name": prefs.source_folder_name,
        "result_folder_name": prefs.result_folder_name,
        "result_dwg_name_template": prefs.result_dwg_name_template,
        "result_docx_name": prefs.result_docx_name,
        "workbook_sheet_name": prefs.workbook_sheet_name,
        "span_column_header": prefs.span_column_header,
        "scale_x_header": prefs.scale_x_header,
        "scale_y_header": prefs.scale_y_header,
        "curve_sample_count": prefs.curve_sample_count,
        "max_control_points": prefs.max_control_points,
        "target_paper_text_mm": prefs.target_paper_text_mm,
        "reference_plot_scale": prefs.reference_plot_scale,
        "confirm_overwrite_point": prefs.confirm_overwrite_point,
        "data_folder_name": prefs.data_folder_name,
        "draw_hangers": prefs.draw_hangers,
        "hanger_spacing": prefs.hanger_spacing,
        "hanger_drop": prefs.hanger_drop,
        "bearing_sag": prefs.bearing_sag,
        "draw_clearance_labels": prefs.draw_clearance_labels,
        "draw_tower_distance": prefs.draw_tower_distance,
        "draw_rope_labels": prefs.draw_rope_labels,
        "draw_support_symbols": prefs.draw_support_symbols,
        "draw_plan_projection": prefs.draw_plan_projection,
        "plan_offset_ratio": prefs.plan_offset_ratio,
    }


def _int_pref(raw: dict[str, object], key: str, default: int) -> int:
    """读取整数偏好。``0`` 是合法值，不能当成缺省。"""
    if key not in raw or raw[key] is None or raw[key] == "":
        return default
    return int(raw[key])  # type: ignore[arg-type]


def prefs_from_dict(raw: dict[str, object] | None) -> CrossingNetPrefs:
    """反序列化偏好。"""
    if not raw:
        return CrossingNetPrefs()
    return normalize_prefs(
        CrossingNetPrefs(
            scene_folder_name=str(raw.get("scene_folder_name", DEFAULT_SCENE_FOLDER_NAME)),
            source_folder_name=str(raw.get("source_folder_name", DEFAULT_SOURCE_FOLDER_NAME)),
            result_folder_name=str(raw.get("result_folder_name", DEFAULT_RESULT_FOLDER_NAME)),
            result_dwg_name_template=str(raw.get("result_dwg_name_template", "{span}.dwg")),
            result_docx_name=str(raw.get("result_docx_name", DEFAULT_RESULT_DOCX_NAME)),
            workbook_sheet_name=str(raw.get("workbook_sheet_name", DEFAULT_WORKBOOK_SHEET_NAME)),
            span_column_header=str(raw.get("span_column_header", DEFAULT_SPAN_COLUMN_HEADER)),
            scale_x_header=str(raw.get("scale_x_header", DEFAULT_SCALE_X_HEADER)),
            scale_y_header=str(raw.get("scale_y_header", DEFAULT_SCALE_Y_HEADER)),
            curve_sample_count=int(raw.get("curve_sample_count", DEFAULT_CURVE_SAMPLE_COUNT) or DEFAULT_CURVE_SAMPLE_COUNT),
            max_control_points=_int_pref(raw, "max_control_points", DEFAULT_MAX_CONTROL_POINTS),
            target_paper_text_mm=float(raw.get("target_paper_text_mm", DEFAULT_TARGET_PAPER_TEXT_MM) or DEFAULT_TARGET_PAPER_TEXT_MM),
            reference_plot_scale=float(raw.get("reference_plot_scale", DEFAULT_REFERENCE_PLOT_SCALE) or DEFAULT_REFERENCE_PLOT_SCALE),
            confirm_overwrite_point=bool(raw.get("confirm_overwrite_point", True)),
            data_folder_name=str(raw.get("data_folder_name", "数据文件")),
            draw_hangers=bool(raw.get("draw_hangers", True)),
            hanger_spacing=float(raw.get("hanger_spacing", DEFAULT_HANGER_SPACING) or DEFAULT_HANGER_SPACING),
            hanger_drop=float(raw.get("hanger_drop", DEFAULT_HANGER_DROP) or DEFAULT_HANGER_DROP),
            bearing_sag=float(raw.get("bearing_sag", DEFAULT_BEARING_SAG) or 0.0),
            draw_clearance_labels=bool(raw.get("draw_clearance_labels", True)),
            draw_tower_distance=bool(raw.get("draw_tower_distance", True)),
            draw_rope_labels=bool(raw.get("draw_rope_labels", True)),
            draw_support_symbols=bool(raw.get("draw_support_symbols", True)),
            draw_plan_projection=bool(raw.get("draw_plan_projection", True)),
            plan_offset_ratio=float(raw.get("plan_offset_ratio", 0.35) or 0.35),
        )
    )


def format_rope_label(prefix: str, tons: float) -> str:
    """统一索力文字格式（去掉多余尾随零）。"""
    value = f"{float(tons):.4f}".rstrip("0").rstrip(".")
    return f"{prefix} {value}吨"


@dataclass(frozen=True, slots=True)
class PulleySymbol:
    """承托处滑车：圆心 + 半径（钢丝套用两侧短斜线表示）。"""

    center: XY
    radius: float


@dataclass(frozen=True, slots=True)
class PlanProjection:
    """断面下方的简化平面投影：左右网带交叉。"""

    left_band: tuple[XY, XY, XY, XY]
    right_band: tuple[XY, XY, XY, XY]
    cross_point: XY | None
    label_at: XY


def support_pulley_symbols(
    left_support: XY,
    right_support: XY,
    *,
    radius: float,
) -> tuple[PulleySymbol, PulleySymbol]:
    """左右承托点处的简化滑车符号。"""
    r = max(0.1, float(radius))
    return (
        PulleySymbol(center=left_support, radius=r),
        PulleySymbol(center=right_support, radius=r),
    )


def sling_ticks(center: XY, radius: float) -> list[tuple[XY, XY]]:
    """钢丝套示意：滑车两侧各一条短斜线。"""
    r = max(0.1, float(radius))
    return [
        (XY(center.x - r * 1.6, center.y - r * 0.2), XY(center.x - r * 0.4, center.y + r * 1.2)),
        (XY(center.x + r * 1.6, center.y - r * 0.2), XY(center.x + r * 0.4, center.y + r * 1.2)),
    ]


def build_plan_projection(
    left_support: XY,
    right_support: XY,
    left_net: XY | None,
    right_net: XY | None,
    *,
    offset_ratio: float = 0.35,
) -> PlanProjection:
    """在断面下方生成左右网带的简化平面投影（两条带交叉）。

    不确定真实投影几何时，用「档距水平展开 + 左右偏移」的通用示意，
    保证可读、可调，不假装精确测绘。
    """
    span = max(1e-6, math.hypot(right_support.x - left_support.x, right_support.y - left_support.y))
    # 投影画在更低的 Y
    base_y = min(left_support.y, right_support.y)
    if left_net is not None:
        base_y = min(base_y, left_net.y)
    if right_net is not None:
        base_y = min(base_y, right_net.y)
    offset = span * max(0.05, float(offset_ratio))
    y0 = base_y - offset
    half = span * 0.04

    x0 = left_support.x
    x1 = right_support.x
    # 左网带：略偏「上」；右网带：略偏「下」，在中段交叉
    left_band = (
        XY(x0, y0 + half * 2),
        XY(x0, y0 + half * 4),
        XY(x1, y0 - half * 2),
        XY(x1, y0 - half * 4),
    )
    right_band = (
        XY(x0, y0 - half * 2),
        XY(x0, y0 - half * 4),
        XY(x1, y0 + half * 2),
        XY(x1, y0 + half * 4),
    )
    cross = XY((x0 + x1) / 2.0, y0)
    label_at = XY(cross.x, y0 - half * 6)
    return PlanProjection(
        left_band=left_band,
        right_band=right_band,
        cross_point=cross,
        label_at=label_at,
    )


__all__ = [
    "CrossingNetPrefs",
    "CrossingPointField",
    "CrossingPointKind",
    "CrossingSceneMatch",
    "DEFAULT_CURVE_SAMPLE_COUNT",
    "DEFAULT_BEARING_SAG",
    "DEFAULT_HANGER_DROP",
    "DEFAULT_HANGER_SPACING",
    "DEFAULT_MAX_CONTROL_POINTS",
    "DEFAULT_RESULT_DOCX_NAME",
    "DEFAULT_RESULT_FOLDER_NAME",
    "DEFAULT_SCENE_FOLDER_NAME",
    "DEFAULT_SOURCE_FOLDER_NAME",
    "DEFAULT_SPAN_COLUMN_HEADER",
    "DEFAULT_WORKBOOK_SHEET_NAME",
    "HEADER_CONDUCTOR_TON",
    "HEADER_GUIDE_ROPE_TON",
    "HEADER_HAUL_ROPE_TON",
    "HEADER_HAUL_ROPE_TON_2",
    "LAYER_ANCHOR",
    "LAYER_BEARING",
    "LAYER_CONTROL",
    "LAYER_HANGER",
    "LAYER_LABEL",
    "LAYER_PLAN",
    "LAYER_SYMBOL",
    "POINT_FIELDS",
    "PlanProjection",
    "PulleySymbol",
    "ROPE_TENSION_FIELDS",
    "ROPE_TENSION_HEADERS",
    "RopeTensionField",
    "RopeTensionValue",
    "XY",
    "build_plan_projection",
    "clearance_height",
    "dim_line_offset_point",
    "distance_between",
    "drawing_span",
    "drawing_text_height",
    "field_for_kind",
    "format_rope_label",
    "inconsistent_draw_points",
    "match_scene_from_names",
    "missing_required_points",
    "normalize_prefs",
    "point_on_polyline_at_distance",
    "polyline_length",
    "prefs_from_dict",
    "prefs_to_dict",
    "result_docx_filename",
    "result_dwg_filename",
    "sample_bearing_curve",
    "sample_hanger_segments",
    "sling_ticks",
    "suspicious_point_kinds",
    "support_pulley_symbols",
    "visible_point_fields",
]
