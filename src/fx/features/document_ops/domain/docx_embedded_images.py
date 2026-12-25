"""从 .docx / .docm 中抽取「正文实际引用」的图片字节。

为什么不直接用 ``python-docx``：这里只需要媒体文件，而整文档加载会解析样式、
编号、表格等大量无关结构，在批量扫描中开销明显。直接读 OOXML（ZIP）并解析
关系表，既快又能精确保留引用顺序。

顺序规则（与用户在 Word 里看到的先后一致）：

1. 正文 ``word/document.xml`` 中首次出现的图片（正文为主，最贴近阅读顺序）；
2. 页眉 / 页脚中引用的图片（常见于带 logo 或公章的抬头）；
3. 未被任何关系引用的残余媒体文件（如 VML 中的旧式引用），按文件名排序。

同一张图片在正文里被插入多次（如两份相同附件）只返回一次。

对外分两步使用，便于扫描时「先枚举总数、再逐张读取」，避免把整份文档的
媒体全部驻留内存：

- :func:`enumerate_docx_images`：只解析包结构，返回图片清单（不含字节）；
- :func:`read_docx_image`：按包内路径取单张图片的字节。
"""

from __future__ import annotations

import io
import posixpath
import re
import zipfile
from dataclasses import dataclass

__all__ = [
    "IMAGE_MEDIA_SUFFIXES",
    "DocxEmbeddedImage",
    "DocxImageExtractError",
    "DocxImageRef",
    "enumerate_docx_images",
    "extract_docx_images",
    "read_docx_image",
]


IMAGE_MEDIA_SUFFIXES: frozenset[str] = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".jpe",
        ".jfif",
        ".png",
        ".bmp",
        ".gif",
        ".tif",
        ".tiff",
        ".webp",
    }
)

_REL_ENTRY_RE = re.compile(r"<Relationship\b[^>]*/>", re.IGNORECASE)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_EMBED_REF_RE = re.compile(r'r:(?:embed|link|id)\s*=\s*"([^"]+)"')

_MEDIA_PREFIX = "word/media/"
_DOCUMENT_PART = "word/document.xml"


class DocxImageExtractError(RuntimeError):
    """不是可读的 Word 文档（ZIP 损坏或缺少 document.xml）。"""


@dataclass(frozen=True, slots=True)
class DocxImageRef:
    """Word 文档中一张图片的位置信息（不含字节）。"""

    part_name: str
    """包内路径，如 ``word/media/image1.png``。"""

    ordinal: int
    """在文档中的出现顺序，从 1 开始。"""

    @property
    def suffix(self) -> str:
        return posixpath.splitext(self.part_name)[1].lower()

    @property
    def is_ocr_supported(self) -> bool:
        """是否为 OCR 引擎能吃下的位图格式（EMF/WMF 等矢量格式不能）。"""
        return self.suffix in IMAGE_MEDIA_SUFFIXES


@dataclass(frozen=True, slots=True)
class DocxEmbeddedImage:
    """Word 文档中的一张图片（含字节）。"""

    part_name: str
    ordinal: int
    data: bytes

    @property
    def suffix(self) -> str:
        return posixpath.splitext(self.part_name)[1].lower()

    @property
    def is_ocr_supported(self) -> bool:
        return self.suffix in IMAGE_MEDIA_SUFFIXES


def enumerate_docx_images(payload: bytes) -> list[DocxImageRef]:
    """
    列出 Word 文档中按阅读顺序排列的图片。

    Args:
        payload: ``.docx`` / ``.docm`` 的完整字节。

    Returns:
        图片清单；文档内没有图片时返回空列表。

    Raises:
        DocxImageExtractError: 文件不是合法 OOXML（损坏、加密或其实是旧版 ``.doc``）。
    """
    with _open_archive(payload) as archive:
        names = set(archive.namelist())
        media_names = sorted(
            n for n in names if n.startswith(_MEDIA_PREFIX) and not n.endswith("/")
        )
        if not media_names:
            return []
        rels = _read_relationships(archive, names)
        ordered = _referenced_media_in_order(archive, names, rels, media_names)
        leftovers = [n for n in media_names if n not in ordered]
        return [
            DocxImageRef(part_name=part, ordinal=index)
            for index, part in enumerate(ordered + leftovers, start=1)
        ]


