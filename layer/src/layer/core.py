import base64
import os
import pathlib
import re
import sys
import io
import tempfile
import time
import uuid
from threading import Lock

import fitz  # PyMuPDF
from PIL import Image
import win32com.client
from loguru import logger
from .PPOCR_api import GetOcrApi


def _paddleocr_relative_exe() -> pathlib.Path:
    """相对于资源根目录的 PaddleOCR-json 可执行文件路径。"""
    return pathlib.Path(
        "PaddleOCR-json_v1.4.1_windows_x64/PaddleOCR-json_v1.4.1/PaddleOCR-json.exe"
    )


def resolve_paddleocr_exe() -> pathlib.Path:
    """
    解析 PaddleOCR-json.exe 的绝对路径（不依赖进程当前工作目录）。

    解析顺序：

    1. 环境变量 ``LAYER_PADDLEOCR_EXE`` 或 ``FX_LAYER_PADDLEOCR_EXE``（推荐由宿主应用设置）；
    2. PyInstaller 解冻目录 ``_MEIPASS`` 下的相对路径；
    3. ``layer`` 包目录（``core.py`` 所在目录）；
    4. ``layer`` 项目根目录（通常为 ``.../layer``，即 ``src/layer`` 的上两级）；
    5. 当前工作目录（与旧版行为兼容，但不保证 FX 等 GUI 启动时 cwd 正确）。

    Returns:
        存在的可执行文件路径。

    Raises:
        FileNotFoundError: 所有候选路径均不存在时，消息中含已尝试路径列表。
    """
    rel = _paddleocr_relative_exe()

    if getattr(sys, "frozen", False):
        exe_dir = pathlib.Path(sys.executable).resolve().parent
        exe_cand = exe_dir / rel
        if exe_cand.is_file():
            logger.info("PaddleOCR-json（exe 同级目录）: {}", exe_cand)
            return exe_cand
        logger.debug("exe 同级未找到 PaddleOCR-json: {}", exe_cand)

    if hasattr(sys, "_MEIPASS"):
        bundle_cand = pathlib.Path(getattr(sys, "_MEIPASS")) / rel
        if bundle_cand.is_file():
            logger.info("PaddleOCR-json（打包资源 _MEIPASS）: {}", bundle_cand)
            return bundle_cand
        logger.warning("打包模式下未在 _MEIPASS 找到 PaddleOCR-json.exe：{}", bundle_cand)

    for env_key in ("LAYER_PADDLEOCR_EXE", "FX_LAYER_PADDLEOCR_EXE"):
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        env_cand = pathlib.Path(raw).expanduser().resolve()
        if env_cand.is_file():
            logger.info("PaddleOCR-json（环境变量 {}）: {}", env_key, env_cand)
            return env_cand
        logger.error("环境变量 {} 指向的路径不是可执行文件: {}", env_key, env_cand)

    pkg_dir = pathlib.Path(__file__).resolve().parent
    layer_project_root = pkg_dir.parent.parent
    cwd = pathlib.Path.cwd()
    exe_dir = (
        pathlib.Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else None
    )
    candidates: list[pathlib.Path] = []
    if exe_dir is not None:
        candidates.append(exe_dir / rel)
    candidates.extend(
        [
            pkg_dir / rel,
            layer_project_root / rel,
            cwd / rel,
        ],
    )

    logger.debug("PaddleOCR-json 候选路径（layer 包目录={}）:", pkg_dir)
    for cand in candidates:
        ok = cand.is_file()
        logger.debug("  exists={} -> {}", ok, cand)
        if ok:
            logger.info("PaddleOCR-json（自动发现）: {}", cand)
            return cand

    lines = "\n".join(f"    - {c}" for c in candidates)
    raise FileNotFoundError(
        "未找到 PaddleOCR-json.exe（不应仅依赖当前工作目录）。\n"
        "请将 PaddleOCR-json 发行目录放到 layer 包或 layer 项目根下，或设置环境变量：\n"
        "  LAYER_PADDLEOCR_EXE 或 FX_LAYER_PADDLEOCR_EXE = exe 的完整路径\n"
        f"已尝试的路径：\n{lines}"
    )


_ocr_engine = None


def get_ocr_engine():
    """
    延迟初始化 PaddleOCR-json 引擎。

    在首次需要 OCR 时再解析路径并启动子进程，避免仅导入本包却因未配置 exe 而失败。
    """
    global _ocr_engine
    if _ocr_engine is None:
        path = resolve_paddleocr_exe()
        logger.info("正在启动 PaddleOCR-json: {}", path)
        _ocr_engine = GetOcrApi(str(path), )
    return _ocr_engine


lock = Lock()


