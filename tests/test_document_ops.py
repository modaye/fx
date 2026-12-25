"""document_ops 中单测可稳定覆盖的部分（docx2pdf 转换路径 mock）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.features.document_ops.infrastructure.document_ops import convert_docx_to_pdf_docx2pdf


def test_convert_docx_to_pdf_docx2pdf_writes_pdf(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """使用假 convert：验证目标路径写入与函数契约。"""

    def fake_convert(docx: str, pdf: str) -> None:
        assert Path(docx).suffix.lower() == ".docx"
        Path(pdf).parent.mkdir(parents=True, exist_ok=True)
        Path(pdf).write_bytes(b"%PDF-fake")

    import docx2pdf

    monkeypatch.setattr(docx2pdf, "convert", fake_convert)

    docx = tmp_path / "a.docx"
    docx.write_bytes(b"PK\x03\x04")
    pdf = tmp_path / "out" / "a.pdf"
    out = convert_docx_to_pdf_docx2pdf(docx, pdf)
    assert out == pdf.resolve()
    assert pdf.read_bytes() == b"%PDF-fake"


def test_convert_docx_to_pdf_docx2pdf_missing_source(tmp_path: Path) -> None:
    docx = tmp_path / "nope.docx"
    pdf = tmp_path / "o.pdf"
    with pytest.raises(FileNotFoundError):
        convert_docx_to_pdf_docx2pdf(docx, pdf)
