"""
把奥维地图导出成 DXF。

## 坐标

CAD 里量出来的长度必须是米，所以先纠偏到 WGS84，再投到高斯-克吕格 3 度带
（CGCS2000，带号按数据经度自动选取）。不用 Web 墨卡托：那是等角圆柱投影，
距离不能直接量，只有屏幕显示合适。

## 图层

线、点、标注分三层写，颜色用 AutoCAD 索引色。图层通过 ``cadcore.add_layer``
显式创建——``cadcore`` 不会因为实体引用了某个图层名就自动登记它，
缺失时实体会被 CAD 并回 ``0`` 层，图层信息静默丢失。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from pyproj import CRS, Transformer

from fx.features.map.infrastructure.ovital.model import GeometryKind, MapDocument, MapFeature

__all__ = [
    "DxfExportResult",
    "GaussKruger",
    "export_document_to_dxf",
    "plan_projection",
]

_LAYER_LINES = "线路"
"""折线与闭合环所在的图层。"""

_LAYER_POINTS = "塔位点"
"""点标记所在的图层。"""

_LAYER_LABELS = "标注"
"""塔位名称文字所在的图层。"""

_LABEL_HEIGHT_RATIO = 0.012
"""文字高度相对整图对角线的比例。真实工程图常用 2~5 米字高。"""

_LABEL_MIN_HEIGHT = 1.0
_LABEL_MAX_HEIGHT = 25.0
_LABEL_OFFSET_RATIO = 0.8
"""文字离点的偏移，按字高计。"""

_LAYER_COLOR_INDEX = {_LAYER_LINES: 5, _LAYER_POINTS: 1, _LAYER_LABELS: 3}
"""AutoCAD 颜色索引：5 蓝、1 红、3 绿。"""


@dataclass(frozen=True, slots=True)
class GaussKruger:
    """一条数据适用的高斯-克吕格投影参数。"""

    epsg: int
    zone: int
    central_meridian: int
    with_zone_prefix: bool

    @property
    def label(self) -> str:
        """给用户看的说明，写进状态栏和导出摘要。"""
        prefix = "带带号" if self.with_zone_prefix else "不带带号"
        return f"CGCS2000 高斯-克吕格 3 度带 第 {self.zone} 带（中央经线 {self.central_meridian}°E，{prefix}）"


@dataclass
class DxfExportResult:
    """导出结果：写入的文件、坐标参数和各类对象数量。"""

    path: Path
    projection: GaussKruger
    line_count: int = 0
    point_count: int = 0
    label_count: int = 0
    skipped: list[str] = field(default_factory=list)
    """没有导出成功的地物名称，便于用户核对。"""

    @property
    def entity_count(self) -> int:
        """写进 DXF 的实体总数。"""
        return self.line_count + self.point_count + self.label_count

    def summary(self) -> str:
        """一句话结果，直接给状态栏和完成对话框用。"""
        return (
            f"{self.line_count} 条线、{self.point_count} 个点、{self.label_count} 个标注；"
            f"{self.projection.label}"
        )


def plan_projection(bounds: tuple[float, float, float, float] | None) -> GaussKruger:
    """
    按数据范围选 3 度带。

    3 度带带号 ``zone = round(lon / 3)``，中央经线 ``zone * 3``。带号写在前两位的
    EPSG 编码（``4522`` = 第 34 带带带号）和只写东坐标的编码（``4543`` = 中央经线 102°）
    差 21，因此用带号反查，避免手写映射表出错。

    没有范围时退回阿坝一带常用的第 34 带。
    """
    if bounds is None:
        return _gauss_kruger_for_zone(34)
    min_lon, _min_lat, max_lon, _max_lat = bounds
    center = (min_lon + max_lon) / 2
    zone = max(1, min(45, round(center / 3)))
    return _gauss_kruger_for_zone(zone)


def _gauss_kruger_for_zone(zone: int) -> GaussKruger:
    """
    由带号得到 EPSG 编码。

    EPSG 里 CGCS2000 的 3 度带分两套，编码并不连续，实测对应关系是：

    * 带带号前缀：``EPSG = 4488 + zone``（第 25 带 = 4513，第 34 带 = 4522）
    * 不带前缀：``EPSG = 4509 + zone``（第 25 带 = 4534，第 34 带 = 4543）

    两者不能互换：带前缀的东坐标约 3462 万米，不带前缀约 62 万米，
    差一个带号前缀就差了 34 个百万位。这里用带前缀那套，与施工图惯例一致。
    """
    central_meridian = zone * 3
    epsg = 4488 + zone
    if not _epsg_exists(epsg):
        logger.warning("EPSG:{} 不在本机 pyproj 数据库里，仍按第 {} 带输出", epsg, zone)
    return GaussKruger(
        epsg=epsg,
        zone=zone,
        central_meridian=central_meridian,
        with_zone_prefix=True,
    )


def _epsg_without_prefix(zone: int) -> int:
    """不带带号前缀的 3 度带编码，供不需要前缀的 CAD 模板使用。"""
    return 4509 + zone


def _epsg_exists(epsg: int) -> bool:
    """EPSG 编码是否可用，避免拼错时到投影阶段才报错。"""
    try:
        CRS.from_epsg(epsg)
    except Exception:  # noqa: BLE001
        return False
    return True


def export_document_to_dxf(
    document: MapDocument,
    target: Path,
    *,
    include_points: bool = True,
    include_labels: bool = True,
    with_zone_prefix: bool = True,
) -> DxfExportResult:
    """
    把地图写成 DXF 文件。

    ``target`` 的父目录必须已存在。写入失败时异常向上抛，由调用方提示用户。
    坐标先纠偏到 WGS84 再投到高斯-克吕格平面，单位米。
    """
    import cadcore  # 延迟导入：缺扩展时只有导出不可用，不影响预览

    bounds = document.bounds()
    projection = plan_projection(bounds)
    # 不带带号前缀的那套编码与带前缀相差 21（第 34 带：4522 → 4543）。
    epsg = projection.epsg if with_zone_prefix else _epsg_without_prefix(projection.zone)
    transformer = Transformer.from_crs("EPSG:4490", f"EPSG:{epsg}", always_xy=True)
    projector = _Wgs84Projector(document, transformer)

    drawing = cadcore.CadDocument.new()
    _create_layers(drawing, include_points=include_points, include_labels=include_labels)
    result = DxfExportResult(path=target, projection=projection)
    label_height = _label_height(projector, bounds)

    for feature in document.features:
        _write_feature(drawing, feature, projector, result, label_height, include_points, include_labels)

    drawing.save(str(target))
    logger.info(
        "DXF 导出完成: path={} lines={} points={} labels={} projection={}",
        target,
        result.line_count,
        result.point_count,
        result.label_count,
        projection.label,
    )
    return result


def _create_layers(drawing: object, *, include_points: bool, include_labels: bool) -> None:
    """
    先建好图层并指定颜色，再写实体。

    ``cadcore.add_layer`` 只在图层不存在时创建，重复调用返回 ``False``，所以这里不需要判重。
    必须在写实体之前调用：图层表里没有的名字，实体会落到 ``0`` 层。
    """
    wanted = [(name, colour) for name, colour in _LAYER_COLOR_INDEX.items() if name == _LAYER_LINES]
    if include_points:
        wanted.append((_LAYER_POINTS, _LAYER_COLOR_INDEX[_LAYER_POINTS]))
    if include_labels:
        wanted.append((_LAYER_LABELS, _LAYER_COLOR_INDEX[_LAYER_LABELS]))
    for name, colour in wanted:
        try:
            drawing.add_layer(name, colour)
        except Exception as exc:  # noqa: BLE001
            # 旧版 cadcore 没有 add_layer；此时实体仍会落到 0 层，几何不受影响。
            logger.warning("创建图层失败（cadcore 版本过旧？）: name={} 错误={}", name, exc)
            return


class _Wgs84Projector:
    """把 ``(经度, 纬度)`` 直接投到目标平面，顺带统一纠偏。"""

    __slots__ = ("_source", "_transformer")

    def __init__(self, document: MapDocument, transformer: Transformer) -> None:
        self._transformer = transformer
        self._source = document.source_crs

    def project(self, lon: float, lat: float) -> tuple[float, float]:
        """单个点到平面坐标（米）。"""
        x, y = self._transformer.transform(lon, lat)
        return float(x), float(y)

    def project_many(self, vertices: tuple[tuple[float, float], ...]) -> list[tuple[float, float]]:
        """一批点，顺序与输入一致。"""
        return [self.project(lon, lat) for lon, lat in vertices]


def _write_feature(
    drawing: object,
    feature: MapFeature,
    projector: _Wgs84Projector,
    result: DxfExportResult,
    label_height: float,
    include_points: bool,
    include_labels: bool,
) -> None:
    """写一个地物的全部几何。单段失败只记录名称，不中断整张图。"""
    try:
        for part in feature.parts:
            if part.kind is GeometryKind.POINT:
                if not include_points:
                    continue
                for lon, lat in part.vertices:
                    x, y = projector.project(lon, lat)
                    drawing.add_point(x, y, layer=_LAYER_POINTS)
                    result.point_count += 1
                    if include_labels and feature.name:
                        drawing.add_text(
                            x + label_height * _LABEL_OFFSET_RATIO,
                            y + label_height * _LABEL_OFFSET_RATIO,
                            label_height,
                            feature.name,
                            layer=_LAYER_LABELS,
                        )
                        result.label_count += 1
                continue
            flat = projector.project_many(part.vertices)
            if len(flat) < 2:
                continue
            drawing.add_polyline(flat, closed=part.kind is GeometryKind.RING, layer=_LAYER_LINES)
            result.line_count += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning("地物写入 DXF 失败: name={!r} 错误={}", feature.name, exc)
        result.skipped.append(feature.name)


def _label_height(projector: _Wgs84Projector, bounds: tuple[float, float, float, float] | None) -> float:
    """按整图对角线估算字高，保证远近工程都能看清。"""
    if bounds is None:
        return _LABEL_MIN_HEIGHT
    min_lon, min_lat, max_lon, max_lat = bounds
    x0, y0 = projector.project(min_lon, min_lat)
    x1, y1 = projector.project(max_lon, max_lat)
    diagonal = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    height = diagonal * _LABEL_HEIGHT_RATIO
    return min(max(height, _LABEL_MIN_HEIGHT), _LABEL_MAX_HEIGHT)
