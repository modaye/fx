"""跨越封网 Application 稳定 DTO。"""

from __future__ import annotations

from dataclasses import dataclass, field

from fx.domain.dtos import NodeDTO
from fx.features.crossing_net.domain.crossing_net import (
    CrossingNetPrefs,
    CrossingPointKind,
    CrossingSceneMatch,
    RopeTensionValue,
    XY,
)


@dataclass
class CrossingPointsTable:
    """某一档号在点位表中的一行。"""

    span_name: str
    points: dict[CrossingPointKind, XY] = field(default_factory=dict)
    rope_tensions: list[RopeTensionValue] = field(default_factory=list)
    scale_x: float | None = None
    scale_y: float | None = None
    bearing_sag: float | None = None
    row_1based: int | None = None


@dataclass(frozen=True, slots=True)
class CrossingSceneContext:
    """已命中场景时的完整上下文。"""

    match: CrossingSceneMatch
    prefs: CrossingNetPrefs
    dwg_node: NodeDTO
    data_workbook: NodeDTO | None = None


@dataclass(frozen=True, slots=True)
class BatchCreateResult:
    """批量建档摘要。"""

    created_spans: tuple[str, ...]
    skipped_spans: tuple[str, ...]
    scene_folder_id: str


@dataclass(frozen=True, slots=True)
class SpanRenameResult:
    """档号重命名摘要。"""

    old_name: str
    new_name: str
    folder_renamed: bool
    table_updated: bool


@dataclass(frozen=True, slots=True)
class CrossingNetDrawResult:
    """一次绘制的摘要。"""

    ok: bool
    message: str
    curve_points: int = 0
    line_count: int = 0
    hanger_count: int = 0
    label_count: int = 0
    symbol_count: int = 0
    plan_drawn: bool = False
