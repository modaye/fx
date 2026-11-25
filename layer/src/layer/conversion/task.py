"""文档转换任务编排（Word / Excel → 双层 PDF）。"""

from __future__ import annotations

import pathlib
import tempfile
import time
import uuid

from loguru import logger

from layer.conversion.excel import excel2pdf
from layer.conversion.formats import get_file_type_label, is_excel, is_supported, is_word
from layer.conversion.output_paths import resolve_output_pdf_path
from layer.conversion.pipeline import add_bookmarks_to_pdf
from layer.conversion.word import word2pdf


def convert_office_to_pdf(source: str | pathlib.Path, pdf_path: str | pathlib.Path) -> None:
    """
    根据文件类型调用 Word 或 Excel COM 接口导出 PDF。

    Args:
        source: 源 Office 文件路径。
        pdf_path: 临时或最终 PDF 路径。

    Raises:
        ValueError: 不支持的文件类型。
    """
    source_path = pathlib.Path(source)
    if is_word(source_path):
        word2pdf(source_path, pdf_path)
        return
    if is_excel(source_path):
        excel2pdf(source_path, pdf_path)
        return
    raise ValueError(f"不支持的文件类型: {source_path.suffix}")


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
    """
    将 Word/Excel 文件转换为双层 PDF。

    Args:
        file: 源文件路径。
        dpi: 图像层 DPI。
        output_path: 可选最终输出路径（目录或 ``.pdf`` 文件）；
            默认写到源文件同目录。

    Returns:
        生成的双层 PDF 路径。
    """
    source = pathlib.Path(file).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"源文件不存在: {source}")
    if not is_supported(source):
        raise ValueError(f"不支持的文件类型: {source.suffix}")

    final_output = resolve_output_pdf_path(source, output_path)
    final_output.parent.mkdir(parents=True, exist_ok=True)
    file_label = get_file_type_label(source)
    temp_pdf = _create_temp_pdf_path()

    try:
        started_at = time.perf_counter()
        logger.info(
            "layer.run_task 开始 source={} final_output={} dpi={} temp_pdf={}",
            source,
            final_output,
            dpi,
            temp_pdf,
        )
        logger.info("正在转换 {} 文件：{}", file_label, source)
        convert_office_to_pdf(source, temp_pdf)
        office_finished_at = time.perf_counter()
        logger.info(
            "{} 导出完成（耗时 {:.2f}s），正在生成双层 PDF",
            file_label,
            office_finished_at - started_at,
        )
        add_bookmarks_to_pdf(str(temp_pdf), str(final_output), None, dpi=dpi)
        logger.info(
            "双层 PDF 生成完成，耗时 {:.2f}s",
            time.perf_counter() - office_finished_at,
        )
        return final_output
    except Exception:
        logger.exception(
            "layer.run_task 失败 source={} final_output={}",
            source,
            final_output,
        )
        raise
    finally:
        temp_pdf.unlink(missing_ok=True)


__all__ = ["convert_office_to_pdf", "run_task"]
