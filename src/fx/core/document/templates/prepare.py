"""模板 XML 的解析与缓存：一份主模板只整理一次，每行渲染只复制一份文档。

``docxtpl`` 每次渲染都会重新读取 .docx、整理正文与页眉页脚的 XML。批量生成有成千上万行，
所以这里把「整理 + 编译 Jinja 模板」的结果按文件指纹缓存下来（:class:`TemplatePreparer`），
每行 :func:`deepcopy` 一份文档、绑回已编译的 XML 填数。
"""

from __future__ import annotations

import hashlib
import io
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx import Document
from docxtpl import DocxTemplate
from jinja2 import Environment, Template
from jinja2.exceptions import TemplateError
from jinja2.meta import find_undeclared_variables
from loguru import logger

_FOOTNOTE_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
)


@dataclass
class CachedXmlPart:
    """一份已经整理好、只差填入数据的 Word XML。"""

    encoding: str
    patched_xml: str
    adjusted_xml: str
    compiled: Template


@dataclass
class PreparedTemplate:
    """同一份模板在本实例内的解析结果。渲染使用它的副本，不改这里的文档。"""

    mtime_ns: int
    size: int
    ctime_ns: int
    content_sha256: str
    document: Document
    body: CachedXmlPart
    headers: list[CachedXmlPart]
    footers: list[CachedXmlPart]
    footnotes: list[tuple[str, CachedXmlPart]]
    variable_xml: str


def cache_xml_part(patched_xml: str, *, encoding: str = "utf-8") -> CachedXmlPart:
    """把整理后的 XML 编译成可反复填数的模板。换行只为对齐 docxtpl 的错误行号。"""
    adjusted_xml = re.sub(r"<w:p([ >])", r"\n<w:p\1", patched_xml)
    return CachedXmlPart(
        encoding=encoding,
        patched_xml=patched_xml,
        adjusted_xml=adjusted_xml,
        compiled=Template(adjusted_xml),
    )


def render_cached_part(
    tpl: DocxTemplate,
    part: CachedXmlPart,
    target: Any,
    context: dict[str, Any],
    jinja_env: Any,
) -> str:
    """用已编译的 XML 填入这一行的数据。图片和子文档仍写进当前这份文档。"""
    tpl.current_rendering_part = target
    try:
        if jinja_env is not None:
            rendered = jinja_env.from_string(part.adjusted_xml).render(context)
        else:
            rendered = part.compiled.render(context)
    except TemplateError as exc:
        if getattr(exc, "lineno", None) is not None:
            line_number = max(int(exc.lineno) - 4, 0)
            exc.docx_context = map(
                lambda line: re.sub(r"<[^>]+>", "", line),
                part.adjusted_xml.splitlines()[line_number : line_number + 7],
            )
        raise
    rendered = re.sub(r"\n<w:p([ >])", r"<w:p\1", rendered)
    rendered = (
        rendered.replace("{_{", "{{")
        .replace("}_}", "}}")
        .replace("{_%", "{%")
        .replace("%_}", "%}")
    )
    return tpl.resolve_listing(rendered)


def iter_footnote_parts(tpl: DocxTemplate) -> list[tuple[str, Any]]:
    """列出文档里的脚注 XML 部件（``partname`` → 部件），按出现顺序去重。"""
    found: list[tuple[str, Any]] = []
    seen: set[str] = set()
    for section in tpl.docx.sections:
        for package_part in section.part.package.parts:
            if package_part.content_type != _FOOTNOTE_CONTENT_TYPE:
                continue
            name = str(package_part.partname)
            if name in seen:
                continue
            seen.add(name)
            found.append((name, package_part))
    return found


def bind_prepared_template(tpl: DocxTemplate, prepared: PreparedTemplate) -> None:
    """让这一份副本直接填已编译的 XML，不再整理正文、页眉页脚和脚注。"""

    def build_xml(context: dict[str, Any], jinja_env: Any = None) -> str:
        return render_cached_part(tpl, prepared.body, tpl.docx._part, context, jinja_env)

    def build_headers_footers_xml(context: dict[str, Any], uri: str, jinja_env: Any = None):
        cached = prepared.headers if uri == tpl.HEADER_URI else prepared.footers
        live_parts = list(tpl.get_headers_footers(uri))
        if len(live_parts) != len(cached):
            yield from DocxTemplate.build_headers_footers_xml(tpl, context, uri, jinja_env)
            return
        for (rel_key, package_part), cached_part in zip(live_parts, cached, strict=True):
            xml = render_cached_part(tpl, cached_part, package_part, context, jinja_env)
            yield rel_key, xml.encode(cached_part.encoding)

    def render_footnotes(context: dict[str, Any], jinja_env: Any = None) -> None:
        live = dict(iter_footnote_parts(tpl))
        cached_names = [name for name, _part in prepared.footnotes]
        if list(live) != cached_names:
            DocxTemplate.render_footnotes(tpl, context, jinja_env)
            return
        for name, cached_part in prepared.footnotes:
            xml = render_cached_part(tpl, cached_part, live[name], context, jinja_env)
            live[name]._blob = xml.encode("utf-8")

    tpl.build_xml = build_xml
    tpl.build_headers_footers_xml = build_headers_footers_xml
    tpl.render_footnotes = render_footnotes


