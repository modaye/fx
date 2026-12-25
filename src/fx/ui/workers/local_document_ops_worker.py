"""本机 Word / Excel / PDF 批量转换与合并（后台线程，避免阻塞对话框）。"""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.domain.windows_filename import sanitize_windows_filename
from fx.features.document_ops.application.api import (
    convert_office_to_pdf,
    is_excel_pdf_source,
    merge_docx_files,
    merge_pdf_files,
)
from fx.ui.system_open import unique_disk_path
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin


class LocalDocumentOpKind(Enum):
    """本机文档操作类型。"""

    WORD_TO_PDF = "word_to_pdf"
    """Word / Excel → 普通 PDF（历史 id，导航仍用此键）。"""

    WORD_TO_DOUBLE_PDF = "word_to_double_pdf"
    """Word / Excel → 双层 PDF（历史 id；已合并原 Excel 单独入口）。"""

    EXCEL_TO_DOUBLE_PDF = "excel_to_double_pdf"
    """兼容旧调用：与 ``WORD_TO_DOUBLE_PDF`` 同义。"""

    MERGE_DOCX = "merge_docx"
    MERGE_PDF = "merge_pdf"


def _pdf_beside(src: Path) -> Path:
    """同目录 PDF 名。源文件名若含 Windows 非法字符，先换成可创建的名称。"""
    desired = src.with_suffix(".pdf")
    return desired.with_name(sanitize_windows_filename(desired.name, fallback="未命名.pdf"))


def resolve_local_output_path(
    desired: Path,
    *,
    overwrite: bool,
) -> Path:
    """解析输出路径：文件名先换成 Windows 可创建的形式，不覆盖时对已存在文件自动加序号。"""
    desired = desired.with_name(sanitize_windows_filename(desired.name, fallback="未命名"))
    if overwrite or not desired.exists():
        return desired
    return unique_disk_path(desired.parent, desired.name)


