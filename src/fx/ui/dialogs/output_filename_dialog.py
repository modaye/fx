"""在已知目标目录（虚拟文件夹）上下文中只输入输出文件名；对齐 py-tplx ``OutputNameDialog``。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class OutputFilenameDialog(QDialog):
    """
    不打开系统「另存为」浏览框：仅输入文件名，默认落在当前上下文的文件夹中。

    与 py-tplx ``choose_output_path`` / ``OutputNameDialog`` 一致；本应用于 VFS 父目录。
    """

    def __init__(
        self,
        parent: QWidget | None,
        *,
        folder_display_name: str,
        default_filename: str,
        suffix: str,
        title: str,
    ) -> None:
        super().__init__(parent)
        self._suffix = suffix.lower() if suffix.startswith(".") else f".{suffix.lower()}"
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self._chosen: str | None = None

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("输出到当前目录", self))
        cur = QLabel(folder_display_name or "（根）", self)
        cur.setProperty("secondary", True)
        cur.setWordWrap(True)
        layout.addWidget(cur)

        self._name_edit = QLineEdit(default_filename, self)
        self._name_edit.selectAll()
        layout.addWidget(self._name_edit)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_btn = QPushButton("取消", self)
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        confirm_btn = QPushButton("确定", self)
        confirm_btn.setProperty("primary", True)
        confirm_btn.clicked.connect(self._on_confirm)
        buttons.addWidget(confirm_btn)
        layout.addLayout(buttons)

    def normalized_filename(self) -> str | None:
        """用户确认后的文件名（含后缀）；取消或无效则为 ``None``。"""
        return self._chosen

    def _on_confirm(self) -> None:
        raw = self._name_edit.text().strip()
        if not raw:
            QMessageBox.information(self, "提示", "请输入文件名")
            return
        name = raw
        if not name.lower().endswith(self._suffix):
            name = name + self._suffix
        self._chosen = name
        self.accept()


__all__ = ["OutputFilenameDialog"]
