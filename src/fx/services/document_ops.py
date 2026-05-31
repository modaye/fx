"""本地文档操作：docx2pdf / LibreOffice 转 PDF、Word/PDF 合并（供上下文菜单与任务栏调用）。"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from loguru import logger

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
    """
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
    默认使用 ``docx2pdf``（稳定、与现有部署一致）。

    仅在 ``docx2pdf`` 抛错时，于 Windows 上再尝试常驻 Word COM（``word_pdf_persistent``）
    作为次要回退；COM 在专用 STA 线程内串行执行。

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
        try:
            return convert_docx_to_pdf_docx2pdf(docx_path, pdf_path, progress=progress)
        except Exception as first_err:  # noqa: BLE001
            if sys.platform != "win32":
                raise
            logger.warning("docx2pdf 失败，尝试常驻 Word 回退: {}", first_err)
            try:
                from fx.services.word_pdf_persistent import try_convert_with_persistent_word

                result = try_convert_with_persistent_word(docx_path, pdf_path, progress=progress)
                if result is not None:
                    return result
            except Exception as e:  # noqa: BLE001
                logger.warning("常驻 Word 回退也失败: {}", e)
            raise first_err
    finally:
        lock.release()


def recover_after_docx_to_pdf_worker_abort() -> None:
    """
    用户强制终止 Word→PDF 转换线程后调用。

    ``terminate()`` 不会执行 ``finally``，可能导致 :data:`_DOCX_TO_PDF_LOCK` 永久占用；
    并尽量关闭常驻 Word COM 桥，避免孤儿 WINWORD 进程。
    """
    lock = _DOCX_TO_PDF_LOCK
    try:
        if lock.locked():
            lock.release()
    except RuntimeError:
        pass
    if sys.platform == "win32":
        try:
            from fx.services.word_pdf_persistent import shutdown_persistent_word_pdf_bridge

            shutdown_persistent_word_pdf_bridge()
        except Exception as e:  # noqa: BLE001
            logger.debug("recover_after_docx_to_pdf_worker_abort: {}", e)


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
    "find_libreoffice",
    "merge_docx_files",
    "merge_pdf_files",
    "recover_after_docx_to_pdf_worker_abort",
]
