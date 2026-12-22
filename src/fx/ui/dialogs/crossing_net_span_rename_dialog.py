"""档号重命名：同时改文件夹与数据表。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)


class CrossingNetSpanRenameDialog(QDialog):
    """输入旧档号 / 新档号。"""

    def __init__(
        self,
        *,
        old_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("档号重命名联动")
        root = QVBoxLayout(self)
        form = QFormLayout()
        self._old = QLineEdit(old_name)
        self._new = QLineEdit(old_name)
        form.addRow("当前档号", self._old)
        form.addRow("新档号", self._new)
        root.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def old_name(self) -> str:
        """旧档号。"""
        return self._old.text().strip()

    def new_name(self) -> str:
        """新档号。"""
        return self._new.text().strip()


__all__ = ["CrossingNetSpanRenameDialog"]
