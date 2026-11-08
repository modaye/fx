"""中间 PDF → 双层 PDF（页面栅格化 + OCR 透明文本层）。"""

from __future__ import annotations

import base64
import io
import re

import fitz  # PyMuPDF
from loguru import logger
from PIL import Image

from layer.ocr.engine import ocr_image


def remark_page(doc, headings):
    """根据段落索引回填标题所在页码（Word COM 文档）。"""
    for heading in headings:
        para = doc.Paragraphs(heading["index"] + 1)
        heading["page"] = para.Range.Information(3)  # wdActiveEndPageNumber = 3
    return headings


def extract_heading(doc) -> list[dict]:
    """从 Word 文档提取标题样式段落信息。"""
    headings: list[dict] = []
    for i in range(1, doc.Paragraphs.Count + 1):
        para = doc.Paragraphs(i)
        style_name = para.Style.NameLocal
        if not style_name.startswith(("Heading", "标题")):
            continue
        if search := re.search(r"(\d+)", style_name):
            level = int(search.group(1))
        else:
            level = 0
        text = para.Range.Text.strip()
        page_num = para.Range.Information(3)
        numbering = para.Range.ListFormat.ListString or ""
        if text:
            headings.append(
                {
                    "text": text,
                    "level": level,
                    "page": page_num,
                    "numbering": numbering,
                }
            )
    return headings


def extract_image_text(pdf_document) -> list[dict]:
    """提取 PDF 内嵌图片并做 OCR。"""
    ocr_results: list[dict] = []
    for page_index in range(len(pdf_document)):
        page = pdf_document.load_page(page_index)
        image_list = page.get_images(full=True)
        if not image_list:
            logger.debug("页面 {} 未发现内嵌图片", page_index)
            continue
        logger.debug("页面 {} 发现 {} 张图片", page_index, len(image_list))
        for img in image_list:
            xref = img[0]
            base_image = pdf_document.extract_image(xref)
            image_bytes = base_image["image"]
            image_rects = page.get_image_rects(xref)
            if not image_rects:
                continue
            image_rect = image_rects[0]
            image_base64 = base64.b64encode(image_bytes).decode("utf-8")
            ocr_data = ocr_image(image_base64)
            if ocr_data:
                ocr_results.append(
                    {
                        "page": page_index,
                        "image_xref": xref,
                        "image_rect": image_rect,
                        "ocr_data": ocr_data,
                    }
                )
    return ocr_results


def get_text_fontsize(text, font, w, h):
    """估算插入透明文字层时的字号，使文本宽度贴近目标框。"""
    fontsize = round(h)
    min_size = 5

    def get_len(value: str, size: float) -> float:
        return font.text_length(value, fontsize=size)

    while get_len(text, fontsize) > w and fontsize >= min_size:
        fontsize -= 1
    while get_len(text, fontsize) < w:
        fontsize += 1
    while get_len(text, fontsize) > w and fontsize >= min_size:
        fontsize -= 0.1
    return round(fontsize, 1)


def add_ocr_text_to_pdf(pdf_document, ocr_results) -> None:
    """将 OCR 结果以透明文字写入 PDF。"""
    for result in ocr_results:
        page_index = result["page"]
        page = pdf_document.load_page(page_index)
        img_x0, img_y0 = result["image_rect"].x0, result["image_rect"].y0
        img_width, img_height = result["image_rect"].width, result["image_rect"].height
        base_image = pdf_document.extract_image(result["image_xref"])
        pix_width, pix_height = base_image["width"], base_image["height"]
        scale_x = img_width / pix_width if pix_width > 0 else 1
        scale_y = img_height / pix_height if pix_height > 0 else 1

        for item in result["ocr_data"]:
            box = item["box"]
            text = item["text"]
            if not text:
                continue
            ocr_x0, ocr_y0 = box[0][0], box[0][1]
            ocr_x1, ocr_y1 = box[2][0], box[2][1]
            abs_x0 = img_x0 + ocr_x0 * scale_x
            abs_y0 = img_y0 + ocr_y0 * scale_y
            abs_x1 = img_x0 + ocr_x1 * scale_x
            abs_y1 = img_y0 + ocr_y1 * scale_y
            if ocr_x0 < 0 or abs_y1 - abs_y0 < 0:
                logger.warning("无效 OCR 坐标: {}, {}", box, text)
                continue
            rect = fitz.Rect(abs_x0, abs_y0 - 1.5, abs_x1, abs_y1 + 7)
            new_size = get_text_fontsize(
                text, fitz.Font("china-ss"), rect.width, abs_y1 - abs_y0
            )
            page.insert_text(
                fitz.Point(abs_x0, abs_y1),
                text,
                fontsize=new_size,
                fontname="china-ss",
                color=(0.7, 0, 0),
                fill_opacity=0,
            )


def normalize_levels(data: list[list]) -> list[list]:
    """将书签层级修正为仅按 +1、0、-1 递增，并补全中间缺失层级。"""
    result: list[list] = []
    prev_level = 0
    for level, title, page in data:
        if level <= prev_level + 1:
            result.append([level, title, page])
            prev_level = level
        else:
            for intermediate in range(prev_level + 1, level):
                result.append([intermediate, " ", page])
            result.append([level, title, page])
            prev_level = level
    return result


def add_bookmarks_to_pdf(
    pdf_path: str,
    output_pdf: str,
    headings: list | None,
    dpi: int = 120,
) -> None:
    """
    将中间 PDF 转为双层 PDF：页面栅格化为图像层，并叠加 OCR 透明文本。

    Args:
        pdf_path: 中间 PDF 路径。
        output_pdf: 最终双层 PDF 路径。
        headings: 可选书签列表；``None`` 表示不写 TOC。
        dpi: 页面栅格化 DPI。
    """
    doc = fitz.open(pdf_path)
    try:
        toc: list[list] = []
        zoom = dpi / 72
        matrix = fitz.Matrix(zoom, zoom)
        ocr_results = extract_image_text(doc)
        if headings is None:
            headings = []
        for heading in headings:
            if heading["page"] is not None:
                title = (
                    f'{heading["numbering"]} {heading["text"]}'
                    if heading["numbering"]
                    else heading["text"]
                )
                toc.append([heading["level"], title, heading["page"]])

        for i in range(len(doc)):
            page = doc[i]
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            img = Image.open(io.BytesIO(pix.tobytes()))
            img = img.resize((pix.width, pix.height), Image.LANCZOS)
            img_bytes_io = io.BytesIO()
            img.save(img_bytes_io, format="JPEG", quality=90)
            page.insert_image(page.rect, stream=img_bytes_io.getvalue(), overlay=True)

        add_ocr_text_to_pdf(doc, ocr_results)
        if toc:
            doc.set_toc(normalize_levels(toc))
        try:
            doc.subset_fonts()
        except Exception:
            pass
        doc.save(output_pdf)
    except Exception:
        raise
    else:
        logger.success("双层 PDF 已保存到：{}", output_pdf)
    finally:
        doc.close()


__all__ = [
    "add_bookmarks_to_pdf",
    "add_ocr_text_to_pdf",
    "extract_heading",
    "extract_image_text",
    "get_text_fontsize",
    "normalize_levels",
    "remark_page",
]
