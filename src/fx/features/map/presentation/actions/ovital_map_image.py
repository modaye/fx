"""树右键：打开这份地图的出图页。

用户在文件树上右键一份 ``.ovkml`` / ``.kml`` / ``.ovobj``，打开地图页和出图页。
范围取整份地图。图例、参数和保存都在出图页完成，不再另弹设置窗。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu

from fx.features.map.application.api import ImageFormat
from fx.features.map.application.api import OVITAL_SUFFIX_SET
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.icons import Icons
from fx.features.map.presentation.workers.map_export_worker import default_export_output_name

__all__ = ["ExportMapImageProvider", "default_output_name"]


def default_output_name(source_filename: str, image_format: ImageFormat = ImageFormat.PNG) -> str:
    """导出图默认文件名。转发 worker 模块的实现，保持两处一致。"""
    return default_export_output_name(source_filename, image_format)


class ExportMapImageProvider(ActionProvider):
    """单选奥维地图：打开出图页，按整图范围生成环境图。"""

    @property
    def priority(self) -> int:
        # 与「转换为DXF」同级：都是格式转换类动作。
        return 59

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        node = ctx.selected_nodes[0]
        if not node.is_file:
            return False
        return any(node.name.lower().endswith(suffix) for suffix in OVITAL_SUFFIX_SET)

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("导出地图环境图", ctx.host)
        act.setIcon(Icons.data_file())
        act.setStatusTip("打开出图页：线路与塔位 + 周边河流、高速、乡村道路与村庄名称")
        act.triggered.connect(lambda: self._run(ctx))  # type: ignore[arg-type]
        menu.addAction(act)

    def _run(self, ctx: ActionContext) -> None:
        node = ctx.selected_nodes[0]
        docs = getattr(ctx.host, "document_area", None)
        if docs is None:
            return
        docs.open_map_export_tab(node.id, None)
