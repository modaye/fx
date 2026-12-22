"""xlsx/xlsm 的 OOXML 部件定位与原始 XML 读取。

工作表名 → zip 部件、合并单元格区间、``dimension`` 声明这三件事都只能从部件字节里读，
pandas / openpyxl 都不直接暴露，故集中在此。
"""

from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree as ET
import re
import zipfile


def strip_ooxml_local_tag(tag: str) -> str:
    """去掉 Clark 记法命名空间前缀，便于与本地标签名比较。"""
    return tag.rpartition("}")[2] if "}" in tag else tag


def _xl_relationship_target_to_zip_member(target: str) -> str:
    """将 workbook.rels 中的 ``Target`` 转为 zip 内路径（如 ``xl/worksheets/sheet1.xml``）。"""
    t = target.replace("\\", "/").strip()
    if t.startswith("/xl/"):
        return t.lstrip("/")
    if t.startswith("xl/"):
        return t
    return "xl/" + t.lstrip("/")


def resolve_worksheet_zip_member(zf: zipfile.ZipFile, sheet_name: str | int) -> str | None:
    """
    根据工作表名或 0 基下标，解析 ``xl/worksheets/sheetN.xml`` 在 zip 内的路径。

    仅映射 ``Relationship`` 类型为 worksheet 的项；解析失败返回 ``None``（由调用方回退 openpyxl）。
    """
    try:
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    except (KeyError, ET.ParseError, OSError):
        return None

    sheet_entries: list[tuple[str, str]] = []
    for el in wb_root.iter():
        if strip_ooxml_local_tag(el.tag) != "sheet":
            continue
        name = el.get("name")
        rid = None
        for ak, av in el.attrib.items():
            if ak.endswith("}id"):
                rid = av
                break
        if name is None or rid is None:
            continue
        sheet_entries.append((str(name), rid))

    if not sheet_entries:
        return None

    if isinstance(sheet_name, int):
        if sheet_name < 0 or sheet_name >= len(sheet_entries):
            return None
        chosen_rid = sheet_entries[sheet_name][1]
    else:
        chosen_rid = None
        target_name = str(sheet_name)
        for nm, r in sheet_entries:
            if nm == target_name:
                chosen_rid = r
                break
        if chosen_rid is None:
            return None

    try:
        rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError, OSError):
        return None

    rid_to_target: dict[str, str] = {}
    for rel in rel_root.iter():
        if strip_ooxml_local_tag(rel.tag) != "Relationship":
            continue
        rid = rel.get("Id")
        target = rel.get("Target")
        typ = rel.get("Type", "")
        if rid and target and typ.endswith("/worksheet"):
            rid_to_target[rid] = target

    target = rid_to_target.get(chosen_rid)
    if not target:
        return None

    member = _xl_relationship_target_to_zip_member(target)
    try:
        zf.getinfo(member)
    except KeyError:
        return None
    return member


# 只认合并单元格。工作表的 ``dimension ref`` 覆盖整张已用区域，不能当成从表头拉下来的合并。
_MERGE_CELL_RE = re.compile(
    br"<[A-Za-z0-9:]*mergeCell\b[^>]*ref=\"\$?([A-Za-z]+)\$?(\d+):\$?([A-Za-z]+)\$?(\d+)\""
)


def _excel_col_letters_to_index(letters: bytes) -> int:
    """Excel 列字母转为 0 基下标。``A`` → 0，``AA`` → 26。"""
    index = 0
    for byte in letters:
        index = index * 26 + (byte & 31)
    return index - 1


def ooxml_merged_ranges_0based(
    data: bytes,
    sheet_name: str | int,
) -> list[tuple[tuple[int, int], tuple[int, int]]] | None:
    """
    从工作表 XML 读出合并区域，坐标为 0 基闭区间。

    只扫 ``mergeCell`` 的 ``ref``，不建 DOM。解析失败返回 ``None``，由调用方改走 calamine。
    没有合并时返回空列表。
    """
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return None
    try:
        member = resolve_worksheet_zip_member(archive, sheet_name)
        if member is None:
            return None
        try:
            xml_bytes = archive.read(member)
        except KeyError:
            return None
    finally:
        archive.close()
    ranges: list[tuple[tuple[int, int], tuple[int, int]]] = []
    for col_start, row_start, col_end, row_end in _MERGE_CELL_RE.findall(xml_bytes):
        ranges.append(
            (
                (int(row_start) - 1, _excel_col_letters_to_index(col_start)),
                (int(row_end) - 1, _excel_col_letters_to_index(col_end)),
            )
        )
    return ranges


# 只看工作表开头。``dimension`` 在 ``sheetData`` 之前时，openpyxl 才能按行停住。
_WORKSHEET_HEAD_PEEK_BYTES = 256 * 1024


def _dimension_tag_offset(chunk: bytes) -> int:
    """``dimension`` 开始标签在字节串中的位置。没有时返回 -1。"""
    for token in (b"<dimension", b":dimension"):
        offset = chunk.find(token)
        if offset >= 0:
            return offset
    return -1


def chunk_has_dimension_before_sheet_data(chunk: bytes) -> bool:
    """
    这段工作表 XML 前缀里，``dimension`` 是否出现在 ``sheetData`` 之前。

    前缀在 ``sheetData`` 之前被截断时，只要已经看到 ``dimension``，就说明数据区还在后面。
    """
    dimension_at = _dimension_tag_offset(chunk)
    if dimension_at < 0:
        return False
    sheet_at = chunk.find(b"sheetData")
    return sheet_at < 0 or dimension_at < sheet_at


_DIMENSION_REF_RE = re.compile(
    rb"<[A-Za-z0-9:]*dimension\b[^>]*ref=\"\$?[A-Za-z]+\$?(\d+)(?::\$?[A-Za-z]+\$?(\d+))?\""
)


def worksheet_declared_row_count(data: bytes, sheet_name: str | int) -> int | None:
    """
    从工作表 ``dimension`` 声明里读出已用行数。

    只读工作表开头一段。没有声明或解析不出时返回 ``None``，调用方按"行数未知"处理。
    预览据此判断截行读取能不能真的省掉大部分解析：宽而短的表截不出东西，
    该交给一次扫描更快的引擎。
    """
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return None
    try:
        member = resolve_worksheet_zip_member(archive, sheet_name)
        if member is None:
            return None
        try:
            with archive.open(member) as handle:
                chunk = handle.read(_WORKSHEET_HEAD_PEEK_BYTES)
        except KeyError:
            return None
    finally:
        archive.close()
    matched = _DIMENSION_REF_RE.search(chunk)
    if matched is None:
        return None
    end = matched.group(2) or matched.group(1)
    try:
        return int(end)
    except (TypeError, ValueError):
        return None


def worksheet_declares_dimension_before_sheet_data(data: bytes, sheet_name: str | int) -> bool:
    """
    工作表 XML 是否在单元格数据之前声明了 ``dimension``。

    只读开头一段。没有该标记时，openpyxl 的只读模式会把整张表扫完才能知道范围。
    """
    try:
        archive = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return False
    try:
        member = resolve_worksheet_zip_member(archive, sheet_name)
        if member is None:
            return False
        try:
            with archive.open(member) as handle:
                chunk = handle.read(_WORKSHEET_HEAD_PEEK_BYTES)
        except KeyError:
            return False
    finally:
        archive.close()
    return chunk_has_dimension_before_sheet_data(chunk)
