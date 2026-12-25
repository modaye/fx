"""目录浏览 Tab、特殊文件预览与注册表入口。"""

from __future__ import annotations

from loguru import logger

from fx.features.cad.application.api import CAD_MIME_TYPES, CAD_SUFFIX_SET
from fx.features.cad.application.api import is_available as cad_available
from fx.core.document.image.codec import DEFAULT_IMAGE_CATALOG
from fx.features.map.application.api import OVITAL_MIME_TYPES, OVITAL_SUFFIX_SET
from fx.ui.tabs.docx_preview_tab import DocxPreviewTab
from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab
from fx.ui.tabs.folder_browse_tab import FolderBrowseTab
from fx.ui.tabs.image_preview_tab import ImagePreviewTab
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.ui.tabs.generation_task_center_tab import GenerationTaskCenterTab
from fx.ui.tabs.pdf_preview_tab import PdfPreviewTab
from fx.ui.tabs.spreadsheet_tab import SpreadsheetTab
from fx.ui.tabs.workspace_filter_tab import WorkspaceFilterTab
from fx.ui.tabs.tab_registry import (
    SpecialTabProvider,
    SpecialTabRegistry,
    TabOpenContext,
    build_mime_extension_predicate,
)


class PdfPreviewTabProvider(SpecialTabProvider):
    """内置 PDF 预览（QtPdf，对齐 py-tplx ``PdfPreviewTab`` 工具条）。"""

    @property
    def priority(self) -> int:
        return 100

    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(
            frozenset({".pdf"}),
            frozenset({"application/pdf"}),
        )

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> PdfPreviewTab:
        return PdfPreviewTab(ctx.node_id, ctx.vfs, ctx.host)


class DocxPreviewTabProvider(SpecialTabProvider):
    """内置 Word 预览（``QWebView`` + ``docx-preview``）。"""

    @property
    def priority(self) -> int:
        return 90

    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(
            frozenset({".docx"}),
            frozenset(
                {
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                }
            ),
        )

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> DocxPreviewTab:
        return DocxPreviewTab(ctx.node_id, ctx.vfs, ctx.host)


class SpreadsheetTabProvider(SpecialTabProvider):
    """内置表格编辑（pandas）：CSV / Parquet / JSON / Excel 工作簿文件节点。"""

    @property
    def priority(self) -> int:
        return 85
    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(
            frozenset({".csv", ".parquet", ".json", ".xlsx", ".xlsm"}),
            frozenset(
                {
                    "text/csv",
                    "application/json",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "application/vnd.ms-excel.sheet.macroEnabled.12",
                    "application/vnd.apache.parquet",
                }
            ),
        )

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> SpreadsheetTab:
        return SpreadsheetTab(ctx.node_id, ctx.vfs, ctx.host)


class DwgPreviewTabProvider(SpecialTabProvider):
    """
    内置 DWG/DXF 预览与编辑（cad-editor 画布 + 浮动命令面板）。

    依赖 ``cadcore``（Rust 扩展）。能力不可用时**不注册本 Provider**，
    让双击图纸回落到系统默认程序，而不是打开一个空白页签。
    """

    @property
    def priority(self) -> int:
        return 88

    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(
            frozenset(CAD_SUFFIX_SET),
            CAD_MIME_TYPES,
        )

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> DwgPreviewTab:
        return DwgPreviewTab(ctx.node_id, ctx.vfs, ctx.host)


class OvitalMapPreviewTabProvider(SpecialTabProvider):
    """
    内置奥维地图预览（``.ovkml`` / ``.kml`` / ``.ovobj``）。

    打开方式和 DWG 页签相同：按扩展名或 MIME 命中后创建预览页。
    这一步只显示点、线和闭合环，不写回文件。
    """

    @property
    def priority(self) -> int:
        return 87

    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(OVITAL_SUFFIX_SET, OVITAL_MIME_TYPES)

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> OvitalMapPreviewTab:
        return OvitalMapPreviewTab(ctx.node_id, ctx.vfs, ctx.host)


class ImagePreviewTabProvider(SpecialTabProvider):
    """
    内置图片预览（PNG / JPEG / WebP / BMP / GIF / TIFF / ICO）。

    优先级低于表格和地图：这些类型的后缀互不重叠，双击图片打开预览页，
    而不是交给系统看图程序。
    """

    @property
    def priority(self) -> int:
        return 80

    def __init__(self) -> None:
        self._match = build_mime_extension_predicate(
            DEFAULT_IMAGE_CATALOG.suffixes,
            DEFAULT_IMAGE_CATALOG.mime_types,
        )

    def applies_to(self, ctx: TabOpenContext) -> bool:
        return self._match(ctx)

    def create_tab(self, ctx: TabOpenContext) -> ImagePreviewTab:
        return ImagePreviewTab(ctx.node_id, ctx.vfs, ctx.host)


def build_default_special_tab_registry() -> SpecialTabRegistry:
    """
    默认注册 PDF、Word、CAD、奥维地图、表格与图片预览；可继续 ``register`` 覆盖或扩展。

    CAD 预览仅在 ``cadcore`` 可用时注册——缺少 Rust 扩展时双击图纸应走系统程序，
    而不是打开空白页签。
    """
    reg = SpecialTabRegistry()
    reg.register(PdfPreviewTabProvider())
    reg.register(DocxPreviewTabProvider())
    if cad_available():
        reg.register(DwgPreviewTabProvider())
    else:
        logger.debug("cadcore 不可用，跳过 DWG/DXF 预览页签注册")
    reg.register(OvitalMapPreviewTabProvider())
    reg.register(SpreadsheetTabProvider())
    reg.register(ImagePreviewTabProvider())
    return reg


__all__ = [
    "DocxPreviewTab",
    "DocxPreviewTabProvider",
    "DwgPreviewTab",
    "DwgPreviewTabProvider",
    "FolderBrowseTab",
    "GenerationTaskCenterTab",
    "ImagePreviewTab",
    "ImagePreviewTabProvider",
    "OvitalMapPreviewTab",
    "OvitalMapPreviewTabProvider",
    "PdfPreviewTab",
    "PdfPreviewTabProvider",
    "SpreadsheetTab",
    "SpreadsheetTabProvider",
    "WorkspaceFilterTab",
    "SpecialTabProvider",
    "SpecialTabRegistry",
    "TabOpenContext",
    "build_default_special_tab_registry",
    "build_mime_extension_predicate",
]
