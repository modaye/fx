"""默认右键动作注册表：按既定顺序聚合内置与文档类 provider。"""

from __future__ import annotations

from fx.ui.action_registry import ActionRegistry
from fx.ui.actions.create import CopyNodeProvider, NewFileProvider
from fx.ui.actions.delete import DeleteNodeProvider
from fx.ui.actions.file_menu import FileBasicContextMenuProvider
from fx.ui.actions.folder_menu import FolderBasicContextMenuProvider
from fx.ui.actions.python_info import PythonFileActionProvider
from fx.ui.actions.reference_directory import ReferenceDirectoryProvider
from fx.ui.document_actions.folder_export import FolderExportProvider
from fx.features.document_ops.presentation.merge import MergeDocxProvider, MergePdfProvider
from fx.features.document_ops.presentation.multi_file_convert import MultiFileLocalActionsProvider
from fx.features.map.presentation.actions.ovital_dxf import ExportOvitalDxfProvider
from fx.features.map.presentation.actions.ovital_map_image import ExportMapImageProvider
from fx.features.document_ops.presentation.pdf_export import (
    ExportDocxDoubleLayerPdfProvider,
    ExportDocxPdfProvider,
)
from fx.features.document_ops.presentation.word_compare_action import CompareDocxProvider

__all__ = ["build_default_action_registry"]


def build_default_action_registry() -> ActionRegistry:
    reg = ActionRegistry()
    reg.register(FolderExportProvider())
    reg.register(FolderBasicContextMenuProvider())
    reg.register(FileBasicContextMenuProvider())
    reg.register(ReferenceDirectoryProvider())
    reg.register(NewFileProvider())
    reg.register(CopyNodeProvider())
    reg.register(DeleteNodeProvider())
    reg.register(ExportDocxDoubleLayerPdfProvider())
    reg.register(ExportDocxPdfProvider())
    reg.register(ExportOvitalDxfProvider())
    reg.register(ExportMapImageProvider())
    reg.register(CompareDocxProvider())
    reg.register(MergeDocxProvider())
    reg.register(MergePdfProvider())
    reg.register(MultiFileLocalActionsProvider())
    reg.register(PythonFileActionProvider())
    return reg
