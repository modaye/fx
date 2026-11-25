"""导出文件相关偏好（另存为后是否打开资源管理器）。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QVBoxLayout,
    QWidget,
)

from fx.ui.user_preferences import (
    read_cert_result_reveal_in_explorer,
    read_save_as_reveal_in_explorer,
    write_cert_result_reveal_in_explorer,
    write_save_as_reveal_in_explorer,
)


class ExportFileSettingsDialog(QDialog):
    """
    导出文件设置：当前仅包含「另存为到本机」后的本机行为。

    文件名冲突策略与双层 PDF 参数见主菜单「设置」下独立入口。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("导出文件设置")
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)

        misc_box = QGroupBox("本机文件")
        misc_lay = QVBoxLayout(misc_box)
        self._save_as_reveal = QCheckBox("另存为到本机成功后，在文件资源管理器中选中该文件")
        self._save_as_reveal.setChecked(read_save_as_reveal_in_explorer())
        misc_lay.addWidget(self._save_as_reveal)
        self._cert_result_reveal = QCheckBox(
            "检查证件有效期或提取证件信息完成后，在文件资源管理器中选中结果"
        )
        self._cert_result_reveal.setChecked(read_cert_result_reveal_in_explorer())
        misc_lay.addWidget(self._cert_result_reveal)
        root.addWidget(misc_box)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _on_accept(self) -> None:
        write_save_as_reveal_in_explorer(self._save_as_reveal.isChecked())
        write_cert_result_reveal_in_explorer(self._cert_result_reveal.isChecked())
        self.accept()


# 兼容旧导入名
PreferencesDialog = ExportFileSettingsDialog

__all__ = ["ExportFileSettingsDialog", "PreferencesDialog"]
