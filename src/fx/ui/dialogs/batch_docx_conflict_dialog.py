"""批量生成 Word 前：目标虚拟目录已存在同名 docx 时的冲突策略选择。"""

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

from fx.domain.file_conflict import normalize_file_conflict_strategy
from fx.ui.user_preferences import read_file_conflict_strategy


class BatchDocxConflictStrategyDialog(QDialog):
    """
    当预检发现至少一行将写入的路径上已有同名 Word 文件时弹出。

    默认选项与「设置 → 文件冲突设置…」中的文件名冲突策略一致；用户可为本次批量任务临时修改。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("同名文件冲突")
        self.setMinimumWidth(400)
        root = QVBoxLayout(self)
        root.addWidget(
            QLabel(
                "部分勾选行的目标位置已存在同名 Word 文件。\n"
                "请选择本次批量生成的处理方式："
            )
        )
        form = QFormLayout()
        self._combo = QComboBox()
        self._combo.addItem("覆盖已存在", "overwrite")
        self._combo.addItem("自动重命名", "auto_rename")
        self._combo.addItem("跳过", "skip")
        form.addRow("同名文件", self._combo)
        root.addLayout(form)
        idx = self._combo.findData(read_file_conflict_strategy())
        if idx >= 0:
            self._combo.setCurrentIndex(idx)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def selected_strategy(self) -> str:
        """返回规范化后的 ``overwrite`` | ``auto_rename`` | ``skip``。"""
        data = self._combo.currentData()
        return normalize_file_conflict_strategy(str(data) if data else None)


__all__ = ["BatchDocxConflictStrategyDialog"]
