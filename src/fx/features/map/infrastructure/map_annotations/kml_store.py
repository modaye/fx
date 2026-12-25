"""把标注写回 KML，并从 KML 里读回来。

## 只追加，不改动原有内容

用户的地图是从奥维导出的，里面可能有奥维自己的扩展标签、``gx:Track`` 轨迹、
内联样式。写回时必须**原样保留**，只往 ``Document`` 末尾追加我们自己的东西。

实测两个必须处理的坑：

1. ``ElementTree`` 默认会把默认命名空间改写成 ``ns0:`` 前缀。解决：写之前
   ``register_namespace("", KML_NS)``。
2. 未注册 ``gx`` 命名空间时，``xmlns:gx`` 声明会丢失，``gx:Track`` 变成非法前缀。
   解决：把 ``gx`` 也注册上。

两点都做了之后，往返实测：默认命名空间保留、``gx:`` 声明保留、``gx:Track`` 保留、
中文保留、无 ``ns0:`` 污染。

## 标注存成什么

一个 ``<Folder><name>施工标注</name>``，里面：

* 每个图钉一个 ``Placemark``，``Point`` 存经纬度，``ExtendedData`` 存符号 key、
  标注 id、是否显示名称。
* 每个文本框一个 ``Placemark``，没有几何，``ExtendedData`` 存全文。
* 图例设置存在 Folder 自己的 ``ExtendedData`` 里。

为什么用 ``ExtendedData`` 而不是自定义顶层元素：它是 KML 标准的一部分，
奥维和 Google Earth 都能容忍未知的 ``Data name=`` 条目，不会因此打不开。
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from xml.etree.ElementTree import Element

from loguru import logger

from fx.features.map.infrastructure.map_annotations.model import (
    AnchorCorner,
    AnnotationDocument,
    LineAnnotation,
    NorthArrowSpec,
    PinAnnotation,
    TextBoxAnnotation,
    new_annotation_id,
)

__all__ = [
    "ANNOTATION_FOLDER_NAME",
    "KML_NAMESPACE",
    "empty_annotation_kml",
    "merge_annotations_into_kml",
    "is_owned_annotation_folder",
    "read_annotations_from_kml",
]

KML_NAMESPACE = "http://www.opengis.net/kml/2.2"
GX_NAMESPACE = "http://www.google.com/kml/ext/2.2"

#: 标注文件夹的名字。读回时靠它定位，改动会让旧文件里的标注识别不到。
ANNOTATION_FOLDER_NAME = "施工标注"

#: ExtendedData 里的字段名。全部带前缀，避免和奥维自己的键撞上。
_KEY_ID = "fx:annotationId"
_KEY_KIND = "fx:kind"
_KEY_LABEL = "fx:label"
_KEY_FOLDER = "fx:annotationFolder"
_KEY_SYMBOL = "fx:symbolKey"
_KEY_SHOW_LABEL = "fx:showLabel"
_KEY_TITLE = "fx:textTitle"
_KEY_BODY = "fx:textBody"
_KEY_CORNER = "fx:corner"
_KEY_OFFSET_X = "fx:offsetX"
_KEY_OFFSET_Y = "fx:offsetY"
_KEY_WIDTH = "fx:width"
_KEY_FONT = "fx:fontPx"
_KEY_TITLE_FONT = "fx:titlePx"
_KEY_TITLE_COLOR = "fx:titleColor"
_KEY_BODY_COLOR = "fx:bodyColor"
_KEY_BACKGROUND = "fx:background"
_KEY_BORDER = "fx:border"

_KEY_LEGEND_VISIBLE = "fx:legendVisible"
_KEY_LEGEND_CORNER = "fx:legendCorner"
_KEY_LEGEND_TITLE = "fx:legendTitle"

_KEY_NORTH_VISIBLE = "fx:northVisible"
_KEY_NORTH_X = "fx:northX"
_KEY_NORTH_Y = "fx:northY"
_KEY_NORTH_SIZE = "fx:northSize"
_KEY_LINE_COLOR = "fx:lineColor"
_KEY_LINE_WIDTH = "fx:lineWidth"
_KEY_LINE_SHOW_LENGTH = "fx:showLength"
_KEY_LINE_CURVE = "fx:curve"
_KEY_LINE_VISIBLE = "fx:lineVisible"

_KIND_PIN = "pin"
_KIND_TEXT = "text"
_KIND_LINE = "line"
_KIND_NORTH = "north"

_TAG = f"{{{KML_NAMESPACE}}}"


def _register_namespaces() -> None:
    """注册命名空间，保证写出来的 KML 不被改成 ``ns0:`` 前缀。幂等。"""
    ET.register_namespace("", KML_NAMESPACE)
    ET.register_namespace("gx", GX_NAMESPACE)


def _local(tag: str) -> str:
    """去掉命名空间，只留标签本地名。"""
    return tag.rsplit("}", 1)[-1]


def _find_document(root: Element) -> Element | None:
    """找到 ``Document`` 节点。追加标注都往它下面放。"""
    for child in root:
        if _local(child.tag) == "Document":
            return child
    for element in root.iter():
        if _local(element.tag) == "Document":
            return element
    return None


def _set_data(parent: Element, name: str, value: str, *, keep_empty: bool = False) -> None:
    """往 ``ExtendedData`` 里写一条 ``Data``。``keep_empty`` 为真时空串也留下。"""
    if value == "" and not keep_empty:
        return
    data = ET.SubElement(parent, f"{_TAG}Data", {"name": name})
    ET.SubElement(data, f"{_TAG}value").text = value


def _read_data_map(element: Element) -> dict[str, str]:
    """
    读一个元素下 ``ExtendedData`` 的全部键值。

    ``ExtendedData`` 可能出现在元素自己的层级，因此只读直接子元素里的那个。
    """
    result: dict[str, str] = {}
    for child in element:
        if _local(child.tag) != "ExtendedData":
            continue
        for entry in child:
            if _local(entry.tag) != "Data":
                continue
            name = entry.get("name")
            if not name:
                continue
            value = ""
            for node in entry:
                if _local(node.tag) == "value":
                    value = node.text or ""
                    break
            result[name] = value
    return result


def _remove_existing_annotations(document: Element) -> int:
    """
    删掉之前写进去的标注文件夹。

    写回是**覆盖**语义：用户删掉一个图钉后重新保存，旧的那条必须消失。
    只删我们自己建的文件夹，别的文件夹一律不动。

    返回删掉的文件夹数量。
    """
    parent_of = {child: parent for parent in document.iter() for child in parent}
    owned = [
        element
        for element in document.iter()
        if _local(element.tag) == "Folder" and is_owned_annotation_folder(element)
    ]
    removed = 0
    for folder in reversed(owned):
        parent = parent_of.get(folder)
        if parent is None:
            continue
        parent.remove(folder)
        removed += 1
    return removed


def empty_annotation_kml() -> bytes:
    """一份只有 ``Document`` 的空 KML，给 ``.ovobj`` 旁路标注当底稿。"""
    _register_namespaces()
    root = ET.Element(f"{_TAG}kml")
    ET.SubElement(root, f"{_TAG}Document")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def merge_annotations_into_kml(kml_bytes: bytes, annotations: AnnotationDocument) -> bytes:
    """
    把标注合并进 KML 字节。

    会替换已有的「施工标注」文件夹，其余内容原样保留。

    参数:
        kml_bytes: 原始 KML 字节。
        annotations: 要写入的标注。

    返回:
        新的 KML 字节，带 XML 声明、UTF-8、默认命名空间未被改写。

    异常:
        ValueError: 原文件解析失败，或没有 ``Document`` 节点。
    """
    _register_namespaces()
    payload = kml_bytes[3:] if kml_bytes.startswith(b"\xef\xbb\xbf") else kml_bytes
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError("原 KML 无法解析，不能写回标注。") from exc

    document = _find_document(root)
    if document is None:
        raise ValueError("KML 里没有 Document 节点，不能写回标注。")

    _remove_existing_annotations(document)
    folder = ET.SubElement(document, f"{_TAG}Folder")
    ET.SubElement(folder, f"{_TAG}name").text = ANNOTATION_FOLDER_NAME

    legend = ET.SubElement(folder, f"{_TAG}ExtendedData")
    _set_data(legend, _KEY_FOLDER, "1")
    _set_data(legend, _KEY_LEGEND_VISIBLE, "1" if annotations.legend_visible else "0")
    _set_data(legend, _KEY_LEGEND_CORNER, annotations.legend_corner.value)
    _set_data(legend, _KEY_LEGEND_TITLE, annotations.legend_title)
    if annotations.north_arrow is not None:
        _write_north_arrow(folder, annotations.north_arrow)

    for pin in annotations.pins:
        _write_pin(folder, pin)
    for box in annotations.texts:
        _write_text(folder, box)
    for line in annotations.lines:
        _write_line(folder, line)

    logger.debug(
        "标注已写入 KML: 图钉 {} 个，文本框 {} 个，折线 {} 个，指北针 {}",
        len(annotations.pins),
        len(annotations.texts),
        len(annotations.lines),
        "有" if annotations.north_arrow is not None else "无",
    )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _write_pin(folder: Element, pin: PinAnnotation) -> None:
    """写一个图钉：Point 存坐标，ExtendedData 存展示信息。"""
    placemark = ET.SubElement(folder, f"{_TAG}Placemark")
    ET.SubElement(placemark, f"{_TAG}name").text = pin.label
    data = ET.SubElement(placemark, f"{_TAG}ExtendedData")
    _set_data(data, _KEY_KIND, _KIND_PIN)
    _set_data(data, _KEY_ID, pin.id)
    _set_data(data, _KEY_SYMBOL, pin.symbol_key)
    _set_data(data, _KEY_SHOW_LABEL, "1" if pin.show_label else "0")
    _set_data(data, _KEY_LABEL, pin.label, keep_empty=True)
    point = ET.SubElement(placemark, f"{_TAG}Point")
    ET.SubElement(point, f"{_TAG}coordinates").text = f"{pin.lon:.8f},{pin.lat:.8f},0"


def _write_text(folder: Element, box: TextBoxAnnotation) -> None:
    """
    写一个文本框。

    没有几何——它钉在图幅上，不是经纬度。留一个空的 ``Point`` 会被地图软件
    当成坐标 0,0 的标记，所以干脆不写几何，只靠 ``ExtendedData``。
    """
    placemark = ET.SubElement(folder, f"{_TAG}Placemark")
    ET.SubElement(placemark, f"{_TAG}name").text = box.title or "文本框"
    data = ET.SubElement(placemark, f"{_TAG}ExtendedData")
    _set_data(data, _KEY_KIND, _KIND_TEXT)
    _set_data(data, _KEY_ID, box.id)
    _set_data(data, _KEY_TITLE, box.title)
    _set_data(data, _KEY_BODY, box.body)
    _set_data(data, _KEY_CORNER, box.corner.value)
    _set_data(data, _KEY_OFFSET_X, f"{box.offset_x:.1f}")
    _set_data(data, _KEY_OFFSET_Y, f"{box.offset_y:.1f}")
    _set_data(data, _KEY_WIDTH, str(box.width_px))
    _set_data(data, _KEY_FONT, str(box.font_px))
    _set_data(data, _KEY_TITLE_FONT, str(box.title_px))
    _set_data(data, _KEY_TITLE_COLOR, box.title_color)
    _set_data(data, _KEY_BODY_COLOR, box.body_color)
    _set_data(data, _KEY_BACKGROUND, box.background)
    _set_data(data, _KEY_BORDER, "1" if box.border else "0")


def _write_line(folder: Element, line: LineAnnotation) -> None:
    """写一条折线：LineString 存顶点，ExtendedData 存样式。"""
    if not line.is_valid:
        return
    placemark = ET.SubElement(folder, f"{_TAG}Placemark")
    ET.SubElement(placemark, f"{_TAG}name").text = line.label
    data = ET.SubElement(placemark, f"{_TAG}ExtendedData")
    _set_data(data, _KEY_KIND, _KIND_LINE)
    _set_data(data, _KEY_LABEL, line.label, keep_empty=True)
    _set_data(data, _KEY_ID, line.id)
    _set_data(data, _KEY_LINE_COLOR, line.color)
    _set_data(data, _KEY_LINE_WIDTH, f"{line.width_px:.2f}")
    _set_data(data, _KEY_LINE_SHOW_LENGTH, "1" if line.show_length else "0")
    _set_data(data, _KEY_LINE_CURVE, "1" if line.curve else "0")
    _set_data(data, _KEY_LINE_VISIBLE, "1" if line.visible else "0")
    line_string = ET.SubElement(placemark, f"{_TAG}LineString")
    coords = " ".join(f"{lon:.8f},{lat:.8f},0" for lon, lat in line.vertices)
    ET.SubElement(line_string, f"{_TAG}coordinates").text = coords


def _write_north_arrow(folder: Element, spec: NorthArrowSpec) -> None:
    """指北针没有地理坐标，只靠 ExtendedData 存图幅比例位置。"""
    placemark = ET.SubElement(folder, f"{_TAG}Placemark")
    ET.SubElement(placemark, f"{_TAG}name").text = "指北针"
    data = ET.SubElement(placemark, f"{_TAG}ExtendedData")
    _set_data(data, _KEY_KIND, _KIND_NORTH)
    _set_data(data, _KEY_NORTH_VISIBLE, "1" if spec.visible else "0")
    _set_data(data, _KEY_NORTH_X, f"{spec.x:.6f}")
    _set_data(data, _KEY_NORTH_Y, f"{spec.y:.6f}")
    _set_data(data, _KEY_NORTH_SIZE, str(spec.size_px))


def read_annotations_from_kml(kml_bytes: bytes) -> AnnotationDocument:
    """
    从 KML 字节里读回标注。

    找不到标注文件夹时返回空文档——这是正常情况（用户还没加过标注），不是错误。

    参数:
        kml_bytes: KML 字节。

    返回:
        :class:`AnnotationDocument`。解析不出任何东西时是空的。
    """
    _register_namespaces()
    payload = kml_bytes[3:] if kml_bytes.startswith(b"\xef\xbb\xbf") else kml_bytes
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        logger.warning("读取标注失败，KML 无法解析: {}", exc)
        return AnnotationDocument()

    folder = _find_annotation_folder(root)
    if folder is None:
        return AnnotationDocument()

    document = AnnotationDocument()
    legend = _read_data_map(folder)
    if legend:
        document.legend_visible = legend.get(_KEY_LEGEND_VISIBLE, "1") != "0"
        document.legend_title = legend.get(_KEY_LEGEND_TITLE, "图例") or "图例"
        document.legend_corner = _parse_corner(legend.get(_KEY_LEGEND_CORNER, ""), AnchorCorner.BOTTOM_RIGHT)

    for child in folder:
        if _local(child.tag) != "Placemark":
            continue
        data = _read_data_map(child)
        kind = data.get(_KEY_KIND, "")
        if kind == _KIND_PIN:
            pin = _read_pin(child, data)
            if pin is not None:
                document.pins.append(pin)
        elif kind == _KIND_TEXT:
            document.texts.append(_read_text(data))
        elif kind == _KIND_LINE:
            line = _read_line(child, data)
            if line is not None:
                document.lines.append(line)
        elif kind == _KIND_NORTH:
            document.north_arrow = _read_north_arrow(data)
    logger.debug(
        "从 KML 读回标注: 图钉 {} 个，文本框 {} 个，折线 {} 个，指北针 {}",
        len(document.pins),
        len(document.texts),
        len(document.lines),
        "有" if document.north_arrow is not None else "无",
    )
    return document


def is_owned_annotation_folder(folder: Element) -> bool:
    """本应用写入的标注文件夹。只认 ``fx:`` 标记，用户自建的同名文件夹不算。"""
    data = _read_data_map(folder)
    if data.get(_KEY_FOLDER) == "1" or _KEY_LEGEND_VISIBLE in data:
        return True
    for child in folder:
        if _local(child.tag) != "Placemark":
            continue
        if _read_data_map(child).get(_KEY_KIND):
            return True
    return False


def _find_annotation_folder(root: Element) -> Element | None:
    """找到本应用的标注文件夹。没有标记的同名文件夹留给项目对象。"""
    for element in root.iter():
        if _local(element.tag) != "Folder":
            continue
        if is_owned_annotation_folder(element):
            return element
    return None


def _parse_corner(text: str, fallback: AnchorCorner) -> AnchorCorner:
    """把存下来的角名还原成枚举。认不出时用默认值，不抛异常。"""
    try:
        return AnchorCorner(text)
    except ValueError:
        return fallback


def _read_float(data: dict[str, str], key: str, fallback: float) -> float:
    """读一个浮点字段。缺失或格式错误时用默认值。"""
    try:
        return float(data[key])
    except (KeyError, ValueError):
        return fallback


def _read_int(data: dict[str, str], key: str, fallback: int) -> int:
    """读一个整数字段。"""
    try:
        return int(float(data[key]))
    except (KeyError, ValueError):
        return fallback


def _read_pin(placemark: Element, data: dict[str, str]) -> PinAnnotation | None:
    """读一个图钉。坐标读不出来时返回 ``None``。"""
    coordinates = ""
    for element in placemark.iter():
        if _local(element.tag) == "coordinates" and element.text:
            coordinates = element.text.strip()
            break
    if not coordinates:
        return None
    first = coordinates.split()[0]
    bits = first.split(",")
    if len(bits) < 2:
        return None
    try:
        lon = float(bits[0])
        lat = float(bits[1])
    except ValueError:
        return None

    symbol_key = data.get(_KEY_SYMBOL, "")
    if _KEY_LABEL in data:
        label = data[_KEY_LABEL]
    else:
        label = ""
        for node in placemark:
            if _local(node.tag) == "name" and node.text:
                label = node.text.strip()
                break
        if label == symbol_key:
            label = ""
    show_label = data.get(_KEY_SHOW_LABEL, "1") != "0"
    if not symbol_key:
        return None
    return PinAnnotation(
        id=data.get(_KEY_ID) or new_annotation_id(),
        symbol_key=symbol_key,
        lon=lon,
        lat=lat,
        label=label,
        show_label=show_label,
    )


def _read_line(placemark: Element, data: dict[str, str]) -> LineAnnotation | None:
    """读一条折线。顶点不足时返回 ``None``。"""
    coordinates = ""
    for element in placemark.iter():
        if _local(element.tag) == "coordinates" and element.text:
            coordinates = element.text.strip()
            break
    if not coordinates:
        return None
    # 标准 KML：空格分段，段内逗号分隔 lon,lat[,alt]。
    vertices: list[tuple[float, float]] = []
    for token in coordinates.split():
        bits = token.split(",")
        if len(bits) < 2:
            continue
        try:
            vertices.append((float(bits[0]), float(bits[1])))
        except ValueError:
            continue
    if len(vertices) < 2:
        return None
    if _KEY_LABEL in data:
        label = data[_KEY_LABEL]
    else:
        label = ""
        for node in placemark:
            if _local(node.tag) == "name" and node.text:
                label = node.text.strip()
                break
        if label == "折线":
            label = ""
    return LineAnnotation(
        id=data.get(_KEY_ID) or new_annotation_id(),
        vertices=tuple(vertices),
        label=label,
        color=data.get(_KEY_LINE_COLOR, "#C62828") or "#C62828",
        width_px=_read_float(data, _KEY_LINE_WIDTH, 2.0),
        show_length=data.get(_KEY_LINE_SHOW_LENGTH, "1") != "0",
        curve=data.get(_KEY_LINE_CURVE, "0") == "1",
        visible=data.get(_KEY_LINE_VISIBLE, "1") != "0",
    )


def _read_north_arrow(data: dict[str, str]) -> NorthArrowSpec:
    """读指北针规格。"""
    return NorthArrowSpec(
        x=_read_float(data, _KEY_NORTH_X, 0.92),
        y=_read_float(data, _KEY_NORTH_Y, 0.08),
        size_px=max(24, _read_int(data, _KEY_NORTH_SIZE, 56)),
        visible=data.get(_KEY_NORTH_VISIBLE, "1") != "0",
    )


def _read_text(data: dict[str, str]) -> TextBoxAnnotation:
    """读一个文本框。字段缺失时逐项回退到默认值。"""
    return TextBoxAnnotation(
        id=data.get(_KEY_ID) or new_annotation_id(),
        title=data.get(_KEY_TITLE, ""),
        body=data.get(_KEY_BODY, ""),
        corner=_parse_corner(data.get(_KEY_CORNER, ""), AnchorCorner.BOTTOM_LEFT),
        offset_x=_read_float(data, _KEY_OFFSET_X, 0.0),
        offset_y=_read_float(data, _KEY_OFFSET_Y, 0.0),
        width_px=_read_int(data, _KEY_WIDTH, 420),
        font_px=_read_int(data, _KEY_FONT, 13),
        title_px=_read_int(data, _KEY_TITLE_FONT, 15),
        title_color=data.get(_KEY_TITLE_COLOR, "#E65100"),
        body_color=data.get(_KEY_BODY_COLOR, "#212121"),
        background=data.get(_KEY_BACKGROUND, "#FFFFFF"),
        border=data.get(_KEY_BORDER, "1") != "0",
    )
