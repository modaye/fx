"""Excel 转 PDF（通过 COM 接口）。"""

from __future__ import annotations

import pathlib

from layer.conversion.office_session import export_excel_to_pdf


def excel2pdf(excel_path: str | pathlib.Path, pdf_path: str | pathlib.Path) -> None:
    """
    使用 Excel COM 将工作簿导出为 PDF。

    在批处理会话内会复用同一 Excel 应用实例。

    Args:
        excel_path: Excel 文件路径（``.xlsx`` / ``.xls`` / ``.xlsm``）。
        pdf_path: 输出 PDF 路径。

    Raises:
        RuntimeError: Excel 导出失败时抛出。
    """
    target = pathlib.Path(pdf_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    export_excel_to_pdf(excel_path, target)
