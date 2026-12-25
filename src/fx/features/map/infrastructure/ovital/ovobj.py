"""读取奥维对象文件（``.ovobj``）。

实际存在两代容器，入口会按结果丰度择优：

1. **zlib 压缩容器**（桌面/企业导出）：优先走 MIT 许可的
   `good9527/ovobj-converter`（``pyovobj``）。
2. **未压缩 ``OviO`` 扁平布局**（现场 demo2、阿坝施工标等）：
   ``pyovobj`` 解压会失败，改用本模块的字节扫描。

扁平布局里又有两类坐标记录，必须各用一条路径扫：

* **折线/闭合环**：``<IIqq>`` 头（点数、0、首点纬度、首点经度，整数单位 1e-8 度），
  后面是变长增量流，名称在记录**前面**的样式块里。
* **单点标记（塔位、跨越点）**：``<dd>`` 双精度（纬度在前、经度在后）直接坐标，
  隔 15 字节样式块，紧跟长度前缀 UTF-8 名称。这类记录没有增量流，
  用折线扫描器永远读不到。

坐标增量解码改编自同一仓库；扫描记录、过滤误报和扁平布局解析是本模块实现。
"""

from __future__ import annotations

import math
import re
import struct
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from fx.features.map.infrastructure.ovital.errors import OvitalDecodeError, OvitalFormatError
from fx.features.map.infrastructure.ovital.model import (
    GeometryKind,
    MapDocument,
    MapFeature,
    MapPart,
    SourceCrs,
)
from fx.features.map.infrastructure.ovital.ovobj_pyovobj import read_ovobj_via_pyovobj, try_decompress_ovobj
from fx.features.map.infrastructure.ovital.projection import describe_crs

__all__ = ["read_ovobj_bytes"]

_MAGIC = b"OviO"
_COORD_HEADER = struct.Struct("<IIqq")
_COORD_SCALE = 100_000_000
_CANCEL_CHECK_STRIDE = 65_536

_POINT_HEADER = struct.Struct("<dd")
"""单点标记：双精度纬度、双精度经度，单位是度。"""

_POINT_STYLE_BLOCK = 15
"""双精度坐标与长度前缀名称之间的固定样式块长度。"""

_POINT_NAME_SCAN = 64
"""允许名称比样式块再往后挪的字节数，留一点余量给版本差异。"""

_MIN_RECORD_POINTS = 2
"""一条折线记录至少几个点才收。两点线（交叉跨越）是有效地物，不能按 3 点起算。"""

_NAME_PAD = 16
"""折线记录里名称与坐标头之间允许的填充字节数。样本实测为 5。"""

_COORD_PADDING = 512
"""折线名称回退查找的窗口。紧邻匹配失败时才退回这个老办法。"""

_MAX_NAME_BYTES = 120
"""长度前缀名称的字节上限。"""

_DEGREE_EPSILON = 0.01
"""小于这个值就当作占位坐标（0,0）。文件夹记录用的就是零坐标。"""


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
    span: tuple[int, int]
    """这条记录在文件里占的字节区间，点扫描要跳过它，免得把增量流当成双精度。"""
    paths: list[_Path] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _PointRecord:
    """扫描到的一条单点标记记录。坐标已经是度，不需要增量解码。"""

    id: str
    name: str
    longitude: float
    latitude: float


class _SpanIndex:
    """一组已占用的字节区间，用来判断某个偏移是否落在里面。"""

    __slots__ = ("_ends", "_starts")

    def __init__(self, spans: list[tuple[int, int]]) -> None:
        ordered = sorted(spans)
        self._starts = [start for start, _end in ordered]
        self._ends = [end for _start, end in ordered]

    def __contains__(self, offset: int) -> bool:
        index = bisect_right(self._starts, offset) - 1
        return index >= 0 and offset < self._ends[index]


