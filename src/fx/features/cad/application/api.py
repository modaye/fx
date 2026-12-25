"""CAD Application API。

其他 Feature 通过这里加载图纸，不直接导入 CAD 基础设施。
"""

from fx.features.cad.infrastructure.service import CadDocumentLoader

__all__ = ["CadDocumentLoader"]
