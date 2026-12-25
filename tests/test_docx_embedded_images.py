"""Word 文档内嵌图片抽取：顺序、去重、跳过不适格格式与坏文件。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from fx.features.document_ops.infrastructure.docx_embedded_images import (
    DocxImageExtractError,
    enumerate_docx_images,
    extract_docx_images,
    read_docx_image,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_IMG_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"


def _docx_bytes(*, media: dict[str, bytes], body_refs: list[str], header_refs: list[str] | None = None) -> bytes:
    """
    构造最小可用的 docx。

    Args:
        media: ``{包内媒体路径: 字节}``，如 ``{"word/media/image1.png": b"..."}``。
        body_refs: 正文按顺序引用的关系 id。
        header_refs: 页眉引用的关系 id。
    """
    rels: list[str] = []
    for index, part in enumerate(media, start=1):
        rels.append(
            f'<Relationship Id="rId{index}" Type="{_IMG_REL}" Target="{_relative(part)}"/>'
        )
    document_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels)
        + "</Relationships>"
    )

    draws = "".join(
        f'<w:p><w:r><w:drawing><a:blip r:embed="{rid}"/></w:drawing></w:r></w:p>'
        for rid in body_refs
    )
    document = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}">'
        f"<w:body>{draws}</w:body></w:document>"
    )

    entries: dict[str, bytes] = {
        "word/document.xml": document.encode("utf-8"),
        "word/_rels/document.xml.rels": document_rels.encode("utf-8"),
        **media,
    }
    if header_refs is not None:
        header = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<w:hdr xmlns:w="{_W_NS}" xmlns:r="{_R_NS}">'
            + "".join(f'<w:p><w:r><a:blip r:embed="{rid}"/></w:r></w:p>' for rid in header_refs)
            + "</w:hdr>"
        )
        entries["word/header1.xml"] = header.encode("utf-8")
        entries["word/_rels/header1.xml.rels"] = document_rels.encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _relative(part: str) -> str:
    """``word/media/x.png`` → ``media/x.png``（相对 word/document.xml）。"""
    return part.split("word/", 1)[1]


class TestEnumerate:
    def test_returns_images_in_body_order(self) -> None:
        """顺序按正文首次出现，而不是文件名排序（image10 不应排在 image2 前）。"""
        payload = _docx_bytes(
            media={
                "word/media/image2.png": b"B",
                "word/media/image10.png": b"C",
                "word/media/image1.png": b"A",
            },
            body_refs=["rId3", "rId1", "rId2"],
        )

        refs = enumerate_docx_images(payload)

        assert [r.part_name for r in refs] == [
            "word/media/image1.png",
            "word/media/image2.png",
            "word/media/image10.png",
        ]
        assert [r.ordinal for r in refs] == [1, 2, 3]

    def test_same_image_inserted_twice_reported_once(self) -> None:
        """同一张图在正文插入两次只算一张。"""
        payload = _docx_bytes(
            media={"word/media/image1.png": b"A"},
            body_refs=["rId1", "rId1"],
        )

        assert len(enumerate_docx_images(payload)) == 1

    def test_header_images_come_after_body(self) -> None:
        """页眉图片（如公章/logo）排在正文之后。"""
        payload = _docx_bytes(
            media={"word/media/image1.png": b"BODY", "word/media/image2.png": b"HEAD"},
            body_refs=["rId1"],
            header_refs=["rId2"],
        )

        refs = enumerate_docx_images(payload)

        assert [r.part_name for r in refs] == [
            "word/media/image1.png",
            "word/media/image2.png",
        ]

    def test_unreferenced_media_is_still_returned(self) -> None:
        """未被关系引用的残余媒体也要返回，避免漏检。"""
        payload = _docx_bytes(
            media={"word/media/image1.png": b"A", "word/media/image9.png": b"ORPHAN"},
            body_refs=["rId1"],
        )

        names = [r.part_name for r in enumerate_docx_images(payload)]

        assert "word/media/image9.png" in names

    def test_no_media_returns_empty(self) -> None:
        payload = _docx_bytes(media={}, body_refs=[])

        assert enumerate_docx_images(payload) == []


class TestSupportedFormats:
    def test_vector_formats_are_flagged_unsupported(self) -> None:
        """EMF/WMF 等矢量格式 OCR 吃不下，必须能被过滤掉。"""
        payload = _docx_bytes(
            media={"word/media/image1.emf": b"V", "word/media/image2.png": b"B"},
            body_refs=["rId1", "rId2"],
        )

        refs = {r.part_name: r.is_ocr_supported for r in enumerate_docx_images(payload)}

        assert refs["word/media/image1.emf"] is False
        assert refs["word/media/image2.png"] is True

    @pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".png", ".bmp", ".tif", ".webp"])
    def test_bitmap_formats_supported(self, suffix: str) -> None:
        payload = _docx_bytes(
            media={f"word/media/image1{suffix}": b"x"}, body_refs=["rId1"]
        )

        assert enumerate_docx_images(payload)[0].is_ocr_supported is True


class TestErrors:
    def test_non_zip_raises(self) -> None:
        """旧版 .doc 或损坏文件要抛出明确异常，便于上层记为失败项。"""
        with pytest.raises(DocxImageExtractError):
            enumerate_docx_images(b"not a zip")

    def test_missing_document_xml_raises(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/media/image1.png", b"x")

        with pytest.raises(DocxImageExtractError):
            enumerate_docx_images(buffer.getvalue())


class TestReadImage:
    def test_reads_bytes_by_part_name(self) -> None:
        payload = _docx_bytes(
            media={"word/media/image1.png": b"PAYLOAD"}, body_refs=["rId1"]
        )

        assert read_docx_image(payload, "word/media/image1.png") == b"PAYLOAD"

    def test_missing_part_raises(self) -> None:
        payload = _docx_bytes(media={"word/media/image1.png": b"A"}, body_refs=["rId1"])

        with pytest.raises(DocxImageExtractError):
            read_docx_image(payload, "word/media/image2.png")


class TestExtractAll:
    def test_returns_bytes_in_order(self) -> None:
        payload = _docx_bytes(
            media={"word/media/image1.png": b"A", "word/media/image2.png": b"B"},
            body_refs=["rId1", "rId2"],
        )

        images = extract_docx_images(payload)

        assert [i.data for i in images] == [b"A", b"B"]
        assert [i.ordinal for i in images] == [1, 2]


def test_reads_real_docx_written_by_python_docx(tmp_path: Path) -> None:
    """与 python-docx 生成的文档互通：能读到 word/media 下的图片。"""
    docx = pytest.importorskip("docx")
    from PIL import Image

    image_path = tmp_path / "cert.png"
    Image.new("RGB", (40, 30), "white").save(image_path)

    document = docx.Document()
    document.add_paragraph("证件附件")
    document.add_picture(str(image_path))
    target = tmp_path / "cert.docx"
    document.save(target)

    refs = enumerate_docx_images(target.read_bytes())

    assert len(refs) == 1
    assert refs[0].part_name.startswith("word/media/")
    assert refs[0].is_ocr_supported
