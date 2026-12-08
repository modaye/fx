"""树右键：把奥维地图导出成一张「环境渲染图」。

用户在文件树上右键一份 ``.ovkml`` / ``.kml`` / ``.ovobj``，得到一张图片：
自己的线路与塔位画在正确的卫星影像上，再叠上周边河流、高速、乡村道路与村庄名称。

## 为什么放在文档动作里

和「转换为 DXF」同一层：都是"选中一个源文件，产出另一种格式写回同目录"。
解析、周边要素获取、绘图全在 :mod:`fx.services.map_export` 与
:mod:`fx.services.map_context`，这里只负责交互与写回。

## 为什么用后台线程

一次导出要做三件慢事：Overpass 查周边（几秒到几十秒）、下几十张瓦片、
画一两千万像素的图。任一放主线程都会让窗口假死。
"""

from __future__ import annotations

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from fx.services.map_export import ImageFormat
from fx.services.ovital import OVITAL_SUFFIX_SET
from fx.services.virtual_fs import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.map_export_settings_dialog import MapExportSettingsDialog
from fx.ui.dialogs.output_filename_dialog import OutputFilenameDialog
from fx.ui.document_actions.common import (
    accepted_disk_name,
    emit_status,
    notify_vfs_file_created,
)
from fx.ui.icons import Icons
from fx.ui.user_preferences import read_file_conflict_strategy
from fx.ui.workers.map_export_worker import MapExportWorker, default_export_output_name

__all__ = ["ExportMapImageProvider", "default_output_name"]


def default_output_name(source_filename: str, image_format: ImageFormat = ImageFormat.PNG) -> str:
    """导出图默认文件名。转发 worker 模块的实现，保持两处一致。"""
    return default_export_output_name(source_filename, image_format)


class ExportMapImageProvider(ActionProvider):
    """单选奥维地图：导出带周边环境信息的渲染图。"""

    def __init__(self) -> None:
        # 正在运行的 worker 必须先留住引用：QThread 一旦被 GC，线程会被静默丢弃。
        self._workers: dict[int, MapExportWorker] = {}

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
        act.setStatusTip("导出 PNG/JPEG：线路与塔位 + 周边河流、高速、乡村道路与村庄名称")
        act.triggered.connect(lambda: self._run(ctx))  # type: ignore[arg-type]
        menu.addAction(act)

    def _run(self, ctx: ActionContext) -> None:
        node = ctx.selected_nodes[0]
        parent_id = node.parent_id if node.parent_id is not None else ROOT_NODE_ID
        parent_node = ctx.vfs.get(parent_id)
        folder_label = parent_node.name if parent_node is not None else ""
        if parent_id == ROOT_NODE_ID:
            folder_label = "工作空间"

        settings_dialog = MapExportSettingsDialog(ctx.host, default_title=_default_title(node.name))
        if settings_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        settings = settings_dialog.settings()

        name_dialog = OutputFilenameDialog(
            ctx.host,
            folder_display_name=folder_label,
            default_filename=default_output_name(node.name, settings.image_format),
            suffix=settings_dialog.format_suffix(),
            title="导出地图环境图",
        )
        if name_dialog.exec() != QDialog.DialogCode.Accepted:
            return
        out_name = accepted_disk_name(name_dialog.normalized_filename(), fallback="未命名.png")
        if not out_name:
            return

        worker = MapExportWorker(
            ctx.vfs,
            node.id,
            node.name,
            settings.to_options(),
            fetch_surroundings=settings.fetch_surroundings,
            offline_data=settings.offline_data,
            allow_network=settings.allow_network,
            parent=ctx.host,
        )
        emit_status(ctx.host, "正在导出地图环境图…")

        def on_ok(result, payload) -> None:
            self._write_result(ctx, parent_id, out_name, result, payload)

        def on_failed(message: str) -> None:
            QMessageBox.warning(ctx.host, "导出失败", message)

        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_failed)
        worker.progress.connect(lambda text: emit_status(ctx.host, text))
        self._workers[id(worker)] = worker
        worker.finished.connect(lambda: self._release_worker(worker))
        worker.start()

    def _release_worker(self, worker: MapExportWorker) -> None:
        """线程结束后释放引用并安排删除。"""
        self._workers.pop(id(worker), None)
        worker.deleteLater()

    def _write_result(self, ctx: ActionContext, parent_id: str, out_name: str, result, payload: bytes) -> None:
        """把 worker 产出的字节写回工作区，并通报结果。"""
        try:
            dto = ctx.vfs.write_file_resolving_name_conflict(
                parent_id,
                out_name,
                payload,
                conflict=read_file_conflict_strategy(),
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "写入失败", str(exc))
            return
        if dto is None:
            QMessageBox.information(
                ctx.host,
                "提示",
                "未写入：同名文件已存在，且当前全局设置为「跳过」",
            )
            return

        notify_vfs_file_created(ctx.host, parent_id, dto.id)
        detail = result.summary()
        note = result.context_note()
        if note:
            detail = f"{detail}\n\n周边内容：{note}"
        if result.warnings:
            detail = f"{detail}\n\n提示：{'；'.join(result.warnings)}"
        QMessageBox.information(ctx.host, "完成", f"已生成：{out_name}\n\n{detail}")
        emit_status(ctx.host, f"已导出地图环境图：{out_name}")


def _default_title(source_filename: str) -> str:
    """由文件名给出一个像样的默认标题，省得用户每次手打。"""
    from pathlib import Path

    return Path(source_filename).stem
