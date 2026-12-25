"""模板库管理对话框。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fx.core.workspace.template_library import TemplateLibraryItem, TemplateLibraryService


class TemplateLibraryDialog(QDialog):
    """应用级模板库的增删改查入口。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("模板库")
        self.setMinimumSize(560, 360)
        self._svc = TemplateLibraryService()

        root = QVBoxLayout(self)
        self._list = QListWidget()
        root.addWidget(self._list)

        row = QHBoxLayout()
        self._add_btn = QPushButton("添加模板…")
        self._rename_btn = QPushButton("重命名…")
        self._replace_btn = QPushButton("替换文件…")
        self._delete_btn = QPushButton("删除")
        row.addWidget(self._add_btn)
        row.addWidget(self._rename_btn)
        row.addWidget(self._replace_btn)
        row.addWidget(self._delete_btn)
        row.addStretch()
        root.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._add_btn.clicked.connect(self._add)
        self._rename_btn.clicked.connect(self._rename)
        self._replace_btn.clicked.connect(self._replace)
        self._delete_btn.clicked.connect(self._delete)
        self._list.currentRowChanged.connect(lambda _row: self._sync_buttons())
        self._reload()

    def _selected(self) -> TemplateLibraryItem | None:
        item = self._list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, TemplateLibraryItem) else None

    def _reload(self) -> None:
        self._list.clear()
        for tpl in self._svc.list_templates():
            item = QListWidgetItem(f"{tpl.name}  ({tpl.original_filename})")
            item.setData(Qt.ItemDataRole.UserRole, tpl)
            self._list.addItem(item)
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        has = self._selected() is not None
        self._rename_btn.setEnabled(has)
        self._replace_btn.setEnabled(has)
        self._delete_btn.setEnabled(has)

    def _add(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择模板文件", str(Path.home()), "所有文件 (*)")
        if not path:
            return
        name, ok = QInputDialog.getText(self, "模板名称", "名称:", text=Path(path).stem)
        if not ok or not name.strip():
            return
        try:
            self._svc.add_template(Path(path), name.strip())
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "添加模板失败", str(e))
            return
        self._reload()

    def _rename(self) -> None:
        tpl = self._selected()
        if tpl is None:
            return
        name, ok = QInputDialog.getText(self, "重命名模板", "名称:", text=tpl.name)
        if not ok or not name.strip():
            return
        self._svc.rename_template(tpl.id, name.strip())
        self._reload()

    def _replace(self) -> None:
        tpl = self._selected()
        if tpl is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择替换文件", str(Path.home()), "所有文件 (*)")
        if not path:
            return
        try:
            self._svc.replace_template_file(tpl.id, Path(path))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "替换模板失败", str(e))
            return
        self._reload()

    def _delete(self) -> None:
        tpl = self._selected()
        if tpl is None:
            return
        reply = QMessageBox.question(self, "删除模板", f"确定删除模板「{tpl.name}」吗？")
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._svc.delete_template(tpl.id)
        self._reload()


__all__ = ["TemplateLibraryDialog"]
