"""OCR 模型全局设置：在 oar tiny / small / medium 三款间切换。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from fx.ui.user_preferences import (
    OCR_MODEL_CHOICES,
    read_ocr_model,
    write_ocr_model,
)


class OcrSettingsDialog(QDialog):
    """配置证件扫描 / 信息提取 / 双层 PDF 共用的 OCR 模型。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OCR 模型设置")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)

        hint = QLabel(
            "三款模型均为 oar-ocr-json 常驻进程（PP-OCRv6）。"
            "默认「均衡」兼顾速度与准确率；大批量可改「快速」，需要更高识别率时用「精细」。"
            "更改后下次识别生效；若已在识别中，会先关闭旧模型进程。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        form = QFormLayout()
        self._model = QComboBox()
        for value, label in OCR_MODEL_CHOICES:
            self._model.addItem(label, value)
        current = read_ocr_model()
        index = self._model.findData(current)
        self._model.setCurrentIndex(index if index >= 0 else 0)
        form.addRow("OCR 模型", self._model)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        value = self._model.currentData()
        write_ocr_model(str(value) if value is not None else "")
        self.accept()


__all__ = ["OcrSettingsDialog"]
