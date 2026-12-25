"""改一种线条的颜色和线宽。

地图页图例和出图页图面共用这一只对话框，避免两处各做一套取色和线宽输入。
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from fx.features.map.infrastructure.map_export.sheet_edit import LineStyle

__all__ = ["LineStyleDialog"]


class LineStyleDialog(QDialog):
    """改一种线条的颜色和宽度。不改线的位置。"""

    def __init__(
        self,
        parent: QWidget,
        style: LineStyle,
        *,
        show_length: bool | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("线条样式")
        self._color = QColor(style.color)
        form = QFormLayout(self)
        form.addRow("类型", QLabel(style.label, self))
        self._swatch = QPushButton(self)
        self._swatch.clicked.connect(self._pick_color)
        self._apply_swatch()
        form.addRow("颜色", self._swatch)
        self._width = QDoubleSpinBox(self)
        self._width.setRange(0.6, 24.0)
        self._width.setSingleStep(0.2)
        self._width.setDecimals(1)
        self._width.setValue(style.width)
        form.addRow("线宽", self._width)
        self._show_length: QCheckBox | None = None
        if show_length is not None:
            self._show_length = QCheckBox("显示长度标注", self)
            self._show_length.setChecked(show_length)
            form.addRow("", self._show_length)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> tuple[str, float]:
        """用户确认后的颜色和线宽。"""
        return self._color.name(), float(self._width.value())

    def show_length(self) -> bool | None:
        """手绘线是否显示长度。图例线条没有这项时返回 ``None``。"""
        if self._show_length is None:
            return None
        return self._show_length.isChecked()

    def _pick_color(self) -> None:
        """弹出取色器。取消时保留原来的颜色。"""
        picked = QColorDialog.getColor(self._color, self, "选择颜色")
        if picked.isValid():
            self._color = picked
            self._apply_swatch()

    def _apply_swatch(self) -> None:
        """把当前颜色画到按钮上。"""
        pixmap = QPixmap(48, 18)
        pixmap.fill(self._color)
        self._swatch.setIcon(QIcon(pixmap))
        self._swatch.setText(self._color.name())
