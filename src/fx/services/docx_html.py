"""
将 .docx 转为应用内 HTML 预览（Mammoth 主路径；python-docx 侧保留变量提取与结构备用转换）。

与 py-tplx ``services/docx_converter.py`` 中 ``DocxConverter`` 的预览与结构提取
部分对齐；应用内不改写 docx（无 in-place 编辑 API）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import mammoth
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from loguru import logger

_VAR_RE = re.compile(r"(\{\{.*?\}\}|\{%.*?%\})")


class BlockType(Enum):
    PARAGRAPH = "paragraph"
    TABLE = "table"


@dataclass
class RunInfo:
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    font_name: str | None = None
    font_size_pt: float | None = None
    color_hex: str | None = None


@dataclass
class ParagraphInfo:
    index: int
    text: str
    runs: list[RunInfo] = field(default_factory=list)
    style_name: str | None = None
    alignment: str | None = None
    has_variables: bool = False


@dataclass
class TableCellInfo:
    row: int
    col: int
    paragraphs: list[ParagraphInfo] = field(default_factory=list)


@dataclass
class TableInfo:
    index: int
    rows: int
    cols: int
    cells: list[list[TableCellInfo]] = field(default_factory=list)


@dataclass
class BlockInfo:
    block_type: BlockType
    paragraph: ParagraphInfo | None = None
    table: TableInfo | None = None


class DocxHtmlPreview:
    """从本地 .docx 路径生成可嵌入 QWebEngineView / QTextBrowser 的 HTML。"""

    def load(self, path: Path) -> Document:
        return Document(str(path))

    def extract_variables(self, doc: Document) -> list[str]:
        """提取 ``{{ var }}`` 形式的模板变量名（与 py-tplx ``DocxConverter.extract_variables`` 一致）。"""
        all_text: list[str] = []
        for para in doc.paragraphs:
            all_text.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        all_text.append(para.text)
        full_text = "\n".join(all_text)
        variables: set[str] = set()
        for match in re.finditer(r"\{\{\s*(\w+)\s*\}\}", full_text):
            variables.add(match.group(1))
        return sorted(variables)

    def extract_structure(self, doc: Document) -> list[BlockInfo]:
        blocks: list[BlockInfo] = []
        para_idx = 0
        table_idx = 0
        body = doc.element.body
        for child in body:
            tag = child.tag.split("}")[-1] if "}" in child.tag else child.tag
            if tag == "p":
                para = Paragraph(child, doc)
                info = self._extract_para(para, para_idx)
                blocks.append(BlockInfo(block_type=BlockType.PARAGRAPH, paragraph=info))
                para_idx += 1
            elif tag == "tbl":
                tbl = Table(child, doc)
                info = self._extract_table(tbl, table_idx)
                blocks.append(BlockInfo(block_type=BlockType.TABLE, table=info))
                table_idx += 1
        return blocks

    def to_html(self, doc: Document) -> str:
        """
        使用 python-docx 结构遍历生成 HTML（保留作备用；界面预览请用 :meth:`to_preview_html`）。

        与 :meth:`extract_variables` 共用同一 ``Document`` 实例时，可先 ``load`` 再分别调用。
        """
        blocks = self.extract_structure(doc)
        html_parts: list[str] = [self._html_head()]
        for block in blocks:
            if block.block_type == BlockType.PARAGRAPH and block.paragraph is not None:
                html_parts.append(self._para_to_html(block.paragraph))
            elif block.block_type == BlockType.TABLE and block.table is not None:
                html_parts.append(self._table_to_html(block.table))
        html_parts.append("</div></body></html>")
        return "\n".join(html_parts)

    def to_preview_html(self, path: Path) -> str:
        """
        使用 Mammoth 将 ``.docx`` 转为 HTML，供嵌入 ``QWebEngineView`` / ``QTextBrowser`` 预览。

        Mammoth 基于文档 OOXML 生成更接近 Word 排版习惯的 HTML；模板占位符高亮在转换结果上后处理。
        """
        with Path(path).open("rb") as docx_file:
            result = mammoth.convert_to_html(docx_file)
        for msg in result.messages:
            logger.debug("mammoth: {}", msg)
        inner = result.value or ""
        inner = self._highlight_vars(inner)
        print(inner)
        return self._html_head() + inner + "</div></body></html>"

    def to_html_file(self, path: Path) -> str:
        """自路径加载 ``.docx`` 并生成预览 HTML（与 :meth:`to_preview_html` 相同）。"""
        return self.to_preview_html(path)

    def _extract_para(self, para: Paragraph, index: int) -> ParagraphInfo:
        runs = []
        for run in para.runs:
            font = run.font
            color_hex = None
            if font.color and font.color.rgb:
                color_hex = str(font.color.rgb)
            runs.append(
                RunInfo(
                    text=run.text,
                    bold=bool(run.bold),
                    italic=bool(run.italic),
                    underline=bool(run.underline),
                    font_name=font.name,
                    font_size_pt=font.size.pt if font.size else None,
                    color_hex=color_hex,
                )
            )
        text = para.text
        alignment = None
        if para.alignment is not None:
            align_map = {0: "left", 1: "center", 2: "right", 3: "justify"}
            alignment = align_map.get(int(para.alignment), "left")
        return ParagraphInfo(
            index=index,
            text=text,
            runs=runs,
            style_name=para.style.name if para.style else None,
            alignment=alignment,
            has_variables=bool(_VAR_RE.search(text)),
        )

    def _extract_table(self, table: Table, index: int) -> TableInfo:
        rows = len(table.rows)
        cols = len(table.columns) if table.columns else 0
        cells: list[list[TableCellInfo]] = []
        for r, row in enumerate(table.rows):
            row_cells: list[TableCellInfo] = []
            for c, cell in enumerate(row.cells):
                paras = [self._extract_para(para, p) for p, para in enumerate(cell.paragraphs)]
                row_cells.append(TableCellInfo(row=r, col=c, paragraphs=paras))
            cells.append(row_cells)
        return TableInfo(index=index, rows=rows, cols=cols, cells=cells)

    def _html_head(self) -> str:
        return """<!DOCTYPE html>