class LocalDocumentOpsWorker(QThread, TaskBoundMixin):
    """
    在子线程执行本机文档操作。

    - 转换类：对每个源文件生成同目录 ``stem.pdf``（或用户指定规则）。
    - 合并类：将 ``sources`` 按列表顺序合并到 ``output_path``。
    """

    log_line = Signal(str)
    progress = Signal(int, int, str)
    finished_ok = Signal(list)
    """成功时发出输出文件绝对路径字符串列表。"""
    failed = Signal(str)

    def __init__(
        self,
        kind: LocalDocumentOpKind,
        sources: list[Path],
        *,
        output_path: Path | None = None,
        dpi: int = 300,
        overwrite: bool = False,
        parent: QThread | None = None,
    ) -> None:
        super().__init__(parent)
        self._kind = kind
        self._sources = [p.resolve() for p in sources]
        if output_path is None:
            self._output_path = None
        else:
            safe_output = output_path.with_name(
                sanitize_windows_filename(output_path.name, fallback="未命名")
            )
            self._output_path = safe_output.resolve()
        self._dpi = dpi
        self._overwrite = overwrite

    def _log(self, text: str) -> None:
        self.log_line.emit(text)

    def _emit_progress(self, current: int, total: int, text: str) -> None:
        self.progress.emit(current, total, text)

    def run(self) -> None:  # type: ignore[override]
        try:
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            outputs = self._run_impl()
            if self.is_cancel_requested():
                self.note_cancelled()
                return
            paths = [str(p) for p in outputs]
            self.note_success(paths)
            self.finished_ok.emit(paths)
        except InterruptedError:
            self.note_cancelled()
        except Exception as e:  # noqa: BLE001
            self.note_failure(str(e))
            self.failed.emit(str(e))

    def _run_impl(self) -> list[Path]:
        kind = self._kind
        if kind == LocalDocumentOpKind.WORD_TO_PDF:
            return self._run_convert_batch(double_layer=False)
        if kind in (
            LocalDocumentOpKind.WORD_TO_DOUBLE_PDF,
            LocalDocumentOpKind.EXCEL_TO_DOUBLE_PDF,
        ):
            return self._run_convert_batch(double_layer=True)
        if kind == LocalDocumentOpKind.MERGE_DOCX:
            return self._run_merge_docx()
        if kind == LocalDocumentOpKind.MERGE_PDF:
            return self._run_merge_pdf()
        raise ValueError(f"未知操作类型: {kind}")

    def _run_convert_batch(self, *, double_layer: bool) -> list[Path]:
        total = len(self._sources)
        outputs: list[Path] = []
        if double_layer:
            from layer import begin_batch, end_batch, main as layer_office_to_double_pdf

            begin_batch()
            try:
                for i, src in enumerate(self._sources):
                    if self.is_cancel_requested():
                        raise InterruptedError("任务已取消")
                    self._emit_progress(i + 1, total, f"正在处理：{src.name}")
                    desired = _pdf_beside(src)
                    out = resolve_local_output_path(desired, overwrite=self._overwrite)
                    self._log(f"双层 PDF：{src.name} → {out.name}")
                    layer_office_to_double_pdf(str(src), dpi=self._dpi, output_path=str(out))
                    outputs.append(out.resolve())
                    self._log(f"完成：{out}")
            finally:
                end_batch()
            self._emit_progress(total, total, "全部完成")
            return outputs

        # 普通 PDF：Word 走 docx2pdf；Excel 走 layer COM（有 Excel 时开批处理会话）
        need_excel_batch = any(is_excel_pdf_source(s) for s in self._sources)
        if need_excel_batch:
            from layer import begin_batch, end_batch

            begin_batch()
        try:
            for i, src in enumerate(self._sources):
                if self.is_cancel_requested():
                    raise InterruptedError("任务已取消")
                self._emit_progress(i + 1, total, f"正在处理：{src.name}")
                desired = _pdf_beside(src)
                out = resolve_local_output_path(desired, overwrite=self._overwrite)
                kind_label = "Excel → PDF" if is_excel_pdf_source(src) else "Word → PDF"
                self._log(f"{kind_label}：{src.name} → {out.name}")

                def on_msg(msg: str) -> None:
                    text = (msg or "").strip()
                    if text:
                        self._log(text)

                convert_office_to_pdf(src, out, progress=on_msg)
                outputs.append(out.resolve())
                self._log(f"完成：{out}")
        finally:
            if need_excel_batch:
                end_batch()
        self._emit_progress(total, total, "全部完成")
        return outputs

    def _run_merge_docx(self) -> list[Path]:
        if self._output_path is None:
            raise ValueError("未指定合并输出路径")
        out = resolve_local_output_path(self._output_path, overwrite=self._overwrite)
        self._emit_progress(0, 0, "正在合并 Word 文档…")
        self._log(f"合并 {len(self._sources)} 个 Word → {out}")

        def on_msg(msg: str) -> None:
            if msg:
                self._log(msg)

        merge_docx_files(self._sources, out, progress=on_msg)
        self._emit_progress(0, 0, "合并完成")
        self._log(f"完成：{out}")
        return [out.resolve()]

    def _run_merge_pdf(self) -> list[Path]:
        if self._output_path is None:
            raise ValueError("未指定合并输出路径")
        out = resolve_local_output_path(self._output_path, overwrite=self._overwrite)
        self._emit_progress(0, 0, "正在合并 PDF…")
        self._log(f"合并 {len(self._sources)} 个 PDF → {out}")

        def on_msg(msg: str) -> None:
            if msg:
                self._log(msg)

        merge_pdf_files(self._sources, out, progress=on_msg)
        self._emit_progress(0, 0, "合并完成")
        self._log(f"完成：{out}")
        return [out.resolve()]


__all__ = [
    "LocalDocumentOpKind",
    "LocalDocumentOpsWorker",
    "resolve_local_output_path",
]
