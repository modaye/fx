"""过渡 Facade：模板库实现已迁到 :mod:`fx.core.workspace.template_library`。

旧调用方仍可从本模块导入。新代码应直接依赖 Core。
"""

from fx.core.workspace.template_library import (
    TEMPLATE_LIBRARY_SNAPSHOT_DIR,
    TemplateLibraryItem,
    TemplateLibraryService,
)

__all__ = [
    "TEMPLATE_LIBRARY_SNAPSHOT_DIR",
    "TemplateLibraryItem",
    "TemplateLibraryService",
]