class TemplatePreparer:
    """按「解析路径 + 文件指纹」缓存已整理的模板；缓存命中时不读磁盘、不重解析 XML。"""

    def __init__(self) -> None:
        self._prepared: dict[str, PreparedTemplate] = {}

    def extract_variables(self, template_path: Path) -> set[str]:
        """
        返回主模板中 docxtpl 仍「未绑定」的占位符名集合（与 ``get_undeclared_template_variables`` 一致）。

        批量生成服务据此判断哪些数据列可能作为子文档 / 图片等需预处理的字段，避免对未在
        模板中出现的列做子文档打开等操作。扫描使用已经整理好的正文和页眉页脚，不再另开一份文档。
        """
        prepared = self.prepare(template_path)
        parsed = Environment().parse(prepared.variable_xml)
        return find_undeclared_variables(parsed)

    def open(self, template_path: Path) -> DocxTemplate:
        """复制已整理的模板。复制失败时退回用文件字节重新解析。"""
        prepared = self.prepare(template_path)
        try:
            cloned = deepcopy(prepared.document)
        except Exception:  # noqa: BLE001
            logger.warning("模板副本复制失败，改为重新解析: {}", template_path)
            return DocxTemplate(io.BytesIO(Path(template_path).read_bytes()))
        tpl = DocxTemplate(io.BytesIO(b""))
        tpl.docx = cloned
        tpl.is_rendered = False
        bind_prepared_template(tpl, prepared)
        return tpl

    def prepare(self, template_path: Path) -> PreparedTemplate:
        """读取模板并整理 XML。时间戳未变时直接复用；内容摘要未变时只更新时间戳。"""
        key, mtime_ns, size, ctime_ns = self._signature(template_path)
        cached = self._prepared.get(key)
        if (
            cached is not None
            and cached.mtime_ns == mtime_ns
            and cached.size == size
            and cached.ctime_ns == ctime_ns
        ):
            return cached
        data = Path(key).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if cached is not None and cached.content_sha256 == digest:
            cached.mtime_ns = mtime_ns
            cached.size = size
            cached.ctime_ns = ctime_ns
            return cached
        prepared = self._prepare_bytes(data, mtime_ns, size, ctime_ns, digest)
        self._prepared[key] = prepared
        return prepared

    @staticmethod
    def _signature(template_path: Path) -> tuple[str, int, int, int]:
        resolved = template_path.resolve()
        stat = resolved.stat()
        return str(resolved), stat.st_mtime_ns, stat.st_size, int(getattr(stat, "st_ctime_ns", 0))

    def _prepare_bytes(
        self,
        data: bytes,
        mtime_ns: int,
        size: int,
        ctime_ns: int,
        digest: str,
    ) -> PreparedTemplate:
        document = Document(io.BytesIO(data))
        probe = DocxTemplate(io.BytesIO(data))
        probe.docx = document
        probe.is_rendered = False
        body = cache_xml_part(probe.patch_xml(probe.get_xml()))
        headers = self._cache_header_footer_parts(probe, probe.HEADER_URI)
        footers = self._cache_header_footer_parts(probe, probe.FOOTER_URI)
        footnotes = [
            (name, cache_xml_part(probe.patch_xml(probe.get_part_xml(package_part))))
            for name, package_part in iter_footnote_parts(probe)
        ]
        variable_xml = "".join(
            [
                body.patched_xml,
                *(part.patched_xml for part in headers),
                *(part.patched_xml for part in footers),
            ]
        )
        return PreparedTemplate(
            mtime_ns=mtime_ns,
            size=size,
            ctime_ns=ctime_ns,
            content_sha256=digest,
            document=document,
            body=body,
            headers=headers,
            footers=footers,
            footnotes=footnotes,
            variable_xml=variable_xml,
        )

    @staticmethod
    def _cache_header_footer_parts(probe: DocxTemplate, uri: str) -> list[CachedXmlPart]:
        cached: list[CachedXmlPart] = []
        for _rel_key, package_part in probe.get_headers_footers(uri):
            xml = probe.get_part_xml(package_part)
            encoding = probe.get_headers_footers_encoding(xml)
            cached.append(cache_xml_part(probe.patch_xml(xml), encoding=encoding))
        return cached


__all__ = [
    "CachedXmlPart",
    "PreparedTemplate",
    "TemplatePreparer",
    "bind_prepared_template",
    "cache_xml_part",
    "iter_footnote_parts",
    "render_cached_part",
]
