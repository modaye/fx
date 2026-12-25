"""图例编辑对话框。

图层表和图幅上的施工图例都改同一份会话，对话框也只保留这一套，
避免两处各做一遍取名、选类型和换图标。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
)

from fx.features.map.presentation.drawing import (
    DEFAULT_LINE_WIDTH,
    LegendCell,
    new_custom_legend_cell,
)
from fx.features.map.presentation.export_prefs import copy_legend_icon

__all__ = ["AddLegendCellDialog", "LegendSymbolDialog"]


class AddLegendCellDialog(QDialog):
    """新增一格图例：设施、地名或线条。"""

    def __init__(self, parent: QWidget, existing: list[LegendCell]) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加图例项")
        self.setMinimumWidth(360)
        self._existing = existing
        self._cell: LegendCell | None = None
        form = QFormLayout(self)
        tip = QLabel("新增的设施格可从图例拖到图上；线条格只改样式，不改线路位置。", self)
        tip.setWordWrap(True)
        tip.setProperty("secondary", True)
        form.addRow(tip)
        self._role = QComboBox(self)
        self._role.addItem("设施（可拖到图上）", "marker")
        self._role.addItem("地名符号", "place")
        self._role.addItem("线条样式", "line")
        form.addRow("类型", self._role)
        self._name = QLineEdit(self)
        self._name.setPlaceholderText("显示名称")
        form.addRow("名称", self._name)
        self._color = QColor("#2f6f4e")
        self._swatch = QPushButton(self)
        self._swatch.clicked.connect(self._pick_color)
        self._apply_swatch()
        form.addRow("颜色", self._swatch)
        self._width = QDoubleSpinBox(self)
        self._width.setRange(0.6, 24.0)
        self._width.setSingleStep(0.2)
        self._width.setDecimals(1)
        self._width.setValue(DEFAULT_LINE_WIDTH)
        form.addRow("线宽（仅线条）", self._width)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def cell(self) -> LegendCell | None:
        """确认后的新格子。"""
        return self._cell

    def _accept(self) -> None:
        role = str(self._role.currentData() or "marker")
        label = self._name.text().strip()
        if not label:
            QMessageBox.warning(self, "名称不能为空", "请填写图例显示名称。")
            return
        self._cell = new_custom_legend_cell(
            role,
            label,
            color=self._color.name(),
            width=float(self._width.value()),
            existing=self._existing,
        )
        self.accept()

    def _pick_color(self) -> None:
        picked = QColorDialog.getColor(self._color, self, "选择颜色")
        if picked.isValid():
            self._color = picked
            self._apply_swatch()

    def _apply_swatch(self) -> None:
        pixmap = QPixmap(48, 18)
        pixmap.fill(self._color)
        self._swatch.setIcon(QIcon(pixmap))
        self._swatch.setText(self._color.name())


class LegendSymbolDialog(QDialog):
    """改非线条图例的名称，并用按钮选择自定义图标。"""

    def __init__(
        self,
        parent: QWidget,
        cell: LegendCell,
        label: str,
        icon_path: str,
        size_px: int = 22,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑图例")
        self.setMinimumWidth(360)
        self._cell = cell
        self._icon_path = icon_path
        form = QFormLayout(self)
        tip = QLabel("改图例上的显示名称，并可为这一项选择一张图片作为图标。", self)
        tip.setWordWrap(True)
        tip.setProperty("secondary", True)
        form.addRow(tip)
        self._name = QLineEdit(self)
        self._name.setText(label)
        self._name.setPlaceholderText(cell.label)
        form.addRow("名称", self._name)
        icon_row = QHBoxLayout()
        self._preview = QLabel(self)
        self._preview.setFixedSize(48, 48)
        self._preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview.setFrameShape(QLabel.Shape.Box)
        self._choose = QPushButton("选择图标…", self)
        self._choose.clicked.connect(self._pick_icon)
        self._reset = QPushButton("恢复默认图标", self)
        self._reset.clicked.connect(self._clear_icon)
        icon_row.addWidget(self._preview)
        icon_row.addWidget(self._choose)
        icon_row.addWidget(self._reset)
        icon_row.addStretch(1)
        form.addRow("图标", icon_row)
        self._size = QSpinBox(self)
        self._size.setRange(12, 64)
        self._size.setValue(max(12, min(64, int(size_px))))
        self._size.setSuffix(" px")
        form.addRow("图上大小", self._size)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._refresh_preview()

    def values(self) -> tuple[str, str]:
        """确认后的名称和图标路径。空路径表示用内置图形。"""
        label = self._name.text().strip() or self._cell.label
        return label, self._icon_path

    def size_px(self) -> int:
        """确认后的图上边长。"""
        return int(self._size.value())

    def _pick_icon(self) -> None:
        """点按钮后再打开文件选择，避免直接跳进系统对话框。"""
        path, _selected = QFileDialog.getOpenFileName(
            self,
            f"选择「{self._name.text().strip() or self._cell.label}」的图标",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if not path:
            return
        try:
            self._icon_path = copy_legend_icon(Path(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法使用这张图片", str(exc))
            return
        self._refresh_preview()

    def _clear_icon(self) -> None:
        """去掉自定义图片，回到内置符号。"""
        self._icon_path = ""
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        """预览当前图标；没有自定义图时提示仍用内置图形。"""
        self._reset.setEnabled(bool(self._icon_path))
        if self._icon_path:
            pixmap = QPixmap(self._icon_path)
            if not pixmap.isNull():
                self._preview.setPixmap(
                    pixmap.scaled(
                        44,
                        44,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self._preview.setText("")
                return
        self._preview.setPixmap(QPixmap())
        self._preview.setText("内置")
