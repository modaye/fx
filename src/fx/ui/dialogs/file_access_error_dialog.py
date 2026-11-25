"""导入本机文件时遇到占用/权限错误的处理对话框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)


class FileAccessErrorDialog(QDialog):
    """
    模仿系统文件复制遇到占用文件时的交互：继续（重试）、跳过、取消。

    ``继续`` 表示用户已处理外部占用后重试当前文件；``应用到全部`` 可复用到后续同类错误。
    """

    def __init__(self, file_path: str, message: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("文件被占用或无权限")
        self.setMinimumWidth(560)
        self._decision = "cancel"

        layout = QVBoxLayout(self)
        label = QLabel(
            "无法读取下列文件，可能正被 Excel/WPS/其它程序占用，或当前用户没有读取权限。\n"
            "请关闭占用程序后选择“继续”重试，或跳过该文件。"
        )
        label.setWordWrap(True)
        layout.addWidget(label)

        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setPlainText(f"文件：{Path(file_path)}\n\n错误：{message}")
        detail.setMaximumHeight(120)
        layout.addWidget(detail)

        self._apply_all = QCheckBox("对后续所有同类错误使用相同处理方式")
        layout.addWidget(self._apply_all)

        buttons = QDialogButtonBox()
        self._retry_btn = buttons.addButton("继续", QDialogButtonBox.ButtonRole.AcceptRole)
        self._skip_btn = buttons.addButton("跳过", QDialogButtonBox.ButtonRole.ActionRole)
        self._cancel_btn = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self._retry_btn.clicked.connect(self._retry)
        self._skip_btn.clicked.connect(self._skip)
        self._cancel_btn.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _retry(self) -> None:
        self._decision = "retry"
        self.accept()

    def _skip(self) -> None:
        self._decision = "skip"
        self.accept()

    def reject(self) -> None:  # type: ignore[override]
        self._decision = "cancel"
        super().reject()

    def decision(self) -> str:
        """返回 ``retry`` / ``skip`` / ``cancel``。"""
        return self._decision

    def apply_all(self) -> bool:
        """是否将本次选择应用到后续同类错误。"""
        return self._apply_all.isChecked()


__all__ = ["FileAccessErrorDialog"]
