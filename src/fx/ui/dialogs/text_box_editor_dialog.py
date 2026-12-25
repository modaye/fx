"""编辑图幅上的说明文本框。

参考图左下角的「工程简要说明」就是这块：橙色标题 + 一段正文，位置贴图边固定。
这里只编辑**内容与贴角**，不做自由拖动——贴在左下角还是右上角用下拉框选，
比拖到任意像素位置更省事，而且换导出尺寸时不会跑出画外。
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fx.features.map.infrastructure.map_annotations.model import (
    AnchorCorner,
    TextBoxAnnotation,
    new_annotation_id,
)

__all__ = ["TextBoxEditorDialog"]

#: 贴角下拉框的选项与对应枚举。
_CORNERS: tuple[tuple[str, AnchorCorner], ...] = (
    ("左下角（工程说明）", AnchorCorner.BOTTOM_LEFT),
    ("右下角", AnchorCorner.BOTTOM_RIGHT),
    ("左上角", AnchorCorner.TOP_LEFT),
    ("右上角", AnchorCorner.TOP_RIGHT),
    ("底部居中", AnchorCorner.BOTTOM_CENTER),
    ("顶部居中", AnchorCorner.TOP_CENTER),
)

_MIN_WIDTH_PX = 160
_MAX_WIDTH_PX = 1200
_MIN_FONT_PX = 8
_MAX_FONT_PX = 28


class TextBoxEditorDialog(QDialog):
    """新建或编辑一块说明文字。"""

    def __init__(self, parent: QWidget | None = None, *, existing: TextBoxAnnotation | None = None) -> None:
        """
        参数:
            parent: 父窗口。
            existing: 要编辑的文本框。``None`` 表示新建。
        """
        super().__init__(parent)
        self._existing = existing
        self.setWindowTitle("编辑说明文字" if existing is not None else "添加说明文字")
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        hint = QLabel("这块文字贴在图片的固定角落，导出时自动排版，不随地图缩放移动。", self)
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        layout.addWidget(hint)

        form = QFormLayout()

        self._title = QLineEdit(self)
        self._title.setPlaceholderText("例如：工程简要说明")
        form.addRow("标题", self._title)

        self._body = QPlainTextEdit(self)
        self._body.setPlaceholderText("填写说明内容，支持换行。")
        self._body.setMinimumHeight(140)
        form.addRow("正文", self._body)

        self._corner = QComboBox(self)
        for label, corner in _CORNERS:
            self._corner.addItem(label, corner)
        form.addRow("贴靠位置", self._corner)

        self._width = QSpinBox(self)
        self._width.setRange(_MIN_WIDTH_PX, _MAX_WIDTH_PX)
        self._width.setSingleStep(20)
        self._width.setSuffix(" 像素")
        self._width.setValue(430)
        form.addRow("宽度", self._width)

        self._font = QSpinBox(self)
        self._font.setRange(_MIN_FONT_PX, _MAX_FONT_PX)
        self._font.setSuffix(" 像素")
        self._font.setValue(13)
        form.addRow("正文字号", self._font)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if existing is not None:
            self._load(existing)

    def _load(self, box: TextBoxAnnotation) -> None:
        """把已有内容填进控件。"""
        self._title.setText(box.title)
        self._body.setPlainText(box.body)
        self._width.setValue(box.width_px)
        self._font.setValue(box.font_px)
        for index in range(self._corner.count()):
            if self._corner.itemData(index) is box.corner:
                self._corner.setCurrentIndex(index)
                break

    def text_box(self) -> TextBoxAnnotation:
        """
        读出编辑结果。

        编辑已有文本框时保留原 id 与配色；新建时生成新 id 并用默认配色
        （橙色标题，与参考图一致）。
        """
        corner = self._corner.currentData()
        anchor = corner if isinstance(corner, AnchorCorner) else AnchorCorner.BOTTOM_LEFT
        title = self._title.text().strip()
        body = self._body.toPlainText()

        if self._existing is not None:
            from dataclasses import replace

            return replace(
                self._existing,
                title=title,
                body=body,
                corner=anchor,
                width_px=self._width.value(),
                font_px=self._font.value(),
            )
        return TextBoxAnnotation(
            id=new_annotation_id(),
            title=title,
            body=body,
            corner=anchor,
            width_px=self._width.value(),
            font_px=self._font.value(),
        )
