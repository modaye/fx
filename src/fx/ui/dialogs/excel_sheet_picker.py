"""导入 Excel 时选择要在目录树中显示的工作表。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.core.document.excel.metadata import list_sheet_names_from_path


def pick_excel_visible_sheets(parent: QWidget | None, source: Path) -> list[str] | None:
    """
    展示工作表多选对话框。

    Returns:
        用户勾选的工作表名称列表；取消返回 ``None``。
    """
    try:
        names = list_sheet_names_from_path(source)
    except Exception:
        names = []

    dlg = QDialog(parent)
    dlg.setWindowTitle("选择要显示的工作表")
    dlg.resize(420, 360)

    layout = QVBoxLayout(dlg)
    layout.addWidget(
        QLabel(
            f"文件：{source.name}\n勾选将显示在目录树中（可多选）。至少勾选一个。",
            dlg,
        )
    )

    list_w = QListWidget(dlg)
    list_w.setSelectionMode(QListWidget.SelectionMode.NoSelection)
    for n in names:
        it = QListWidgetItem(n)
        it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        it.setCheckState(Qt.CheckState.Checked)
        list_w.addItem(it)

    if not names:
        hint = QListWidgetItem("无法读取工作表列表（可能不是有效的 .xlsx/.xlsm）")
        hint.setFlags(Qt.ItemFlag.NoItemFlags)
        list_w.addItem(hint)

    layout.addWidget(list_w)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
        parent=dlg,
    )
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)

    if dlg.exec() != QDialog.DialogCode.Accepted:
        return None

    selected: list[str] = []
    for i in range(list_w.count()):
        it = list_w.item(i)
        if it.flags() & Qt.ItemFlag.ItemIsUserCheckable and it.checkState() == Qt.CheckState.Checked:
            selected.append(it.text())

    if not selected and names:
        return None

    return selected if selected else names


__all__ = ["pick_excel_visible_sheets"]
