"""从 Word 文档中抽出参保证明判定要用的正文和缴费月份列。

扫描把一份 ``.docx`` 当成一份材料：正文、表格和内嵌图片的文字合在一起判定。
图片字节仍由 :mod:`fx.features.document_ops.infrastructure.docx_embedded_images` 抽取；这里只负责文字和
表格里被表头点名的缴费月份，避免把公章、二维码上的数字当成缴费记录。
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from docx import Document
from docx.document import Document as DocumentObject
from docx.table import Table

from fx_certscan.payments import YearMonth, extract_payment_months

__all__ = [
    "PAY_MONTH_COLUMN_KEYWORDS",
    "DocxCertificateText",
    "DocxTextExtractError",
    "extract_certificate_text",
]


PAY_MONTH_COLUMN_KEYWORDS: tuple[str, ...] = (
    "缴费月份",
    "缴费年月",
    "参保月份",
    "缴费所属期",
    "所属年月",
)
"""表头里出现其中任一短语，就认定该列是缴费月份。"""


class DocxTextExtractError(RuntimeError):
    """Word 正文无法解析（损坏、加密，或其实不是 OOXML）。"""


@dataclass(frozen=True, slots=True)
class DocxCertificateText:
    """一份 Word 里参与证件判定的文字，以及表格列中的缴费月份。"""

    body_text: str
    """段落和全部单元格拼成的正文。图片 OCR 不在这里。"""

    pay_months: tuple[YearMonth, ...]
    """「缴费月份」列里读到的月份，按出现顺序、已去重。没有该列时为空。"""

    @classmethod
    def empty(cls) -> DocxCertificateText:
        """解析失败时的空结果，调用方仍可继续识别内嵌图片。"""
        return cls(body_text="", pay_months=())


def extract_certificate_text(payload: bytes) -> DocxCertificateText:
    """
    读取 Word 的段落和表格。

    Args:
        payload: ``.docx`` / ``.docm`` 的完整字节。

    Returns:
        正文与缴费月份列。文档里没有表格时，月份为空元组。

    Raises:
        DocxTextExtractError: 文件不是可读的 Word 文档。
    """
    try:
        document = Document(io.BytesIO(payload))
    except Exception as exc:  # noqa: BLE001
        raise DocxTextExtractError(f"无法读取 Word 正文：{exc}") from exc
    return _read_document(document)


def _read_document(document: DocumentObject) -> DocxCertificateText:
    """从已打开的文档收集段落、单元格和缴费月份列。"""
    texts: list[str] = []
    for paragraph in document.paragraphs:
        stripped = paragraph.text.strip()
        if stripped:
            texts.append(stripped)

    months: list[YearMonth] = []
    seen: set[YearMonth] = set()
    for table in document.tables:
        _consume_table(table, texts, months, seen)
    return DocxCertificateText(body_text="\n".join(texts), pay_months=tuple(months))


def _consume_table(
    table: Table,
    texts: list[str],
    months: list[YearMonth],
    seen: set[YearMonth],
) -> None:
    """把一张表的单元格并入正文，并在表头命中时抽取缴费月份列。"""
    if not table.rows:
        return
    headers = [cell.text.strip() for cell in table.rows[0].cells]
    column = _pay_month_column(headers)
    for row in table.rows:
        cells = [cell.text.strip() for cell in row.cells]
        texts.extend(cell for cell in cells if cell)
        if column is None or column >= len(cells):
            continue
        for month in extract_payment_months(cells[column]):
            if month in seen:
                continue
            seen.add(month)
            months.append(month)


def _pay_month_column(headers: list[str]) -> int | None:
    """返回表头中缴费月份列的下标；没有则 ``None``。"""
    for index, header in enumerate(headers):
        if any(keyword in header for keyword in PAY_MONTH_COLUMN_KEYWORDS):
            return index
    return None