def remark_page(doc, headings):
    for heading in headings:
        para = doc.Paragraphs(heading['index'] + 1)  # Word index starts at 1
        # Get page number
        print(para.Range.Text.strip(), heading["text"])
        heading['page'] = para.Range.Information(3)  # wdActiveEndPageNumber = 3
    return headings


def extract_heading(doc):
    headings = []
    for i in range(1, doc.Paragraphs.Count + 1):
        para = doc.Paragraphs(i)
        style_name = para.Style.NameLocal

        # Check if paragraph is a heading
        if style_name.startswith(("Heading", "标题")):
            # Get heading level (e.g., 1 for Heading 1)
            if search := re.search(r'(\d+)', style_name):
                level = int(search.group(1))
            else:
                level = 0

            # Get text, page number, and numbering
            text = para.Range.Text.strip()
            page_num = para.Range.Information(3)  # wdActiveEndPageNumber = 3
            numbering = para.Range.ListFormat.ListString or ''

            # Skip empty headings
            if text:
                headings.append({
                    'text': text,
                    'level': level,
                    'page': page_num,
                    'numbering': numbering
                })
    return headings


def ocr_image(image_data):
    """
    对图片进行 OCR，支持 base64
    返回格式：[{ 'box': [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], 'score': float, 'text': str }]
    """
    try:
        # 调用 Tesseract 进行 OCR
        # 配置：-l chi_sim 表示中文简体，--psm 6 表示按块处理
        with lock:  # 确保线程安全, 否则会阻塞
            data = get_ocr_engine().runBase64(image_data)
        # print(data)
        data = data["data"]
        print(data)
        if not isinstance(data, list):
            return []
        ocr_results = []
        for row in data:
            text = row['text']
            score = row['score']
            box = row['box']
            if text and score > 0.5:
                # 构造边界框：[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
                ocr_results.append({
                    'box': box,
                    'score': score,
                    'text': text
                })

        return ocr_results
    except Exception as e:
        print(f"[-] OCR error: {e}")
        return []


def extract_image_text(pdf_document):
    ocr_results = []

    # 提取图片并进行 OCR
    for page_index in range(len(pdf_document)):
        page = pdf_document.load_page(page_index)
        image_list = page.get_images(full=True)

        if not image_list:
            print(f"[!] No images found on page {page_index}")
            continue

        print(f"[+] Found {len(image_list)} images on page {page_index}")

        for image_index, img in enumerate(image_list, start=1):
            xref = img[0]
            base_image = pdf_document.extract_image(xref)
            image_bytes = base_image["image"]
            # image_ext = base_image["ext"]

            # 获取图片在页面上的位置
            image_rects = page.get_image_rects(xref)
            if not image_rects:
                # print(f"[-] No position found for image {image_index} on page {page_index}")
                continue
            image_rect = image_rects[0]
            # img_x0, img_y0, img_x1, img_y1 = image_rect.x0, image_rect.y0, image_rect.x1, image_rect.y1

            image_base64 = base64.b64encode(image_bytes).decode('utf-8')
            ocr_input = image_base64

            # 执行 OCR
            ocr_data = ocr_image(ocr_input)
            if ocr_data:
                # print(f"[+] OCR results for image {image_index} on page {page_index}: {len(ocr_data)} items")
                ocr_results.append({
                    "page": page_index,
                    "image_xref": xref,
                    "image_rect": image_rect,
                    "ocr_data": ocr_data
                })
    return ocr_results


# 计算宽度
def get_text_fontsize(text, font, w, h):
    fontsize = round(h)  # 字体大小初值，假设为行高
    minSize = 5  # 大小下限

    def getLen(text, s):
        return font.text_length(text, fontsize=s)

    while getLen(text, fontsize) > w and fontsize >= minSize:
        fontsize -= 1  # 尝试减小字体，直到行宽刚好小于界限
    while getLen(text, fontsize) < w:
        fontsize += 1  # 尝试增大字体，直到行宽刚好超过界限
    while getLen(text, fontsize) > w and fontsize >= minSize:
        fontsize -= 0.1  # 再次减小字体，将精度提升到 0.1
    # print("宽度", text, fontsize, getLen(text, fontsize), w)
    return round(fontsize, 1)


