"""输出 PDF 路径解析。"""

from __future__ import annotations

import pathlib


def get_output_pdf_path(source: str | pathlib.Path) -> pathlib.Path:
    """根据源文件路径推导默认输出双层 PDF 路径（同目录、同主名）。"""
    source_path = pathlib.Path(source).resolve()
    return source_path.parent / f"{source_path.stem}.pdf"


def resolve_output_pdf_path(
    source_file: str | pathlib.Path,
    output_path: str | pathlib.Path | None = None,
) -> pathlib.Path:
    """
    解析最终输出 PDF 路径。

    Args:
        source_file: 源 Office 文件。
        output_path: 可选；为 ``None`` 时写到源文件同目录；
            若指向已存在目录则在该目录下使用源文件主名；
            否则视为目标文件路径（自动补 ``.pdf``）。

    Returns:
        解析后的绝对 PDF 路径。
    """
    source_path = pathlib.Path(source_file).resolve()
    if output_path is None:
        return get_output_pdf_path(source_path)

    candidate = pathlib.Path(output_path).expanduser()
    if candidate.exists() and candidate.is_dir():
        return (candidate / f"{source_path.stem}.pdf").resolve()
    if candidate.suffix.lower() != ".pdf":
        candidate = candidate.with_suffix(".pdf")
    if not candidate.is_absolute():
        candidate = candidate.resolve()
    return candidate


__all__ = ["get_output_pdf_path", "resolve_output_pdf_path"]
