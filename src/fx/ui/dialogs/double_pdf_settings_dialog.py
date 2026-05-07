"""转换为双层 PDF 的全局参数设置。"""

from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QSpinBox, QVBoxLayout, QWidget

from fx.ui.user_preferences import read_layer_double_pdf_dpi, write_layer_double_pdf_dpi


class DoublePdfSettingsDialog(QDialog):
    """配置 layer 双层 PDF 转换使用的栅格化 DPI。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("转换为双层 PDF 设置")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        hint = QLabel("DPI 越高，图像层越清晰，文件也越大，转换耗时通常也越长。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self._dpi = QSpinBox()
        self._dpi.setRange(72, 1200)
        self._dpi.setSingleStep(50)
        self._dpi.setSuffix(" DPI")
        self._dpi.setValue(read_layer_double_pdf_dpi())
        form.addRow("分辨率", self._dpi)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        write_layer_double_pdf_dpi(self._dpi.value())
        self.accept()


__all__ = ["DoublePdfSettingsDialog"]
