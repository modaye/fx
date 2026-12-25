"""
树右键：把奥维地图对象（``.ovkml`` / ``.kml`` / ``.ovobj``）转换成 DXF。

## 为什么放在文档动作里

和「转换为 PDF」同一层：都属于「选中一个源文件，产出另一种格式写回同目录」。
解析与坐标换算全在 :mod:`fx.features.map.infrastructure.ovital.dxf_export`，这里只负责
取字节、选文件名、写回工作区、通报结果。

## 为什么不要求页签先打开

用户可能直接在文件树上右键转换，不一定预览过。因此这里自己读节点字节、
自己解析，不依赖已打开的 :class:`~fx.features.map.infrastructure.ovital.model.MapDocument`。
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from fx.domain.windows_filename import sanitize_windows_filename
from fx.features.map.infrastructure.ovital import OVITAL_SUFFIX_SET, read_ovital_bytes
from fx.features.map.infrastructure.ovital.dxf_export import export_document_to_dxf
from fx.core.vfs.service import ROOT_NODE_ID
from fx.ui.action_registry import ActionContext, ActionProvider
from fx.ui.dialogs.output_filename_dialog import OutputFilenameDialog
from fx.ui.document_actions.common import (
    accepted_disk_name,
    emit_status,
    notify_vfs_file_created,
)
from fx.ui.icons import Icons
from fx.ui.user_preferences import read_file_conflict_strategy

__all__ = ["ExportOvitalDxfProvider", "default_dxf_output_name"]


def default_dxf_output_name(source_filename: str) -> str:
    """由源文件名推导 DXF 名称：``阿坝施工7标.ovkml`` → ``阿坝施工7标.dxf``。"""
    stem = sanitize_windows_filename(Path(source_filename).stem, fallback="未命名")
    return f"{stem}.dxf"


class ExportOvitalDxfProvider(ActionProvider):
    """
    单选奥维地图：转换为 DXF（高斯-克吕格米制坐标，线/点/标注分层）。

    转换是纯计算，规模在十万顶点以内通常不到一秒，因此同步执行，
    与大文件 PDF 转换的后台任务不同。
    """

    @property
    def priority(self) -> int:
        # 与「转换为PDF」同级：都是格式转换类动作，排在基本操作之后。
        return 60

    def applies_to(self, ctx: ActionContext) -> bool:
        if len(ctx.selected_nodes) != 1:
            return False
        node = ctx.selected_nodes[0]
        if not node.is_file:
            return False
        return Path(node.name).suffix.lower() in OVITAL_SUFFIX_SET

    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        act = QAction("转换为DXF", ctx.host)
        act.setIcon(Icons.data_file())
        act.setStatusTip("转换为 CAD 可编辑的 DXF：高斯-克吕格米制坐标，线路/塔位/标注分层")
        act.triggered.connect(lambda: self._run(ctx))  # type: ignore[arg-type]
        menu.addAction(act)

    def _run(self, ctx: ActionContext) -> None:
        node = ctx.selected_nodes[0]
        parent_id = node.parent_id if node.parent_id is not None else ROOT_NODE_ID
        parent_node = ctx.vfs.get(parent_id)
        folder_label = parent_node.name if parent_node is not None else ""
        if parent_id == ROOT_NODE_ID:
            folder_label = "工作空间"

        dlg = OutputFilenameDialog(
            ctx.host,
            folder_display_name=folder_label,
            default_filename=default_dxf_output_name(node.name),
            suffix=".dxf",
            title="转换为DXF",
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        out_name = accepted_disk_name(dlg.normalized_filename(), fallback="未命名.dxf")
        if not out_name:
            return

        try:
            document = read_ovital_bytes(ctx.vfs.read_file_bytes(node.id), filename=node.name)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "转换失败", f"无法读取地图：{exc}")
            return

        work_dir = Path(tempfile.mkdtemp(prefix="fx_dxf_"))
        target = work_dir / out_name
        try:
            result = export_document_to_dxf(document, target)
            data = target.read_bytes()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(ctx.host, "转换失败", f"生成 DXF 失败：{exc}")
            return
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

        try:
            dto = ctx.vfs.write_file_resolving_name_conflict(
                parent_id,
                out_name,
                data,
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
        QMessageBox.information(ctx.host, "完成", f"已生成：{out_name}\n\n{result.summary()}")
        emit_status(ctx.host, f"已转换为 DXF：{out_name}")
