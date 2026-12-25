"""从模板库新建虚拟文件的选择对话框。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from fx.core.workspace.template_library import TemplateLibraryItem, TemplateLibraryService


class NewFromTemplateDialog(QDialog):
    """选择模板并输入新文件名。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("从模板库新建文件")
        self.setMinimumSize(520, 360)
        self._svc = TemplateLibraryService()

        layout = QVBoxLayout(self)
        self._list = QListWidget()
        layout.addWidget(self._list)

        form = QFormLayout()
        self._name = QLineEdit()
        form.addRow("新文件名", self._name)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._list.currentRowChanged.connect(lambda _row: self._sync_name())
        for tpl in self._svc.list_templates():
            item = QListWidgetItem(f"{tpl.name}  ({tpl.original_filename})")
            item.setData(Qt.ItemDataRole.UserRole, tpl)
            self._list.addItem(item)
        if self._list.count() > 0:
            self._list.setCurrentRow(0)

    def _selected_template(self) -> TemplateLibraryItem | None:
        item = self._list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, TemplateLibraryItem) else None

    def _sync_name(self) -> None:
        tpl = self._selected_template()
        if tpl is None:
            return
        if not self._name.text().strip():
            self._name.setText(tpl.original_filename or tpl.name)

    def _accept(self) -> None:
        if self._selected_template() is None:
            QMessageBox.information(self, "模板库", "请先在「设置 → 模板库设置」中添加模板。")
            return
        if not self.output_name().strip():
            QMessageBox.information(self, "新建文件", "请输入新文件名。")
            return
        self.accept()

    def template_id(self) -> str:
        """当前选中的模板 id。"""
        tpl = self._selected_template()
        return tpl.id if tpl is not None else ""

    def output_name(self) -> str:
        """用户输入的新文件名。"""
        return self._name.text().strip()


__all__ = ["NewFromTemplateDialog"]
