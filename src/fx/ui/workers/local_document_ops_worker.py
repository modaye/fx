"""本机 Word / PDF 批量转换与合并（后台线程，避免阻塞对话框）。"""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from fx.services.document_ops import (
    convert_docx_to_pdf_best_available,
    merge_docx_files,
    merge_pdf_files,
)


class LocalDocumentOpKind(Enum):
    """本机文档操作类型。"""

    WORD_TO_PDF = "word_to_pdf"
    WORD_TO_DOUBLE_PDF = "word_to_double_pdf"
    MERGE_DOCX = "merge_docx"
    MERGE_PDF = "merge_pdf"


def _unique_disk_path(out_dir: Path, filename: str) -> Path:
    p = out_dir / filename
    if not p.exists():
        return p
    stem = Path(filename).stem
    suf = Path(filename).suffix
    for i in range(2, 10_000):
        cand = out_dir / f"{stem} ({i}){suf}"
        if not cand.exists():
            return cand
    import uuid

    return out_dir / f"{stem}_{uuid.uuid4().hex[:8]}{suf}"


def resolve_local_output_path(
    desired: Path,
    *,
    overwrite: bool,
) -> Path:
    """解析输出路径：不覆盖时对已存在文件自动加序号。"""
    if overwrite or not desired.exists():
        return desired
    return _unique_disk_path(desired.parent, desired.name)


class LocalDocumentOpsWorker(QThread):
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
        self._output_path = output_path.resolve() if output_path is not None else None
        self._dpi = dpi
        self._overwrite = overwrite

    def _log(self, text: str) -> None:
        self.log_line.emit(text)

    def _emit_progress(self, current: int, total: int, text: str) -> None:
        self.progress.emit(current, total, text)

    def run(self) -> None:  # type: ignore[override]
        try:
            outputs = self._run_impl()
            self.finished_ok.emit([str(p) for p in outputs])
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))

    def _run_impl(self) -> list[Path]:
        kind = self._kind
        if kind in (LocalDocumentOpKind.WORD_TO_PDF, LocalDocumentOpKind.WORD_TO_DOUBLE_PDF):
            return self._run_convert_batch(double_layer=kind == LocalDocumentOpKind.WORD_TO_DOUBLE_PDF)
        if kind == LocalDocumentOpKind.MERGE_DOCX:
            return self._run_merge_docx()
        if kind == LocalDocumentOpKind.MERGE_PDF:
            return self._run_merge_pdf()
        raise ValueError(f"未知操作类型: {kind}")

    def _run_convert_batch(self, *, double_layer: bool) -> list[Path]:
        total = len(self._sources)
        outputs: list[Path] = []
        for i, src in enumerate(self._sources):
            self._emit_progress(i + 1, total, f"正在处理：{src.name}")
            desired = src.with_suffix(".pdf")
            out = resolve_local_output_path(desired, overwrite=self._overwrite)
            if double_layer:
                from layer import main as layer_word_to_double_pdf

                self._log(f"双层 PDF：{src.name} → {out.name}")
                layer_word_to_double_pdf(str(src), dpi=self._dpi, output_path=str(out))
            else:
                self._log(f"Word → PDF：{src.name} → {out.name}")

                def on_msg(msg: str) -> None:
                    text = (msg or "").strip()
                    if text:
                        self._log(text)

                convert_docx_to_pdf_best_available(src, out, progress=on_msg)
            outputs.append(out.resolve())
            self._log(f"完成：{out}")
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