def read_ovobj_bytes(
    data: bytes,
    *,
    name: str = "",
    should_stop: Callable[[], bool] | None = None,
) -> MapDocument:
    """
    从 ``OviO`` 字节里抽出命名坐标记录。

    先做一次便宜的解压探测：只有确实含 zlib 压缩流时才交给 ``pyovobj``；
    未压缩样本（现场最常见）直接走自研扫描。两条路径都会扫原始字节，
    解压成功时再补扫一份解压载荷，最后取要素更多的那份。
    ``should_stop`` 为真时中止扫描。
    """
    if len(data) < 4 or data[:4] != _MAGIC:
        raise OvitalFormatError("这不是可识别的 OVOBJ 文件。")
    if should_stop is not None and should_stop():
        raise OvitalDecodeError("已取消读取。")

    candidates: list[MapDocument] = []
    # 先做一次便宜的解压探测。未压缩样本（现场最常见）在这里就返回 None，
    # 不必再去调 pyovobj——它要导入 geopandas/shapely，失败前就要一秒多。
    decompressed = try_decompress_ovobj(data)
    if decompressed is not None:
        via_lib = read_ovobj_via_pyovobj(data, name=name)
        if via_lib is not None and via_lib.features:
            candidates.append(via_lib)
            logger.info(
                "pyovobj 解出 {} 个要素 / {} 个点（{}）",
                len(via_lib.features),
                via_lib.point_count,
                Path(name).name or "ovobj",
            )

    for payload, label in _scan_payloads(data, decompressed):
        if should_stop is not None and should_stop():
            raise OvitalDecodeError("已取消读取。")
        try:
            scanned = _scan_ovobj_payload(payload, name=name, should_stop=should_stop)
        except OvitalDecodeError:
            if should_stop is not None and should_stop():
                raise
            continue
        if scanned.features:
            candidates.append(scanned)
            logger.debug(
                "自研扫描（{}）解出 {} 个要素 / {} 个点",
                label,
                len(scanned.features),
                scanned.point_count,
            )

    if not candidates:
        raise OvitalDecodeError("OVOBJ 里没有解出可显示的坐标。文件可能是别的版本。")
    return max(candidates, key=_document_richness)


def _scan_payloads(data: bytes, decompressed: bytes | None = None) -> list[tuple[bytes, str]]:
    """原始字节必扫；若已解压出载荷，再扫一份解压载荷。"""
    payloads: list[tuple[bytes, str]] = [(data, "raw")]
    if decompressed is None:
        decompressed = try_decompress_ovobj(data)
    if decompressed is not None and decompressed != data:
        payloads.append((decompressed, "zlib"))
    return payloads


def _document_richness(document: MapDocument) -> tuple[int, int]:
    """要素数优先，点数次之。用于多条解析路径择优。"""
    return len(document.features), document.point_count


