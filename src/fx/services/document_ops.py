"""本地文档操作：docx2pdf / LibreOffice 转 PDF、Word/PDF 合并（供上下文菜单与任务栏调用）。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docxcompose.composer import Composer
from pypdf import PdfWriter

# Windows 上 docx2pdf 与 Word 自动化通常无法安全并发；全进程内串行化，多 Tab/多任务真实排队。
_DOCX_TO_PDF_LOCK = threading.Lock()


def convert_docx_to_pdf_docx2pdf(
    docx_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """
    使用 ``docx2pdf`` 将 ``.docx`` 转为 ``.pdf``（Windows 下通常依赖本机已安装的 Word）。

    需在环境中安装 ``docx2pdf``；与 UI 线程解耦，请在 :class:`~PySide6.QtCore.QThread` 中调用。

    PyInstaller 无控制台发行包中 ``docx2pdf`` 依赖的 ``tqdm`` 可能极慢，打包模式下会禁用进度条。
    """
    if getattr(sys, "frozen", False):
        os.environ.setdefault("TQDM_DISABLE", "1")

    try:
        import docx2pdf
    except ImportError as exc:
        raise RuntimeError("未安装 docx2pdf，请执行：pip/uv add docx2pdf") from exc

    docx_path = docx_path.resolve()
    pdf_path = pdf_path.resolve()
    if not docx_path.is_file():
        raise FileNotFoundError(f"找不到 Word 文档: {docx_path}")

    if progress:
        progress("docx2pdf：开始转换…")
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    docx2pdf.convert(str(docx_path), str(pdf_path))
    if not pdf_path.is_file():
        raise FileNotFoundError(f"未生成 PDF: {pdf_path}")
    if progress:
        progress("docx2pdf：转换完成")
    return pdf_path


def find_libreoffice() -> str | None:
    soffice = shutil.which("soffice")
    if soffice:
        return soffice
    for candidate in (
        Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
        Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    ):
        if candidate.exists():
            return str(candidate)
    return None


def _open_docx_for_merge(path: Path) -> Document:
    if path.is_file() and path.stat().st_size == 0:
        msg = f"无法合并「{path.name}」：文件为 0 字节。"
        raise ValueError(msg)
    try:
        return Document(str(path))
    except PackageNotFoundError as exc:
        raise ValueError(
            f"无法打开「{path.name}」：不是有效的 Word 文档（.docx 须为可解压的 ZIP 包）。"
        ) from exc


def convert_docx_to_pdf_best_available(
    docx_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """
    使用 ``docx2pdf`` 将 Word 转为 PDF（Windows 下依赖本机 Microsoft Word）。

    全进程对 docx→PDF 使用互斥锁：同时打开多份 Word 预览时，后发起的任务在锁上等待，
    避免多路 docx2pdf/Word 争用导致失败。

    请在后台线程调用。
    """
    docx_path = docx_path.resolve()
    pdf_path = pdf_path.resolve()
    if not docx_path.is_file():
        raise FileNotFoundError(f"找不到 Word 文档: {docx_path}")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    lock = _DOCX_TO_PDF_LOCK
    if not lock.acquire(blocking=False):
        if progress:
            progress("排队：等待其他文档完成 Word→PDF…")
        lock.acquire()
    try:
        return convert_docx_to_pdf_docx2pdf(docx_path, pdf_path, progress=progress)
    finally:
        lock.release()


_EXCEL_TO_PDF_SUFFIXES = (".xlsx", ".xls", ".xlsm")
_WORD_TO_PDF_SUFFIXES = (".docx", ".docm")


def is_excel_pdf_source(path: Path | str) -> bool:
    """是否为可导出为普通 PDF 的 Excel 扩展名。"""
    name = path.name if isinstance(path, Path) else str(path)
    return name.lower().endswith(_EXCEL_TO_PDF_SUFFIXES)


def is_word_pdf_source(path: Path | str) -> bool:
    """是否为可导出为普通 PDF 的 Word 扩展名。"""
    name = path.name if isinstance(path, Path) else str(path)
    return name.lower().endswith(_WORD_TO_PDF_SUFFIXES)


def convert_excel_to_pdf(
    excel_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """
    使用本机 Excel COM（``layer.conversion.excel.excel2pdf``）将工作簿导出为 PDF。

    请在后台线程调用；批量场景外层可配合 ``layer.begin_batch`` / ``end_batch``。
    """
    excel_path = excel_path.resolve()
    pdf_path = pdf_path.resolve()
    if not excel_path.is_file():
        raise FileNotFoundError(f"找不到 Excel 工作簿: {excel_path}")
    if not is_excel_pdf_source(excel_path):
        raise ValueError(f"不支持的 Excel 类型: {excel_path.suffix}")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if progress:
        progress("Excel COM：开始导出 PDF…")
    from layer.conversion.excel import excel2pdf

    excel2pdf(excel_path, pdf_path)
    if not pdf_path.is_file():
        raise FileNotFoundError(f"未生成 PDF: {pdf_path}")
    if progress:
        progress("Excel COM：导出完成")
    return pdf_path


def convert_office_to_pdf(
    source_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """
    按扩展名将 Word 或 Excel 转为普通 PDF。

    - Word：``docx2pdf``（本机 Word）
    - Excel：``layer`` Excel COM
    """
    source_path = source_path.resolve()
    if is_excel_pdf_source(source_path):
        return convert_excel_to_pdf(source_path, pdf_path, progress=progress)
    if is_word_pdf_source(source_path):
        return convert_docx_to_pdf_best_available(source_path, pdf_path, progress=progress)
    raise ValueError(f"不支持转为 PDF 的文件类型: {source_path.suffix}")


def recover_after_docx_to_pdf_worker_abort() -> None:
    """
    用户强制终止 Word→PDF 转换线程后调用。

    ``terminate()`` 不会执行 ``finally``，可能导致 :data:`_DOCX_TO_PDF_LOCK` 永久占用。
    """
    lock = _DOCX_TO_PDF_LOCK
    try:
        if lock.locked():
            lock.release()
    except RuntimeError:
        pass


def convert_docx_to_pdf_libreoffice(
    docx_path: Path,
    pdf_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """
    使用 LibreOffice 无界面模式将 .docx 转为 PDF。

    未检测到 ``soffice`` 时抛出 ``RuntimeError``。
    """
    if progress:
        progress("正在调用 LibreOffice 转换…")
    soffice = find_libreoffice()
    if not soffice:
        raise RuntimeError("未找到 LibreOffice（soffice）。请安装 LibreOffice 或将其加入 PATH。")
    out_dir = str(pdf_path.parent)
    subprocess.run(
        [
            soffice,
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            out_dir,
            str(docx_path),
        ],
        check=True,
        capture_output=True,
        timeout=120,
    )
    generated = pdf_path.parent / f"{docx_path.stem}.pdf"
    if not generated.exists():
        raise FileNotFoundError(f"未生成 PDF: {generated}")
    if progress:
        progress("整理输出文件…")
    if generated.resolve() != pdf_path.resolve():
        if pdf_path.exists():
            pdf_path.unlink()
        generated.replace(pdf_path)
    return pdf_path


def merge_docx_files(
    source_paths: list[Path],
    output_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    if not source_paths:
        raise ValueError("没有可合并的 Word 文件")
    if progress:
        progress("读取 Word 文档…")
    base_doc = _open_docx_for_merge(source_paths[0])
    composer = Composer(base_doc)
    for source_path in source_paths[1:]:
        if progress:
            progress(f"合并: {source_path.name}")
        composer.append(_open_docx_for_merge(source_path))
    if progress:
        progress("写入合并结果…")
    composer.save(str(output_path))
    return output_path


def merge_pdf_files(
    source_paths: list[Path],
    output_path: Path,
    *,
    progress: Callable[[str], None] | None = None,
) -> Path:
    if not source_paths:
        raise ValueError("没有可合并的 PDF 文件")
    writer = PdfWriter()
    for source_path in source_paths:
        if progress:
            progress(f"合并: {source_path.name}")
        writer.append(str(source_path))
    with output_path.open("wb") as handle:
        writer.write(handle)
    return output_path


__all__ = [
    "convert_docx_to_pdf_best_available",
    "convert_docx_to_pdf_docx2pdf",
    "convert_docx_to_pdf_libreoffice",
    "convert_excel_to_pdf",
    "convert_office_to_pdf",
    "find_libreoffice",
    "is_excel_pdf_source",
    "is_word_pdf_source",
    "merge_docx_files",
    "merge_pdf_files",
    "recover_after_docx_to_pdf_worker_abort",
]
