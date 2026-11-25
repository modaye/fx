"""单独配置全局文件名冲突策略。"""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QVBoxLayout, QWidget

from fx.ui.user_preferences import read_file_conflict_strategy, write_file_conflict_strategy


class FileConflictSettingsDialog(QDialog):
    """文件/文件夹同名冲突的全局默认处理方式。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("文件冲突设置")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        hint = QLabel("此设置会作为新建、导入、合并、批量生成等操作的默认同名处理策略。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        form = QFormLayout()
        self._combo = QComboBox()
        self._combo.addItem("覆盖", "overwrite")
        self._combo.addItem("自动重命名", "auto_rename")
        self._combo.addItem("跳过", "skip")
        idx = self._combo.findData(read_file_conflict_strategy())
        if idx >= 0:
            self._combo.setCurrentIndex(idx)
        form.addRow("默认策略", self._combo)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        data = self._combo.currentData()
        write_file_conflict_strategy(str(data) if data else "auto_rename")
        self.accept()


__all__ = ["FileConflictSettingsDialog"]
