"""模板后处理：表格删除「整行空白」而非「含关键字子串」的行，以及子文档报错文案。"""

from __future__ import annotations

from pathlib import Path

from docx import Document

from fx.services.template_engine.postprocess import postprocess_document
from fx.services.template_engine.subdocuments import (
    format_subdoc_section_mismatch_detail,
    subdoc_user_facing_reference,
)


def test_format_subdoc_section_mismatch_detail_when_subdoc_has_more_sections() -> None:
    detail = format_subdoc_section_mismatch_detail(6, 14)
    assert "14" in detail
    assert "6" in detail
    assert "-8" in detail
    assert "越界" in detail


def test_format_subdoc_section_mismatch_detail_when_counts_unknown() -> None:
    detail = format_subdoc_section_mismatch_detail(-1, 3)
    assert "无法读取" in detail


def test_subdoc_user_facing_reference_hides_batch_cache_path(tmp_path: Path) -> None:
    """批量物化到 .fx-cache/batch-docx 的临时路径不应出现在用户可读说明中。"""
    ws = tmp_path / "workspace"
    ws.mkdir()
    cache = ws / ".fx-cache" / "batch-docx" / "fx-tpl-deadbeef.docx"
    cache.parent.mkdir(parents=True)
    cache.touch()
    assert subdoc_user_facing_reference(str(cache.resolve()), ws) == "数据表中该列所指向的子文档"


def test_subdoc_user_facing_reference_shows_workspace_relative(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    rel = ws / "reports" / "part.docx"
    rel.parent.mkdir(parents=True)
    rel.touch()
    assert subdoc_user_facing_reference("reports/part.docx", ws) == "reports/part.docx"


def test_postprocess_removes_only_fully_empty_table_rows(tmp_path: Path) -> None:
    """含关键字的说明行保留；仅删除各格均为空的行。"""
    doc = Document()
    table = doc.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "列头"
    table.cell(0, 1).text = "字段MARK说明"
    table.cell(1, 0).text = ""
    table.cell(1, 1).text = ""
    table.cell(2, 0).text = "数据"
    table.cell(2, 1).text = "值"
    path = tmp_path / "cleanup.docx"
    doc.save(path)

    postprocess_document(path, ["MARK"])

    out = Document(str(path))
    rows = out.tables[0].rows
    assert len(rows) == 2
    combined = "\n".join(c.text for c in rows[0].cells)
    assert "MARK" in combined
    combined2 = "\n".join(c.text for c in rows[1].cells)
    assert "数据" in combined2 and "值" in combined2


def test_postprocess_second_table_unmarked_when_first_matches(tmp_path: Path) -> None:
    """有关键字命中的表才删空白行；未出现关键字的表不处理（避免误清其它版式表）。"""
    doc = Document()
    t1 = doc.add_table(rows=2, cols=1)
    t1.cell(0, 0).text = "表一说明KEY"
    t1.cell(1, 0).text = ""
    t2 = doc.add_table(rows=2, cols=1)
    t2.cell(0, 0).text = "无关键字"
    t2.cell(1, 0).text = ""
    path = tmp_path / "two_tables.docx"
    doc.save(path)

    postprocess_document(path, ["KEY"])

    out = Document(str(path))
    assert len(out.tables[0].rows) == 1
    assert len(out.tables[1].rows) == 2
