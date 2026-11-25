"""读取奥维对象文件（``.ovobj``）。

这是对样本格式的逆向读取，不是官方规格，目前对照 ``demo2.ovobj`` 校验。
坐标增量解码改编自 MIT 许可的 good9527/ovobj-converter：

https://github.com/good9527/ovobj-converter

只借用那段变长增量解码。扫描记录、过滤误报和转成 :class:`MapDocument`
是本模块自己的实现，不依赖 GeoPandas 或 Shapely。
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fx.services.ovital.errors import OvitalDecodeError, OvitalFormatError
from fx.services.ovital.model import GeometryKind, MapDocument, MapFeature, MapPart

__all__ = ["read_ovobj_bytes"]

_MAGIC = b"OviO"
_COORD_HEADER = struct.Struct("<IIqq")
_COORD_SCALE = 100_000_000
_CANCEL_CHECK_STRIDE = 65_536


@dataclass
class _Path:
    """一条连续折线。``closed`` 表示首尾坐标完全相同。"""

    coordinates: list[tuple[float, float]]
    closed: bool = False


@dataclass
class _Record:
    """扫描到的一条坐标记录，转成 ``MapFeature`` 之前的中间结果。"""

    id: str
    name: str
    point_count: int
    paths: list[_Path] = field(default_factory=list)


def read_ovobj_bytes(
    data: bytes,
    *,
    name: str = "",
    should_stop: Callable[[], bool] | None = None,
) -> MapDocument:
    """
    从 ``OviO`` 字节里抽出命名坐标记录。

    ``should_stop`` 为真时中止扫描。调用方用它响应页签关闭，避免大文件还在扫时线程退不掉。
    """
    if len(data) < 4 or data[:4] != _MAGIC:
        raise OvitalFormatError("这不是可识别的 OVOBJ 文件。")

    records = _scan_records(data, should_stop)
    features = tuple(_to_feature(record) for record in records if record.paths)
    if not features:
        raise OvitalDecodeError("OVOBJ 里没有解出可显示的坐标。文件可能是别的版本。")
    title = Path(name).stem or "未命名地图"
    return MapDocument(
        name=title,
        source_format="ovobj",
        coordinate_note="经纬度（度）。OVOBJ 未标注坐标系，按地理坐标直接显示，未做投影换算。",
        features=features,
    )


def _to_feature(record: _Record) -> MapFeature:
    """把一条扫描记录收成地物。单点画成点，闭合路径画成环。"""
    parts: list[MapPart] = []
    for path in record.paths:
        if len(path.coordinates) == 1:
            parts.append(MapPart(GeometryKind.POINT, tuple(path.coordinates)))
        elif path.closed:
            parts.append(MapPart(GeometryKind.RING, tuple(path.coordinates)))
        elif len(path.coordinates) >= 2:
            parts.append(MapPart(GeometryKind.LINE, tuple(path.coordinates)))
    return MapFeature(
        id=record.id,
        name=record.name or record.id,
        folder="",
        parts=tuple(parts),
    )


def _scan_records(data: bytes, should_stop: Callable[[], bool] | None) -> list[_Record]:
    """按字节扫描坐标头。命中一条完整记录后从它的结尾继续，避免把坐标流再认成下一条。"""
    records: list[_Record] = []
    scan = 4
    metadata_start = 0
    checked = 0
    limit = len(data)
    while scan + _COORD_HEADER.size <= limit:
        checked += 1
        if should_stop is not None and checked % _CANCEL_CHECK_STRIDE == 0 and should_stop():
            raise OvitalDecodeError("已取消读取。")
        point_count, reserved, lat0, lon0 = _COORD_HEADER.unpack_from(data, scan)
        if reserved == 0 and 3 <= point_count <= 500_000 and _valid_lon_lat(lon0, lat0):
            parsed = _parse_record(data, scan, metadata_start)
            if parsed is not None:
                record, next_offset = parsed
                if next_offset > scan:
                    records.append(record)
                    metadata_start = next_offset
                    scan = next_offset
                    continue
        scan += 1
    return records


def _parse_record(data: bytes, offset: int, metadata_start: int) -> tuple[_Record, int] | None:
    """尝试把 ``offset`` 处当成一条坐标记录。对不上就返回 ``None``，扫描器继续往后看。"""
    point_count, reserved, lat0, lon0 = _COORD_HEADER.unpack_from(data, offset)
    if reserved != 0 or not 1 <= point_count <= 500_000 or not _valid_lon_lat(lon0, lat0):
        return None
    # 样本里有些图标字节很像坐标头，但锚点在原点附近，不是地理要素。
    if abs(lon0) <= 100 and abs(lat0) <= 100:
        return None

    stream_start = offset + _COORD_HEADER.size
    try:
        deltas, consumed = _decode_delta_stream(memoryview(data)[stream_start:], point_count)
    except OvitalDecodeError:
        return None
    if len(deltas) != point_count - 1:
        return None

    lon_i = lon0
    lat_i = lat0
    scaled: list[tuple[int, int]] = [(lon_i, lat_i)]
    for delta_lat, delta_lon in deltas:
        lat_i += delta_lat
        lon_i += delta_lon
        if not _valid_lon_lat(lon_i, lat_i):
            return None
        scaled.append((lon_i, lat_i))

    metadata_begin = max(metadata_start, offset - 512, 0)
    label, _properties = _extract_metadata(data[metadata_begin:offset])
    if not label:
        return None

    coordinates = [(lon / _COORD_SCALE, lat / _COORD_SCALE) for lon, lat in scaled]
    return (
        _Record(
            id=f"ovobj_{offset:08x}",
            name=label,
            point_count=point_count,
            paths=_split_paths(coordinates),
        ),
        stream_start + consumed,
    )


def _decode_delta_stream(stream: bytes | memoryview, point_count: int) -> tuple[list[tuple[int, int]], int]:
    """
    解码变长经纬度增量。

    返回 ``[(纬度增量, 经度增量), ...]`` 和消耗的字节数。整数坐标的单位是 1e-8 度。

    标签布局：最高位是纬度符号，次高位是经度符号，低 6 位是宽度字。
    ``k = word // 4`` 个字节里装着两个无符号数。纬度幅度左移过 1 位，解码时右移 1 位。
    """
    pos = 0
    deltas: list[tuple[int, int]] = []
    size = len(stream)
    for _ in range(point_count - 1):
        if pos >= size:
            raise OvitalDecodeError("坐标流在点还没读完时就结束了。")
        tag = stream[pos]
        pos += 1
        sign_lat = -1 if (tag & 0x80) else 1
        sign_lon = -1 if (tag & 0x40) else 1
        word = tag & 0x3F
        if word == 0:
            deltas.append((0, 0))
            continue
        k = word // 4
        carry = word % 4
        if not 1 <= k <= 8 or pos + k > size:
            raise OvitalDecodeError("坐标增量宽度无法识别。")
        chunk = stream[pos : pos + k]
        pos += k
        lat_mag, lon_mag = _unpack_pair(k, carry, chunk)
        deltas.append((sign_lat * (lat_mag >> 1), sign_lon * lon_mag))
    return deltas, pos


def _unpack_pair(k: int, carry: int, chunk: bytes | memoryview) -> tuple[int, int]:
    """按宽度 ``k`` 拆出纬度、经度两个无符号幅度。"""
    if k == 1:
        return (carry << 4) | (chunk[0] >> 4), chunk[0] & 0x0F
    if k == 2:
        return (carry << 8) | chunk[0], chunk[1]
    if k == 3:
        return (carry << 12) | (chunk[0] << 4) | (chunk[1] >> 4), ((chunk[1] & 0x0F) << 8) | chunk[2]
    if k == 4:
        return (carry << 16) | (chunk[0] << 8) | chunk[1], (chunk[2] << 8) | chunk[3]
    if k == 5:
        return (
            (carry << 20) | (chunk[0] << 12) | (chunk[1] << 4) | (chunk[2] >> 4),
            ((chunk[2] & 0x0F) << 16) | (chunk[3] << 8) | chunk[4],
        )
    if k == 6:
        return (
            (carry << 24) | (chunk[0] << 16) | (chunk[1] << 8) | chunk[2],
            (chunk[3] << 16) | (chunk[4] << 8) | chunk[5],
        )
    if k == 7:
        return (
            (carry << 28) | (chunk[0] << 20) | (chunk[1] << 12) | (chunk[2] << 4) | (chunk[3] >> 4),
            ((chunk[3] & 0x0F) << 24) | (chunk[4] << 16) | (chunk[5] << 8) | chunk[6],
        )
    return (carry << 32) | int.from_bytes(chunk[:4], "big"), int.from_bytes(chunk[4:8], "big")


def _extract_metadata(region: bytes) -> tuple[str, dict[str, Any]]:
    """从坐标记录前面一小段字节里取名称。只要靠近本条记录、像人名或地名的标签。"""
    properties: dict[str, Any] = {}
    for key_raw, value_raw in re.findall(rb'"([^"\x00\r\n]{1,80})"\s*:\s*"([^"\x00\r\n]{0,512})"', region):
        key = _decode_text(key_raw)
        value = _decode_text(value_raw)
        if key and value is not None:
            properties[key] = value

    labels: list[str] = []
    for index in range(max(0, len(region) - 2)):
        length = region[index]
        if not 2 <= length <= 120:
            continue
        end = index + 1 + length
        if end >= len(region) or region[end] != 0:
            continue
        try:
            text = region[index + 1 : end].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if _looks_like_name(text):
            labels.append(text)

    name = labels[-1] if labels else str(properties.get("name", ""))
    return name, properties


def _looks_like_name(text: str) -> bool:
    """长度前缀里的二进制经常能被误当成汉字。要求大部分字符都像名称。"""
    if not text or text.startswith(("{", "<")) or not all(ch.isprintable() for ch in text):
        return False
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
    if not has_cjk:
        return False

    def allowed(ch: str) -> bool:
        return "\u4e00" <= ch <= "\u9fff" or (ch.isascii() and (ch.isalnum() or ch in " -_（）()《》.,%"))

    return sum(1 for ch in text if allowed(ch)) / len(text) >= 0.85


def _decode_text(raw: bytes) -> str | None:
    """尝试把一段属性字节解成可打印文本。"""
    for encoding in ("utf-8", "gb18030", "gbk"):
        try:
            value = raw.decode(encoding).strip("\x00\t\r\n ")
        except UnicodeDecodeError:
            continue
        if value and all(ch.isprintable() for ch in value):
            return value
    return None


def _valid_lon_lat(lon_i: int, lat_i: int) -> bool:
    """整数坐标是否落在经纬度范围内。单位是 1e-8 度。"""
    return -180 * _COORD_SCALE <= lon_i <= 180 * _COORD_SCALE and -90 * _COORD_SCALE <= lat_i <= 90 * _COORD_SCALE


def _split_paths(coordinates: list[tuple[float, float]]) -> list[_Path]:
    """
    把一条扁平台的坐标拆成闭合环和连续折线。

    相邻点的近似距离超过 0.5 度时切开。这只影响显示，避免一条记录里相距很远的部件连成直线。
    """
    paths: list[_Path] = []
    current: list[tuple[float, float]] = []

    def flush() -> None:
        nonlocal current
        if not current:
            return
        closed = len(current) >= 4 and current[0] == current[-1]
        paths.append(_Path(coordinates=current, closed=closed))
        current = []

    for point in coordinates:
        if current and _gap_degrees(current[-1], point) > 0.5:
            flush()
        current.append(point)
        if len(current) >= 4 and current[0] == current[-1]:
            flush()
    flush()
    return paths


def _gap_degrees(left: tuple[float, float], right: tuple[float, float]) -> float:
    """两点的近似地理距离，单位是度。经度差按纬度收缩，避免高纬被拉长。"""
    mean_lat = math.radians((left[1] + right[1]) * 0.5)
    dx = (right[0] - left[0]) * math.cos(mean_lat)
    dy = right[1] - left[1]
    return math.hypot(dx, dy)
