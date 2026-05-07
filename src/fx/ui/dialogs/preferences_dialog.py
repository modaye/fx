"""全局设置对话框（文件名冲突策略等）。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fx.ui.user_preferences import (
    read_file_conflict_strategy,
    read_layer_double_pdf_dpi,
    read_save_as_reveal_in_explorer,
    write_file_conflict_strategy,
    write_layer_double_pdf_dpi,
    write_save_as_reveal_in_explorer,
)


class PreferencesDialog(QDialog):
    """
    全局设置：文件名冲突策略、另存为后的本机行为等。

    冲突策略应用于新建文件/文件夹、本地导入、数据导入、文档合并写入、批量 Word 生成等。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("全局设置")
        self.setMinimumWidth(480)

        root = QVBoxLayout(self)

        conflict_box = QGroupBox("文件名冲突")
        box_lay = QVBoxLayout(conflict_box)
        hint = QLabel(
            "在以下场景与「目标文件夹内已有同名文件或文件夹」发生冲突时生效：\n"
            "新建文件/文件夹、导入文件或文件夹、表格数据导入、另存到虚拟目录、"
            "合并写入、批量生成 Word 等。\n\n"
            "· 覆盖：同名且为**文件**时替换内容（含扩展元数据）；同名且为文件夹时，"
            "新建文件夹操作将视为进入已有文件夹（不新建重复项）。\n"
            "· 自动重命名：保留已有项，以新名称创建副本。\n"
            "· 跳过：不创建、不覆盖（新建空文件/文件夹时直接取消该次操作）。"
        )
        hint.setWordWrap(True)
        box_lay.addWidget(hint)
        form = QFormLayout()
        self._file_conflict = QComboBox()
        self._file_conflict.addItem("覆盖", "overwrite")
        self._file_conflict.addItem("自动重命名", "auto_rename")
        self._file_conflict.addItem("跳过", "skip")
        form.addRow("默认策略", self._file_conflict)
        box_lay.addLayout(form)
        root.addWidget(conflict_box)

        misc_box = QGroupBox("本机文件")
        misc_lay = QVBoxLayout(misc_box)
        self._save_as_reveal = QCheckBox("另存为到本机成功后，在文件资源管理器中选中该文件")
        self._save_as_reveal.setChecked(read_save_as_reveal_in_explorer())
        misc_lay.addWidget(self._save_as_reveal)
        root.addWidget(misc_box)

        pdf_box = QGroupBox("转换为双层 PDF")
        pdf_form = QFormLayout(pdf_box)
        self._layer_dpi = QSpinBox()
        self._layer_dpi.setRange(72, 1200)
        self._layer_dpi.setSuffix(" DPI")
        self._layer_dpi.setSingleStep(50)
        self._layer_dpi.setValue(read_layer_double_pdf_dpi())
        pdf_form.addRow("分辨率", self._layer_dpi)
        root.addWidget(pdf_box)

        idx = self._file_conflict.findData(read_file_conflict_strategy())
        if idx >= 0:
            self._file_conflict.setCurrentIndex(idx)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _on_accept(self) -> None:
        data = self._file_conflict.currentData()
        write_file_conflict_strategy(str(data) if data else "auto_rename")
        write_save_as_reveal_in_explorer(self._save_as_reveal.isChecked())
        write_layer_double_pdf_dpi(self._layer_dpi.value())
        self.accept()


__all__ = ["PreferencesDialog"]
