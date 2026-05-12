"""批量 Word 模板生成：输出目录与同名文件处理策略。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from fx.domain.template_generation import BUCKET_OUTPUTS
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.user_preferences import read_file_conflict_strategy


class BatchGenerateDialog(QDialog):
    """
    配置批量生成落点与冲突策略。

    - 输出位置：数据同级「输出」子文件夹（默认），或与数据表同级目录；
    - 同名：自动重命名 / 跳过 / 覆盖。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("批量生成 Word")
        self.setMinimumWidth(440)
        root = QVBoxLayout(self)

        out_box = QGroupBox("输出位置")
        ol = QVBoxLayout(out_box)
        self._radio_sub = QRadioButton(f"数据文件所在目录下的「{BUCKET_OUTPUTS}」文件夹（推荐）")
        self._radio_same = QRadioButton("数据文件所在目录（与数据表同级）")
        self._radio_sub.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self._radio_sub)
        grp.addButton(self._radio_same)
        ol.addWidget(self._radio_sub)
        ol.addWidget(self._radio_same)
        root.addWidget(out_box)

        form = QFormLayout()
        self._conflict = QComboBox()
        self._conflict.addItem("自动重命名", "auto_rename")
        self._conflict.addItem("跳过已存在", "skip")
        self._conflict.addItem("覆盖已存在", "overwrite")
        self._conflict.setToolTip("默认与「设置 → 文件冲突设置…」中的文件名冲突策略一致；可在此处为本次批量任务临时修改。")
        form.addRow("同名文件", self._conflict)
        root.addLayout(form)

        idx = self._conflict.findData(read_file_conflict_strategy())
        if idx >= 0:
            self._conflict.setCurrentIndex(idx)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def conflict_strategy(self) -> str:
        """返回 ``auto_rename`` | ``skip`` | ``overwrite``。"""
        data = self._conflict.currentData()
        return str(data) if data else "auto_rename"

    def resolve_output_parent_id(self, vfs: VirtualFsService, data_node_id: str) -> str:
        """根据选项解析 VFS 输出根文件夹 id。"""
        node = vfs.get(data_node_id)
        if node is None:
            return ROOT_NODE_ID
        parent_id = node.parent_id or ROOT_NODE_ID
        if self._radio_sub.isChecked():
            return vfs.ensure_folder(parent_id, BUCKET_OUTPUTS).id
        return parent_id


__all__ = ["BatchGenerateDialog"]
