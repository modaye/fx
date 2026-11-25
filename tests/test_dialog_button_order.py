"""确认按钮在左，取消按钮在右。"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QPushButton,
    QStyle,
    QStyleFactory,
    QVBoxLayout,
    QWidget,
)

from fx.ui.dialogs.accept_reject_buttons import add_accept_reject_buttons
from fx.ui.dialogs.column_config_dialog import ColumnConfigDialog
from fx.ui.dialogs.output_filename_dialog import OutputFilenameDialog
from fx.ui.theme import SelectionAccentSuppressor, package_resources_dir


def _button_texts(root: QWidget) -> list[str]:
    """按布局从左到右收集按钮文字。"""
    texts: list[str] = []

    def walk(layout) -> None:  # noqa: ANN001
        if layout is None:
            return
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item is None:
                continue
            widget = item.widget()
            if isinstance(widget, QPushButton):
                texts.append(widget.text())
            if item.layout() is not None:
                walk(item.layout())
            if widget is not None and widget.layout() is not None:
                walk(widget.layout())

    walk(root.layout())
    return texts


def test_accept_reject_helper_puts_confirm_on_the_left(qapp) -> None:  # noqa: ARG001
    dialog = QDialog()
    add_accept_reject_buttons(
        QVBoxLayout(dialog),
        dialog,
        on_accept=dialog.accept,
        on_reject=dialog.reject,
        accept_text="导入",
    )
    texts = _button_texts(dialog)
    assert texts.index("导入") < texts.index("取消")


def test_output_filename_dialog_puts_ok_on_the_left(qapp) -> None:  # noqa: ARG001
    dialog = OutputFilenameDialog(
        None,
        folder_display_name="007标书初稿",
        default_filename="关键信息确认.pdf",
        suffix=".pdf",
        title="转换为双层 PDF",
    )
    texts = _button_texts(dialog)
    assert texts.index("确定") < texts.index("取消")


def test_column_config_dialog_puts_ok_on_the_left(qapp) -> None:  # noqa: ARG001
    dialog = ColumnConfigDialog(["名称", "数量"])
    texts = _button_texts(dialog)
    assert texts.index("确定") < texts.index("取消")


def test_standard_button_box_puts_ok_before_cancel(qapp) -> None:  # noqa: ARG001
    box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    labels: list[str] = []
    layout = box.layout()
    assert layout is not None
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget() if item is not None else None
        if isinstance(widget, QPushButton):
            labels.append(widget.text())
    assert labels.index("OK") < labels.index("Cancel")


def test_style_locks_windows_button_layout(qapp) -> None:  # noqa: ARG001
    """样式和样式表都把对话框按钮锁成「确定在左」。

    代理风格必须包一层自己创建的基础风格。包住 ``qapp.style()`` 再销毁时，
    可能把应用正在用的风格一起删掉。
    """
    base = QStyleFactory.create("Fusion")
    hint = SelectionAccentSuppressor(base).styleHint(QStyle.StyleHint.SH_DialogButtonLayout)
    assert hint == QDialogButtonBox.ButtonLayout.WinLayout.value
    stylesheet = (package_resources_dir() / "style.qss").read_text(encoding="utf-8")
    assert "button-layout: 0" in stylesheet