def add_ocr_text_to_pdf(pdf_document, ocr_results):
    # 将 OCR 文字写入 PDF
    for result in ocr_results:
        page_index = result["page"]
        page = pdf_document.load_page(page_index)
        img_x0, img_y0 = result["image_rect"].x0, result["image_rect"].y0
        img_width, img_height = result["image_rect"].width, result["image_rect"].height
        # xref = result["image_xref"]
        # page.delete_image(xref)
        # 获取图片的像素尺寸（用于坐标缩放）
        base_image = pdf_document.extract_image(result["image_xref"])
        pix_width, pix_height = base_image["width"], base_image["height"]
        scale_x = img_width / pix_width if pix_width > 0 else 1
        scale_y = img_height / pix_height if pix_height > 0 else 1

        for item in result["ocr_data"]:
            print(item)
            box = item["box"]
            text = item["text"]
            if not text:
                continue
            # score = item["score"]

            # 转换 OCR 坐标到页面绝对坐标
            ocr_x0, ocr_y0 = box[0][0], box[0][1]
            ocr_x1, ocr_y1 = box[2][0], box[2][1]
            abs_x0 = img_x0 + ocr_x0 * scale_x
            abs_y0 = img_y0 + ocr_y0 * scale_y
            abs_x1 = img_x0 + ocr_x1 * scale_x
            abs_y1 = img_y0 + ocr_y1 * scale_y
            if ocr_x0 < 0 or abs_y1 - abs_y0 < 0:
                logger.warning(f"[-] Invalid OCR coordinates: {box},{text}")
                continue

            # 估算字号
            # font_size = min((abs_y1 - abs_y0), 13)
            rect = fitz.Rect(abs_x0, abs_y0 - 1.5, abs_x1, abs_y1 + 7)
            box_width = rect.width
            # 计算宽度是否足够
            # width = fitz.get_text_length(text, "china-ss", font_size, )
            # while width > rect.width:
            #     font_size -= 0.5
            #     width = fitz.get_text_length(text, "china-ss", font_size, )
            #     if font_size <= 1:
            #         break
            # 整体插入
            # print(rect, text, font_size)
            new_size = get_text_fontsize(text, fitz.Font("china-ss"), box_width, abs_y1 - abs_y0)
            # print("new_size", new_size)
            # page.draw_rect(rect, color=(0, 0, 0), width=0.5)
            # page.insert_textbox(
            #     rect,
            #     text,
            #     fontsize=new_size,
            #     fontname="china-ss",
            #     color=(0.7, 0, 0),
            #     align=0,
            #     # fill_opacity=0,
            # )
            point = fitz.Point(abs_x0, abs_y1)
            page.insert_text(
                point,
                text,
                fontsize=new_size,
                fontname="china-ss",
                color=(0.7, 0, 0),
                fill_opacity=0,

            )

            # 逐字符插入
            # current_x = abs_x0
            # for char in text:
            #     # 选择字体
            #     fontname = "helv" if char == "*" else "china-ss"
            #     # 计算字符宽度
            #     char_width = font_size * (0.44 if fontname == "helv" else 1.15)  # china-ss 稍宽
            #     char_rect = fitz.Rect(current_x, abs_y0 - 1.5, current_x + char_width, abs_y1 + 7)
            #
            #     # 插入字符
            #     try:
            #         page.insert_textbox(
            #             char_rect,
            #             char,
            #             fontsize=font_size,
            #             fontname=fontname,
            #             color=(0, 0, 0),
            #             align=0,
            #             fill_opacity=0,
            #         )
            #         print(
            #             f"[+] Added char '{char}' with font '{fontname}' at rect {char_rect} (height: {char_rect.y1 - char_rect.y0}, fontsize: {font_size}) on page {page_index}")
            #     except Exception as e:
            #         print(f"[-] Error adding char '{char}' at rect {char_rect}: {e}")
            #     current_x += char_width


def add_bookmarks_to_pdf(pdf_path: str, output_pdf: str, headings: list | None, dpi: int = 120):
    doc = fitz.open(pdf_path)
    try:
        toc = []
        zoom = dpi / 72  # 根据 DPI 计算缩放因子
        matrix = fitz.Matrix(zoom, zoom)
        ocr_results = extract_image_text(doc)
        if headings is None:
            headings = []
        for heading in headings:
            if heading["page"] is not None:
                toc.append([heading["level"],
                            f'{heading["numbering"]} {heading["text"]}' if heading["numbering"] else heading["text"],
                            heading["page"]])

        for i in range(len(doc)):
            page = doc[i]

            # 渲染当前页面为图像
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            # img_bytes = pix.tobytes("png")
            # 转为 PIL 图像
            img = Image.open(io.BytesIO(pix.tobytes()))
            img = img.resize((pix.width, pix.height), Image.LANCZOS)
            # img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

            # 将图像压缩为 JPEG
            img_bytes_io = io.BytesIO()
            img.save(img_bytes_io, format="JPEG", quality=90)  # 可调质量
            img_bytes = img_bytes_io.getvalue()

            # 获取页面尺寸并插入图像
            rect = page.rect
            page.insert_image(rect, stream=img_bytes, overlay=True)  # overlay=False -> 插入在底层

        add_ocr_text_to_pdf(doc, ocr_results)
        if toc:
            toc = normalize_levels(toc)
            doc.set_toc(toc)
        try:
            doc.subset_fonts()
        except Exception as e:
            pass
        doc.save(output_pdf)
    except Exception as e:
        raise e
    else:
        logger.success(f"✅ 添加书签成功，已保存到：{output_pdf}")
    finally:
        doc.close()