def read_docx_image(payload: bytes, part_name: str) -> bytes:
    """
    读取指定图片的字节。

    Raises:
        DocxImageExtractError: 文档不可读或该图片不存在。
    """
    with _open_archive(payload) as archive:
        try:
            return archive.read(part_name)
        except KeyError as exc:
            raise DocxImageExtractError(f"文档内不存在图片：{part_name}") from exc


def extract_docx_images(payload: bytes) -> list[DocxEmbeddedImage]:
    """
    一次性抽取全部图片字节（小文档或测试场景使用）。

    Raises:
        DocxImageExtractError: 文件不是合法 OOXML。
    """
    refs = enumerate_docx_images(payload)
    if not refs:
        return []
    out: list[DocxEmbeddedImage] = []
    with _open_archive(payload) as archive:
        for ref in refs:
            try:
                data = archive.read(ref.part_name)
            except KeyError:
                continue
            if not data:
                continue
            out.append(
                DocxEmbeddedImage(
                    part_name=ref.part_name, ordinal=len(out) + 1, data=data
                )
            )
    return out


def _open_archive(payload: bytes) -> zipfile.ZipFile:
    """打开 OOXML 包并校验必需部件。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (zipfile.BadZipFile, OSError) as exc:
        raise DocxImageExtractError(
            f"无法读取 Word 文档（ZIP 损坏或为旧版 .doc）：{exc}"
        ) from exc
    if _DOCUMENT_PART not in archive.namelist():
        archive.close()
        raise DocxImageExtractError("缺少 word/document.xml，可能不是 Word 文档")
    return archive


def _read_relationships(
    archive: zipfile.ZipFile,
    names: set[str],
) -> dict[str, dict[str, str]]:
    """
    读取各部件的关系表，返回 ``{部件名: {rId: 媒体部件路径}}``。

    只保留指向内部图片的关系；外部链接（``TargetMode="External"``）忽略。
    """
    out: dict[str, dict[str, str]] = {}
    for name in sorted(names):
        if not name.startswith("word/") or not name.endswith(".rels"):
            continue
        # word/_rels/document.xml.rels -> 所属部件 word/document.xml
        folder, rels_file = posixpath.split(name)
        source_dir = posixpath.dirname(folder)
        if posixpath.basename(folder) != "_rels":
            continue
        owner = posixpath.join(source_dir, rels_file[: -len(".rels")])
        try:
            text = archive.read(name).decode("utf-8", errors="replace")
        except KeyError:
            continue

        mapping: dict[str, str] = {}
        for entry in _REL_ENTRY_RE.findall(text):
            attrs = dict(_ATTR_RE.findall(entry))
            if attrs.get("TargetMode", "").lower() == "external":
                continue
            if not attrs.get("Type", "").endswith("/image"):
                continue
            target = attrs.get("Target", "").strip()
            rel_id = attrs.get("Id", "").strip()
            if not target or not rel_id:
                continue
            resolved = _resolve_target(source_dir, target)
            if resolved is not None:
                mapping[rel_id] = resolved
        if mapping:
            out[owner] = mapping
    return out


def _resolve_target(source_dir: str, target: str) -> str | None:
    """把关系里的相对路径解析成包内路径；非媒体部件返回 ``None``。"""
    if target.startswith("/"):
        candidate = target.lstrip("/")
    else:
        candidate = posixpath.normpath(posixpath.join(source_dir, target))
    if not candidate.startswith(_MEDIA_PREFIX):
        return None
    return candidate


def _referenced_media_in_order(
    archive: zipfile.ZipFile,
    names: set[str],
    rels: dict[str, dict[str, str]],
    media_names: list[str],
) -> list[str]:
    """按「正文 → 页眉页脚 → 其他部件」的顺序收集被引用的媒体路径。"""
    ordered: list[str] = []
    seen: set[str] = set()
    known = set(media_names)

    part_order: list[str] = [_DOCUMENT_PART] if _DOCUMENT_PART in names else []
    part_order += sorted(
        n for n in names if re.fullmatch(r"word/(?:header|footer)\d*\.xml", n)
    )
    part_order += sorted(owner for owner in rels if owner not in part_order and owner in names)

    for owner in part_order:
        mapping = rels.get(owner)
        if not mapping:
            continue
        try:
            xml_text = archive.read(owner).decode("utf-8", errors="replace")
        except KeyError:
            continue
        for rel_id in _EMBED_REF_RE.findall(xml_text):
            target = mapping.get(rel_id)
            if target is None or target in seen or target not in known:
                continue
            seen.add(target)
            ordered.append(target)
    return ordered