<html><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
    background-color: #E0E0E0;
    margin: 0;
    padding: 20px 0;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
}
img { max-width: 100%; height: auto; }
.page {
    max-width: 720px;
    margin: 0 auto;
    background: #FFFFFF;
    padding: 60px 72px;
    min-height: 900px;
    box-shadow: 0 1px 4px rgba(0,0,0,0.15);
    font-family: "Times New Roman", "SimSun", "宋体", "Source Han Serif SC", serif;
    font-size: 14px;
    color: #000000;
    line-height: 1.8;
}
h1 { font-size: 22px; font-weight: bold; text-align: center; margin: 16px 0 12px; font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif; }
h2 { font-size: 18px; font-weight: bold; margin: 14px 0 8px; font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif; }
h3 { font-size: 16px; font-weight: bold; margin: 10px 0 6px; font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif; }
h4 { font-size: 14px; font-weight: bold; margin: 8px 0 4px; font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif; }
p { margin: 4px 0; }
table { border-collapse: collapse; width: 100%; margin: 10px 0; }
td, th { border: 1px solid #000; padding: 6px 10px; vertical-align: top; font-size: 13px; }
th { background-color: #F0F0F0; font-weight: bold; }
</style></head><body><div class="page">"""

    def _para_to_html(self, para: ParagraphInfo) -> str:
        tag = "p"
        if para.style_name:
            if "Heading 1" in para.style_name or para.style_name == "标题 1":
                tag = "h2"
            elif "Heading 2" in para.style_name or para.style_name == "标题 2":
                tag = "h3"
            elif "Heading 3" in para.style_name or para.style_name == "标题 3":
                tag = "h4"
            elif "Title" in para.style_name or para.style_name == "标题":
                tag = "h1"
        styles = []
        if para.alignment:
            styles.append(f"text-align:{para.alignment}")
        if para.text and para.text[0] in (" ", "\u3000", "\xa0"):
            stripped = para.text.lstrip(" \u3000\xa0")
            n = len(para.text) - len(stripped)
            if n >= 2:
                styles.append(f"text-indent:{n}em")
        style_attr = f' style="{";".join(styles)}"' if styles else ""
        inner = self._runs_to_html(para.runs) if para.runs else _escape(para.text)
        inner = self._highlight_vars(inner)
        if not inner.strip():
            inner = "&nbsp;"
        return f"<{tag}{style_attr}>{inner}</{tag}>"

    def _runs_to_html(self, runs: list[RunInfo]) -> str:
        parts = []
        for run in runs:
            text = _escape(run.text)
            if not text:
                continue
            styles: list[str] = []
            if run.bold:
                styles.append("font-weight:bold;")
            if run.italic:
                styles.append("font-style:italic;")
            if run.underline:
                styles.append("text-decoration:underline;")
            if run.font_name:
                styles.append(f'font-family:"{run.font_name}";')
            if run.font_size_pt:
                styles.append(f"font-size:{run.font_size_pt}pt;")
            if run.color_hex:
                styles.append(f"color:#{run.color_hex};")
            if styles:
                parts.append(f'<span style="{"".join(styles)}">{text}</span>')
            else:
                parts.append(text)
        return "".join(parts)

    def _highlight_vars(self, html: str) -> str:
        def _replace_var(m: re.Match[str]) -> str:
            var_text = m.group(0)
            return (
                '<span style="background-color:#E3F2FD;color:#1565C0;'
                'border-radius:10px;padding:1px 6px;'
                'font-family:Consolas,monospace;font-size:12px;">'
                f"{var_text}</span>"
            )

        return _VAR_RE.sub(_replace_var, html)

    def _table_to_html(self, table: TableInfo) -> str:
        html = "<table>"
        for r, row_cells in enumerate(table.cells):
            html += "<tr>"
            for _, cell in enumerate(row_cells):
                cell_html = "".join(self._para_to_html(p) for p in cell.paragraphs)
                tag = "th" if r == 0 else "td"
                html += f"<{tag}>{cell_html}</{tag}>"
            html += "</tr>"
        html += "</table>"
        return html


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# 与 py-tplx ``DocxConverter`` 预览侧类名对齐（无 in-place 编辑 API）。
DocxConverter = DocxHtmlPreview

__all__ = ["DocxConverter", "DocxHtmlPreview"]