def _scan_ovobj_payload(
    data: bytes,
    *,
    name: str,
    should_stop: Callable[[], bool] | None,
) -> MapDocument:
    """扁平布局扫描：折线增量流 + 双精度点标记。"""
    records = _scan_records(data, should_stop)
    occupied = _SpanIndex([record.span for record in records])
    points = _scan_point_records(data, occupied, should_stop)
    features = tuple(_to_feature(record) for record in records if record.paths)
    features += tuple(_to_point_feature(record) for record in points)
    if not features:
        raise OvitalDecodeError("OVOBJ 里没有解出可显示的坐标。文件可能是别的版本。")
    title = Path(name).stem or "未命名地图"
    return MapDocument(
        name=title,
        source_format="ovobj",
        coordinate_note=describe_crs(SourceCrs.UNKNOWN, ()),
        features=features,
        source_crs=SourceCrs.UNKNOWN,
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


def _to_point_feature(record: _PointRecord) -> MapFeature:
    """把一条单点标记收成点地物。"""
    return MapFeature(
        id=record.id,
        name=record.name or record.id,
        folder="",
        parts=(MapPart(GeometryKind.POINT, ((record.longitude, record.latitude),)),),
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
        if reserved == 0 and 2 <= point_count <= 500_000 and _valid_lon_lat(lon0, lat0):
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
    if reserved != 0 or not _MIN_RECORD_POINTS <= point_count <= 500_000 or not _valid_lon_lat(lon0, lat0):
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

    label = _name_before_header(data, offset)
    if not label:
        return None

    coordinates = [(lon / _COORD_SCALE, lat / _COORD_SCALE) for lon, lat in scaled]
    next_offset = stream_start + consumed
    return (
        _Record(
            id=f"ovobj_{offset:08x}",
            name=label,
            point_count=point_count,
            span=(offset, next_offset),
            paths=_split_paths(coordinates),
        ),
        next_offset,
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


def _name_before_header(data: bytes, header: int) -> str:
    """
    读折线记录的名称。

    名称是长度前缀 UTF-8，样本里紧跟坐标头（中间 5 字节样式）。先按紧邻位置找，
    找不到再退回整段窗口的宽松查找，兼容早期样本里名称离得更远的情况。
    """
    label = _padded_label(data, header, _NAME_PAD)
    if label:
        return label
    begin = max(header - _COORD_PADDING, 0)
    label, _properties = _extract_metadata(data[begin:header])
    return label


def _padded_label(data: bytes, header: int, max_pad: int) -> str:
    """在坐标头前面 ``max_pad`` 字节以内找 ``长度前缀 + 文本 + NUL``。"""
    for pad in range(max_pad + 1):
        terminator = header - pad - 1
        if terminator < 1 or data[terminator] != 0:
            continue
        for length in range(1, _MAX_NAME_BYTES + 1):
            start = terminator - length
            if start < 1 or data[start - 1] != length:
                continue
            try:
                text = data[start:terminator].decode("utf-8")
            except UnicodeDecodeError:
                continue
            if _looks_like_label(text):
                return text
    return ""


def _scan_point_records(
    data: bytes,
    occupied: _SpanIndex,
    should_stop: Callable[[], bool] | None,
) -> list[_PointRecord]:
    """
    扫描单点标记记录。

    这类记录在文件里是双精度 ``(纬度, 经度)``，隔 15 字节样式块后紧跟长度前缀名称。
    它们没有增量流，折线扫描器一条也读不到，塔位点全靠这里。

    ``occupied`` 是折线记录已占用的字节区间：增量流里碰巧出现像经纬度的双精度很常见，
    跳过这些区间才不会把一条线的内部字节读成几十个假点。
    """
    records: list[_PointRecord] = []
    scan = 0
    limit = len(data)
    checked = 0
    while scan + _POINT_HEADER.size + _POINT_STYLE_BLOCK + 1 <= limit:
        checked += 1
        if should_stop is not None and checked % _CANCEL_CHECK_STRIDE == 0 and should_stop():
            raise OvitalDecodeError("已取消读取。")
        if scan in occupied:
            scan += 1
            continue
        latitude, longitude = _POINT_HEADER.unpack_from(data, scan)
        if not _valid_degrees(longitude, latitude):
            scan += 1
            continue
        label = _label_after_point(data, scan)
        if not label:
            scan += 1
            continue
        records.append(
            _PointRecord(
                id=f"ovobj_p{scan:08x}",
                name=label,
                longitude=longitude,
                latitude=latitude,
            )
        )
        scan += _POINT_HEADER.size
    return records


def _label_after_point(data: bytes, offset: int) -> str:
    """读取双精度坐标之后的名称。先按固定样式块，失败再往后小幅搜索。"""
    base = offset + _POINT_HEADER.size
    for extra in range(_POINT_NAME_SCAN):
        index = base + _POINT_STYLE_BLOCK + extra
        if index >= len(data):
            return ""
        length = data[index]
        if not 1 <= length <= _MAX_NAME_BYTES:
            continue
        end = index + 1 + length
        if end >= len(data) or data[end] != 0:
            continue
        try:
            text = data[index + 1 : end].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if _looks_like_label(text):
            return text
    return ""


def _valid_degrees(longitude: float, latitude: float) -> bool:
    """双精度度能否当地理坐标。占位记录是 ``(0, 0)``，必须排除，否则每条文件夹都会变成点。"""
    return (
        -180.0 <= longitude <= 180.0
        and -90.0 <= latitude <= 90.0
        and abs(longitude) > _DEGREE_EPSILON
        and abs(latitude) > _DEGREE_EPSILON
    )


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
    """
    长度前缀里的二进制经常能被误当成汉字。要求大部分字符都像名称，并且含汉字。

    这条较严的判断用于整段窗口的宽松查找：窗口里有几十个长度前缀，放宽就会读到样式字节。
    """
    if not text or text.startswith(("{", "<")) or not all(ch.isprintable() for ch in text):
        return False
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)
    if not has_cjk:
        return False

    def allowed(ch: str) -> bool:
        return "\u4e00" <= ch <= "\u9fff" or (ch.isascii() and (ch.isalnum() or ch in " -_（）()《》.,%"))

    return sum(1 for ch in text if allowed(ch)) / len(text) >= 0.85


def _looks_like_label(text: str) -> bool:
    """
    紧邻坐标的名称。允许 ``0_24``、``2L054``、``3L001/J3L001`` 这类纯 ASCII 杆号。

    只在位置已经确定（名称紧贴坐标头、中间只隔固定样式块）时使用，
    所以可以比 :func:`_looks_like_name` 宽松。
    """
    if not 1 <= len(text) <= _MAX_NAME_BYTES or not all(ch.isprintable() for ch in text):
        return False
    if text.startswith(("{", "<")):
        return False

    def allowed(ch: str) -> bool:
        if "\u4e00" <= ch <= "\u9fff":
            return True
        return ch.isascii() and (ch.isalnum() or ch in " -_（）()《》.,%/:、")

    if sum(1 for ch in text if allowed(ch)) / len(text) < 0.85:
        return False
    # 至少要有两个字母数字，免得单个字节碰巧像个字符。
    return sum(1 for ch in text if ch.isalnum()) >= 2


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
        # 闭合环末尾常补一个重复点，收尾后剩下的那段只有零长度。它紧跟在闭合环后面，
        # 画出来是一个点，不该当地物。除此之外全同顶点的段仍然保留：单点记录就长这样。
        degenerate_tail = paths and paths[-1].closed and all(point == current[0] for point in current[1:])
        if not degenerate_tail:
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
