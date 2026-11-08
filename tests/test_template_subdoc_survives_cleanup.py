"""回归测试：子文档正文必须能在渲染后的清洗中存活。

历史缺陷：``collapse_extra_empty_paragraphs`` 仅按 ``paragraph.text`` 判空。
docxtpl 把子文档正文塞进外层 ``<w:t>`` 内部，此时 ``paragraph.text`` 读到空串，
于是整段子文档被当作空段删除——表现为「大量子文档没有被写入」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from loguru import logger

from fx.services.template_engine.postprocess import (
    _is_empty_paragraph,
    collapse_extra_empty_paragraphs,
)
from fx.services.template_engine.prepare import TemplatePreparer


@pytest.fixture(autouse=True)
def _silence_loguru():
    """渲染链路日志较吵，测试期间压低到 WARNING。"""
    logger.remove()
    logger.add(lambda _msg: None, level="WARNING")
    yield
    logger.remove()


def _make_docx(path: Path, paragraphs: list[str]) -> None:
    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)


def _render_with_subdocs(
    tmp_path: Path,
    *,
    subdoc_count: int,
    decorate: bool,
) -> tuple[Document, list[str]]:
    """渲染一个含 ``subdoc_count`` 个子文档占位符的模板，返回文档与子文档标记。"""
    subs = [f"SUBMARK{i}" for i in range(1, subdoc_count + 1)]
    sub_paths = []
    for name in subs:
        p = tmp_path / f"{name}.docx"
        _make_docx(p, [f"{name}-正文"])
        sub_paths.append(p)

    tpl_path = tmp_path / "tpl.docx"
    _make_docx(tpl_path, [f"{{{{ {name} }}}}" for name in subs] + ["END"])

    tpl = TemplatePreparer().open(tpl_path)
    tpl.render({name: tpl.new_subdoc(str(p)) for name, p in zip(subs, sub_paths, strict=True)})
    if decorate:
        # 模拟真实模板：标题等普通段落
        tpl.docx.add_paragraph("尾部说明")
    return tpl.docx, subs


@pytest.mark.parametrize("subdoc_count", [1, 3, 8])
def test_collapse_keeps_all_subdocuments(tmp_path: Path, subdoc_count: int) -> None:
    """无论多少个子文档，清洗后都必须全部保留。"""
    doc, subs = _render_with_subdocs(tmp_path, subdoc_count=subdoc_count, decorate=True)

    collapse_extra_empty_paragraphs(doc, max_empty=0)

    xml = doc.element.body.xml
    missing = [name for name in subs if name not in xml]
    assert not missing, f"清洗后丢失子文档: {missing}"


def test_subdoc_paragraph_is_not_treated_as_empty(tmp_path: Path) -> None:
    """子文档段落虽然 ``paragraph.text`` 为空，但必须判定为非空段。"""
    doc, _ = _render_with_subdocs(tmp_path, subdoc_count=1, decorate=False)

    subdoc_paragraphs = [
        p for p in doc.paragraphs if p._element.xpath(".//w:p") and not p.text.strip()
    ]
    assert subdoc_paragraphs, "未找到承载子文档的段落，测试前提不成立"
    for paragraph in subdoc_paragraphs:
        assert not _is_empty_paragraph(paragraph)


def test_plain_empty_paragraphs_are_still_removed(tmp_path: Path) -> None:
    """修复不能误伤真正的空段：连续空行仍应被压缩掉。"""
    doc, _ = _render_with_subdocs(tmp_path, subdoc_count=1, decorate=False)
    body = doc.element.body
    for _ in range(3):
        doc.add_paragraph("")

    before = len([el for el in body if el.tag.endswith("}p")])
    assert collapse_extra_empty_paragraphs(doc, max_empty=0)
    after = len([el for el in body if el.tag.endswith("}p")])

    assert after < before
    # 子文档仍然在
    assert "SUBMARK1" in body.xml


def test_table_and_drawing_paragraphs_survive_collapse() -> None:
    """含内嵌表格与图片的段落没有可见文本，但同样不能被删除。"""
    doc = Document()
    holder = doc.add_paragraph()
    holder._element.append(doc.add_table(rows=1, cols=1)._tbl)
    doc.add_paragraph("正文")

    assert not _is_empty_paragraph(holder)
    collapse_extra_empty_paragraphs(doc, max_empty=0)

    with_table = [p for p in doc.paragraphs if p._element.xpath(".//w:tbl")]
    assert with_table, "含内嵌表格的段落被误删"
