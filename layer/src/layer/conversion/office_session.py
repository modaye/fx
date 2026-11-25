"""Office COM 会话管理（批处理期间复用 Word/Excel 应用实例）。"""

from __future__ import annotations

import pathlib
import time
from typing import Any

import win32com.client
from loguru import logger

from layer.conversion.com_runtime import (
    collect_com_garbage,
    get_com_process_id,
    kill_process,
    release_com_object,
    run_on_office_thread,
    schedule_office_task,
    wait_process_exit,
)

# Excel ExportAsFixedFormat 常量
XL_TYPE_PDF = 0
XL_QUALITY_STANDARD = 0

# Word ExportAsFixedFormat 常量
WD_EXPORT_FORMAT_PDF = 17
WD_EXPORT_OPTIMIZE_FOR_PRINT = 0
WD_EXPORT_ALL_DOCUMENT = 0
WD_EXPORT_DOCUMENT_CONTENT = 0
WD_EXPORT_CREATE_HEADING_BOOKMARKS = 1

_batch_active = False
_excel_app: Any | None = None
_word_app: Any | None = None


def _configure_excel_app(app: Any) -> None:
    app.Visible = False
    app.DisplayAlerts = False
    app.ScreenUpdating = False
    app.EnableEvents = False
    app.Interactive = False


def _configure_word_app(app: Any) -> None:
    app.Visible = False
    app.DisplayAlerts = False


def _ensure_excel_app() -> Any:
    global _excel_app
    if _excel_app is None:
        started_at = time.perf_counter()
        _excel_app = win32com.client.DispatchEx("Excel.Application")
        _configure_excel_app(_excel_app)
        logger.info("Excel 应用实例已启动，耗时 {:.2f}s", time.perf_counter() - started_at)
    return _excel_app


def _ensure_word_app() -> Any:
    global _word_app
    if _word_app is None:
        started_at = time.perf_counter()
        _word_app = win32com.client.DispatchEx("Word.Application")
        _configure_word_app(_word_app)
        logger.info("Word 应用实例已启动，耗时 {:.2f}s", time.perf_counter() - started_at)
    return _word_app


def _shutdown_excel_app() -> None:
    global _excel_app
    if _excel_app is None:
        return

    started_at = time.perf_counter()
    process_id = get_com_process_id(_excel_app)
    app = _excel_app
    _excel_app = None
    try:
        app.Quit()
    except Exception as exc:
        logger.warning("Excel 退出失败: {}", exc)

    if not wait_process_exit(process_id):
        kill_process(process_id)

    release_com_object(app)
    collect_com_garbage()
    logger.info("Excel 应用实例已释放，耗时 {:.2f}s", time.perf_counter() - started_at)


def _shutdown_word_app() -> None:
    global _word_app
    if _word_app is None:
        return

    started_at = time.perf_counter()
    process_id = get_com_process_id(_word_app)
    app = _word_app
    _word_app = None
    try:
        app.Quit()
    except Exception as exc:
        logger.warning("Word 退出失败: {}", exc)

    if not wait_process_exit(process_id):
        kill_process(process_id)

    release_com_object(app)
    collect_com_garbage()
    logger.info("Word 应用实例已释放，耗时 {:.2f}s", time.perf_counter() - started_at)


def _begin_batch_impl() -> None:
    global _batch_active
    _batch_active = True
    logger.info("Office COM 批处理会话已开始（将复用 Word/Excel 实例）")


def _end_batch_impl() -> None:
    global _batch_active
    _batch_active = False
    _shutdown_excel_app()
    _shutdown_word_app()
    logger.info("Office COM 批处理会话已结束")


def _export_excel(source: pathlib.Path, target: pathlib.Path) -> None:
    """在已复用的 Excel 实例中导出单个工作簿。"""
    started_at = time.perf_counter()
    workbook = None
    try:
        excel = _ensure_excel_app()
        workbook = excel.Workbooks.Open(str(source), ReadOnly=True, UpdateLinks=0)
        workbook.ExportAsFixedFormat(
            Type=XL_TYPE_PDF,
            Filename=str(target),
            Quality=XL_QUALITY_STANDARD,
            IncludeDocProperties=True,
            IgnorePrintAreas=False,
            OpenAfterPublish=False,
        )
        logger.info(
            "Excel 导出完成，耗时 {:.2f}s，输出: {}",
            time.perf_counter() - started_at,
            target,
        )
    except Exception as exc:
        raise RuntimeError(f"Excel 转 PDF 失败: {exc}") from exc
    finally:
        if workbook is not None:
            try:
                workbook.Close(SaveChanges=False)
            except Exception as exc:
                logger.warning("Excel 工作簿关闭失败: {}", exc)
            release_com_object(workbook)
        if not _batch_active:
            _shutdown_excel_app()


def _export_word(source: pathlib.Path, target: pathlib.Path) -> None:
    """在已复用的 Word 实例中导出单个文档。"""
    started_at = time.perf_counter()
    doc = None
    try:
        word = _ensure_word_app()
        doc = word.Documents.Open(str(source), ReadOnly=True)
        doc.ExportAsFixedFormat(
            OutputFileName=str(target),
            ExportFormat=WD_EXPORT_FORMAT_PDF,
            OpenAfterExport=False,
            OptimizeFor=WD_EXPORT_OPTIMIZE_FOR_PRINT,
            Range=WD_EXPORT_ALL_DOCUMENT,
            Item=WD_EXPORT_DOCUMENT_CONTENT,
            IncludeDocProps=True,
            KeepIRM=True,
            CreateBookmarks=WD_EXPORT_CREATE_HEADING_BOOKMARKS,
            DocStructureTags=True,
            BitmapMissingFonts=True,
            UseISO19005_1=False,
        )
        logger.info(
            "Word 导出完成，耗时 {:.2f}s，输出: {}",
            time.perf_counter() - started_at,
            target,
        )
    except Exception as exc:
        raise RuntimeError(f"Word 转 PDF 失败: {exc}") from exc
    finally:
        if doc is not None:
            try:
                doc.Close(SaveChanges=False)
            except Exception as exc:
                logger.warning("Word 文档关闭失败: {}", exc)
            release_com_object(doc)
        if not _batch_active:
            _shutdown_word_app()


def begin_batch() -> None:
    """开始批处理会话（在整批转换开始前调用）。"""
    run_on_office_thread(_begin_batch_impl)


def end_batch() -> None:
    """结束批处理会话并在后台释放 Office 实例（整批转换结束后调用）。"""
    schedule_office_task(_end_batch_impl)


def export_excel_to_pdf(source: str | pathlib.Path, target: str | pathlib.Path) -> None:
    """将 Excel 工作簿导出为 PDF（复用会话内 Excel 实例）。"""
    run_on_office_thread(
        _export_excel,
        pathlib.Path(source).resolve(),
        pathlib.Path(target).resolve(),
    )


def export_word_to_pdf(source: str | pathlib.Path, target: str | pathlib.Path) -> None:
    """将 Word 文档导出为 PDF（复用会话内 Word 实例）。"""
    run_on_office_thread(
        _export_word,
        pathlib.Path(source).resolve(),
        pathlib.Path(target).resolve(),
    )
