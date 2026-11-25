"""全局「数据表有效期行底色」设置对话框。"""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QDialog,
    QDialogButtonBox,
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

from fx.ui.user_preferences import (
    read_validity_column_substring,
    read_validity_expired_bg_color,
    read_validity_highlight_enabled,
    read_validity_urgent_bg_color,
    read_validity_urgent_within_days,
    read_validity_warn_bg_color,
    read_validity_warn_within_days,
    write_validity_column_substring,
    write_validity_expired_bg_color,
    write_validity_highlight_enabled,
    write_validity_urgent_bg_color,
    write_validity_urgent_within_days,
    write_validity_warn_bg_color,
    write_validity_warn_within_days,
)


class ValidityPeriodSettingsDialog(QDialog):
    """
    配置数据源中「终止日期」类列的整行底色规则。

    列名包含所设子串（如默认「终止日期」）的列用于解析日期；已过期、临近两档阈值可分别配色。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("数据表有效期行底色")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        hint = QLabel(
            "当列名中包含下方「标识子串」时，该列视为终止日期；"
            "按与「今天」相差的整天数为每行着色（已打开的数据表在保存设置后会刷新）。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self._enabled = QCheckBox("启用整行有效期底色")
        self._enabled.setChecked(read_validity_highlight_enabled())
        root.addWidget(self._enabled)

        form = QFormLayout()
        self._substring = QLineEdit()
        self._substring.setPlaceholderText("例如：终止日期")
        self._substring.setText(read_validity_column_substring())
        form.addRow("有效期标识字符（列名包含即视为终止日期列）", self._substring)

        self._urgent_days = QSpinBox()
        self._urgent_days.setRange(0, 365)
        self._urgent_days.setSuffix(" 天内")
        self._urgent_days.setValue(read_validity_urgent_within_days())
        form.addRow("紧迫档：距终止日剩余 ≤", self._urgent_days)

        self._warn_days = QSpinBox()
        self._warn_days.setRange(0, 3660)
        self._warn_days.setSuffix(" 天内")
        self._warn_days.setValue(read_validity_warn_within_days())
        form.addRow("提醒档：距终止日剩余 ≤（须 ≥ 紧迫档）", self._warn_days)

        root.addLayout(form)

        self._row_colors = [
            QColor(read_validity_expired_bg_color()),
            QColor(read_validity_urgent_bg_color()),
            QColor(read_validity_warn_bg_color()),
        ]
        self._sw_labels: list[QLabel] = []
        titles = ("已过期行背景", "紧迫档行背景", "提醒档行背景")
        for i, title in enumerate(titles):
            row = QHBoxLayout()
            row.addWidget(QLabel(title))
            sw = QLabel()
            sw.setFixedSize(48, 22)
            sw.setStyleSheet(
                f"background-color: {self._row_colors[i].name(QColor.NameFormat.HexRgb)};"
                " border: 1px solid #BDBDBD;",
            )
            btn = QPushButton("选择颜色…")

            def pick(ii: int = i) -> None:
                c = QColorDialog.getColor(self._row_colors[ii], self, titles[ii])
                if c.isValid():
                    self._row_colors[ii] = c
                    self._sw_labels[ii].setStyleSheet(
                        f"background-color: {c.name(QColor.NameFormat.HexRgb)};"
                        " border: 1px solid #BDBDBD;",
                    )

            btn.clicked.connect(pick)
            row.addWidget(sw)
            row.addWidget(btn)
            row.addStretch()
            self._sw_labels.append(sw)
            root.addLayout(row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _accept(self) -> None:
        u = int(self._urgent_days.value())
        w = int(self._warn_days.value())
        if w < u:
            QMessageBox.warning(self, "无效设置", "「提醒档」天数须大于或等于「紧迫档」天数。")
            return
        write_validity_highlight_enabled(self._enabled.isChecked())
        write_validity_column_substring(self._substring.text())
        write_validity_urgent_within_days(u)
        write_validity_warn_within_days(w)
        write_validity_expired_bg_color(self._row_colors[0])
        write_validity_urgent_bg_color(self._row_colors[1])
        write_validity_warn_bg_color(self._row_colors[2])
        self.accept()


__all__ = ["ValidityPeriodSettingsDialog"]
