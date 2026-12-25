"""跨越封网命名规则与绘制参数设置。"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs, normalize_prefs
from fx.features.crossing_net.infrastructure.batch_spans import create_span_folders_from_table, rename_span
from fx.features.crossing_net.presentation.prefs import read_crossing_net_prefs, write_crossing_net_prefs
from fx.features.crossing_net.presentation.span_rename_dialog import CrossingNetSpanRenameDialog

if TYPE_CHECKING:
    from fx.core.vfs.service import VirtualFsService


class CrossingNetSettingsDialog(QDialog):
    """配置场景文件夹名、初始/结果目录、点位表与曲线采样等。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        vfs: VirtualFsService | None = None,
        on_structure_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._on_structure_changed = on_structure_changed
        self.setWindowTitle("跨越封网设置")
        self.setMinimumWidth(480)

        prefs = read_crossing_net_prefs()
        root = QVBoxLayout(self)
        hint = QLabel(
            "命中「场景根 / 档号 / 初始|结果」路径时，DWG 页签才会显示跨越封网工具。"
            "文件夹名称可改；已有目录不会自动重命名。"
            "「总平面图」等其它场景请到「设置 → 场景规则设置」修改文件夹名。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        self._scene = QLineEdit(prefs.scene_folder_name)
        self._source = QLineEdit(prefs.source_folder_name)
        self._result = QLineEdit(prefs.result_folder_name)
        self._sheet = QLineEdit(prefs.workbook_sheet_name)
        self._span_header = QLineEdit(prefs.span_column_header)
        self._data_folder = QLineEdit(prefs.data_folder_name)
        self._dwg_template = QLineEdit(prefs.result_dwg_name_template)
        self._docx_name = QLineEdit(prefs.result_docx_name)
        self._samples = QSpinBox()
        self._samples.setRange(3, 200)
        self._samples.setValue(prefs.curve_sample_count)
        self._controls = QSpinBox()
        self._controls.setRange(0, 5)
        self._controls.setValue(prefs.max_control_points)
        self._paper_mm = QDoubleSpinBox()
        self._paper_mm.setRange(0.5, 20.0)
        self._paper_mm.setDecimals(2)
        self._paper_mm.setValue(prefs.target_paper_text_mm)
        self._plot_scale = QDoubleSpinBox()
        self._plot_scale.setRange(1.0, 1e6)
        self._plot_scale.setDecimals(2)
        self._plot_scale.setValue(prefs.reference_plot_scale)
        self._hanger_spacing = QDoubleSpinBox()
        self._hanger_spacing.setRange(0.1, 1e6)
        self._hanger_spacing.setDecimals(3)
        self._hanger_spacing.setValue(prefs.hanger_spacing)
        self._hanger_drop = QDoubleSpinBox()
        self._hanger_drop.setRange(0.1, 1e6)
        self._hanger_drop.setDecimals(3)
        self._hanger_drop.setValue(prefs.hanger_drop)
        self._bearing_sag = QDoubleSpinBox()
        self._bearing_sag.setRange(0.0, 1e6)
        self._bearing_sag.setDecimals(3)
        self._bearing_sag.setValue(prefs.bearing_sag)
        self._bearing_sag.setToolTip("0 表示按档距的 5%。表里有「弧垂」列时优先用表中的值。")
        self._plan_offset = QDoubleSpinBox()
        self._plan_offset.setRange(0.05, 2.0)
        self._plan_offset.setDecimals(2)
        self._plan_offset.setSingleStep(0.05)
        self._plan_offset.setValue(prefs.plan_offset_ratio)
        self._draw_hangers = QCheckBox("绘制吊索")
        self._draw_hangers.setChecked(prefs.draw_hangers)
        self._draw_clearance = QCheckBox("标注控制点间隙 H=")
        self._draw_clearance.setChecked(prefs.draw_clearance_labels)
        self._draw_tower_dim = QCheckBox("绘图时标注塔距")
        self._draw_tower_dim.setChecked(prefs.draw_tower_distance)
        self._draw_ropes = QCheckBox("标注索力文字（导引绳/牵引绳/导线）")
        self._draw_ropes.setChecked(prefs.draw_rope_labels)
        self._draw_symbols = QCheckBox("绘制滑车/钢丝套简化符号")
        self._draw_symbols.setChecked(prefs.draw_support_symbols)
        self._draw_plan = QCheckBox("绘制平面投影示意（左右网交叉）")
        self._draw_plan.setChecked(prefs.draw_plan_projection)
        self._confirm = QCheckBox("覆盖已有点位前确认")
        self._confirm.setChecked(prefs.confirm_overwrite_point)

        form.addRow("场景文件夹名", self._scene)
        form.addRow("初始目录名", self._source)
        form.addRow("结果目录名", self._result)
        form.addRow("数据文件夹名", self._data_folder)
        form.addRow("点位工作表名", self._sheet)
        form.addRow("档号列表头", self._span_header)
        form.addRow("结果 DWG 文件名模板", self._dwg_template)
        form.addRow("结果 Word 文件名", self._docx_name)
        form.addRow("承载索采样点数", self._samples)
        form.addRow("控制点上限 (A–E)", self._controls)
        form.addRow("目标纸面字高 (mm)", self._paper_mm)
        form.addRow("参考打印比例", self._plot_scale)
        form.addRow("吊索间距（图面单位）", self._hanger_spacing)
        form.addRow("无网锚时下挂长度", self._hanger_drop)
        form.addRow("承载索弧垂（图面单位，0=自动）", self._bearing_sag)
        form.addRow("投影下移比例（相对档距）", self._plan_offset)
        form.addRow("", self._draw_hangers)
        form.addRow("", self._draw_clearance)
        form.addRow("", self._draw_tower_dim)
        form.addRow("", self._draw_ropes)
        form.addRow("", self._draw_symbols)
        form.addRow("", self._draw_plan)
        form.addRow("", self._confirm)
        root.addLayout(form)

        if vfs is not None:
            root.addWidget(self._build_batch_row())

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addLayout(self._button_row(buttons))

    def _build_batch_row(self) -> QWidget:
        """按表建档 / 档号重命名（需已打开工作区）。"""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 8, 0, 0)
        batch_btn = QPushButton("按表批量建档…")
        batch_btn.setToolTip("读取点位表档号列，在场景根下创建「档号/初始/结果」")
        batch_btn.clicked.connect(self._on_batch_create)
        rename_btn = QPushButton("档号重命名联动…")
        rename_btn.setToolTip("同时改文件夹名与数据表档号列")
        rename_btn.clicked.connect(self._on_rename_span)
        layout.addWidget(batch_btn)
        layout.addWidget(rename_btn)
        layout.addStretch(1)
        return row

    def _button_row(self, buttons: QDialogButtonBox) -> QHBoxLayout:
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(buttons)
        return row

    def _current_prefs(self) -> CrossingNetPrefs:
        return normalize_prefs(
            CrossingNetPrefs(
                scene_folder_name=self._scene.text().strip(),
                source_folder_name=self._source.text().strip(),
                result_folder_name=self._result.text().strip(),
                data_folder_name=self._data_folder.text().strip(),
                workbook_sheet_name=self._sheet.text().strip(),
                span_column_header=self._span_header.text().strip(),
                result_dwg_name_template=self._dwg_template.text().strip(),
                result_docx_name=self._docx_name.text().strip(),
                curve_sample_count=self._samples.value(),
                max_control_points=self._controls.value(),
                target_paper_text_mm=self._paper_mm.value(),
                reference_plot_scale=self._plot_scale.value(),
                hanger_spacing=self._hanger_spacing.value(),
                hanger_drop=self._hanger_drop.value(),
                bearing_sag=self._bearing_sag.value(),
                plan_offset_ratio=self._plan_offset.value(),
                draw_hangers=self._draw_hangers.isChecked(),
                draw_clearance_labels=self._draw_clearance.isChecked(),
                draw_tower_distance=self._draw_tower_dim.isChecked(),
                draw_rope_labels=self._draw_ropes.isChecked(),
                draw_support_symbols=self._draw_symbols.isChecked(),
                draw_plan_projection=self._draw_plan.isChecked(),
                confirm_overwrite_point=self._confirm.isChecked(),
            )
        )

    def _on_batch_create(self) -> None:
        if self._vfs is None:
            return
        prefs = self._current_prefs()
        try:
            result = create_span_folders_from_table(self._vfs, prefs)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "批量建档失败", str(exc))
            return
        QMessageBox.information(
            self,
            "批量建档完成",
            f"新建 {len(result.created_spans)} 档，已存在跳过 {len(result.skipped_spans)} 档。",
        )
        self._notify_structure_changed()

    def _on_rename_span(self) -> None:
        if self._vfs is None:
            return
        dialog = CrossingNetSpanRenameDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        prefs = self._current_prefs()
        try:
            result = rename_span(
                self._vfs,
                prefs,
                old_name=dialog.old_name(),
                new_name=dialog.new_name(),
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "重命名失败", str(exc))
            return
        QMessageBox.information(
            self,
            "档号已联动",
            f"{result.old_name} → {result.new_name}\n"
            f"文件夹：{'已改' if result.folder_renamed else '无'}\n"
            f"数据表：{'已改' if result.table_updated else '无'}",
        )
        self._notify_structure_changed()

    def _notify_structure_changed(self) -> None:
        """建档/改名后立即刷新目录树（不必等点确定）。"""
        if self._on_structure_changed is not None:
            self._on_structure_changed()

    def _on_accept(self) -> None:
        write_crossing_net_prefs(self._current_prefs())
        self.accept()


__all__ = ["CrossingNetSettingsDialog"]
