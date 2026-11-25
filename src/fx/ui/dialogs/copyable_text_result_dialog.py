"""可滚动、可选择、一键复制的文本结果对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class CopyableTextResultDialog(QDialog):
    """
    展示一段结构化纯文本结果：支持鼠标选择、滚动阅读，并提供「复制全部」。

    用于替代挤在一起、难以选中复制的 ``QMessageBox``（如模板标记校验明细）。
    """

    def __init__(
        self,
        title: str,
        summary: str,
        body: str,
        parent: QWidget | None = None,
        *,
        min_width: int = 640,
        min_height: int = 420,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(min_width, min_height)
        self.resize(720, 480)
        self._summary = summary
        self._body_text = body

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        summary_label = QLabel(summary, self)
        summary_label.setWordWrap(True)
        summary_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        font = summary_label.font()
        font.setBold(True)
        font.setPointSize(max(font.pointSize(), 11))
        summary_label.setFont(font)
        root.addWidget(summary_label)

        self._body = QPlainTextEdit(self)
        self._body.setReadOnly(True)
        self._body.setPlainText(body)
        self._body.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        mono = QFont("Consolas")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(max(self.font().pointSize(), 10))
        self._body.setFont(mono)
        root.addWidget(self._body, stretch=1)

        btn_row = QHBoxLayout()
        copy_btn = QPushButton("复制全部", self)
        copy_btn.setToolTip("将摘要与下方正文一并复制到剪贴板")
        copy_btn.clicked.connect(self._copy_all)
        btn_row.addWidget(copy_btn)
        btn_row.addStretch()
        close_btn = QPushButton("关闭", self)
        close_btn.setDefault(True)
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        root.addLayout(btn_row)

    def _copy_all(self) -> None:
        """复制摘要 + 正文到系统剪贴板。"""
        text = f"{self._summary}\n\n{self._body_text}".strip() + "\n"
        QGuiApplication.clipboard().setText(text)
        QMessageBox.information(self, "已复制", "结果已复制到剪贴板。")


__all__ = ["CopyableTextResultDialog"]