def word2pdf(docx_path: str, pdf_path: str, ):
    # 使用win32com将Word转换为PDF
    # headings = extract_word_headings(docx_path)
    word = win32com.client.DispatchEx("Word.Application")
    doc = word.Documents.Open(docx_path)
    print(pdf_path)
    try:
        doc.SaveAs(pdf_path, FileFormat=17)  # 17表示PDF格式
        headings = extract_heading(doc)
    except Exception as e:
        raise e
    finally:
        doc.Close(SaveChanges=False)
        word.Quit()
    return headings


def word2pdf2(docx_path: str, pdf_path: str) -> None:
    # 使用win32com将Word转换为PDF
    src = pathlib.Path(docx_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Word 源文件不存在或不可访问: {src}")
    out_pdf = pathlib.Path(pdf_path).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Word COM 导出 PDF：docx={} -> {}", src, out_pdf)

    word = win32com.client.DispatchEx("Word.Application")
    doc = word.Documents.Open(str(src))
    try:
        # 导出为 PDF，自动生成书签
        doc.ExportAsFixedFormat(
            OutputFileName=str(out_pdf),
            ExportFormat=17,  # wdExportFormatPDF
            OpenAfterExport=False,
            OptimizeFor=0,  # wdExportOptimizeForPrint
            Range=0,  # wdExportAllDocument
            Item=0,  # wdExportDocumentContent
            IncludeDocProps=True,
            KeepIRM=True,
            CreateBookmarks=1,  # wdExportCreateHeadingBookmarks
            DocStructureTags=True,
            BitmapMissingFonts=True,
            UseISO19005_1=False
        )
    except Exception as e:
        raise e
    finally:
        doc.Close(SaveChanges=False)
        word.Quit()
    return None


def normalize_levels(data):
    """
    将不符合层级递增规则的数据修正，使其只按+1、0、-1递增，补全中间缺失层级
    """
    result = []
    prev_level = 0

    for level, title, page in data:
        # 如果当前层级合法：等于前一个，或小于等于前一个 + 1
        if level <= prev_level + 1:
            result.append([level, title, page])
            prev_level = level
        else:
            # 层级跳跃，比如从1跳到3，补足中间层级
            for intermediate in range(prev_level + 1, level):
                result.append([intermediate, " ", page])
            result.append([level, title, page])
            prev_level = level

    return result


def _resolve_output_pdf_path(
    source_file: str | pathlib.Path,
    output_path: str | pathlib.Path | None = None,
) -> pathlib.Path:
    source_path = pathlib.Path(source_file).resolve()
    if output_path is None:
        return source_path.with_suffix(".pdf")

    candidate = pathlib.Path(output_path).expanduser()
    if candidate.exists() and candidate.is_dir():
        return (candidate / f"{source_path.stem}.pdf").resolve()
    if candidate.suffix.lower() != ".pdf":
        candidate = candidate.with_suffix(".pdf")
    if not candidate.is_absolute():
        candidate = candidate.resolve()
    return candidate


def _create_temp_pdf_path() -> pathlib.Path:
    with tempfile.NamedTemporaryFile(
        prefix=f"layer-{uuid.uuid4().hex}-",
        suffix=".pdf",
        delete=False,
    ) as handle:
        return pathlib.Path(handle.name)


def run_task(
    file: str | pathlib.Path,
    dpi: int,
    output_path: str | pathlib.Path | None = None,
) -> pathlib.Path:
    source_path = pathlib.Path(file).resolve()
    final_output = _resolve_output_pdf_path(source_path, output_path)
    final_output.parent.mkdir(parents=True, exist_ok=True)
    temp = _create_temp_pdf_path()
    try:
        logger.info(
            "layer.run_task 开始 source={} final_output={} dpi={} temp_pdf={}",
            source_path,
            final_output,
            dpi,
            temp,
        )
        if not source_path.is_file():
            raise FileNotFoundError(f"源文件不存在: {source_path}")
        word2pdf2(str(source_path), str(temp))
        logger.info("Word 导出中间 PDF 完成，进入 OCR 双层处理: {}", temp)
        add_bookmarks_to_pdf(str(temp), str(final_output), None, dpi=dpi)
    except Exception:
        logger.exception(
            "layer.run_task 失败 source={} final_output={}",
            source_path,
            final_output,
        )
        raise
    finally:
        temp.unlink(missing_ok=True)
    return final_output


if __name__ == "__main__":
    docx_path = r"F:\20230907-accept\FastRun\datax\docs\待转换文件.docx"  # 替换为你的文件路径

    total = time.perf_counter()
    start = time.perf_counter()
