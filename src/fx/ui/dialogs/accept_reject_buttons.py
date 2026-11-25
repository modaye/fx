"""对话框底部的确认 / 取消按钮。

确认在左，取消在右，与中文 Windows 上的使用习惯以及
``QDialogButtonBox`` 的 WinLayout 一致。

新对话框不要再手写「先取消、后确定」。带标准按钮盒的对话框
由应用样式把按钮顺序锁定为同一种布局。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QPushButton, QWidget

__all__ = ["add_accept_reject_buttons"]


def add_accept_reject_buttons(
    layout: QBoxLayout,
    parent: QWidget,
    *,
    on_accept: Callable[[], None],
    on_reject: Callable[[], None],
    accept_text: str = "确定",
    reject_text: str = "取消",
) -> tuple[QPushButton, QPushButton]:
    """在 ``layout`` 末尾追加右对齐按钮行，返回 ``(确认按钮, 取消按钮)``。

    确认按钮是默认按钮，在输入框里按回车会触发它。
    """
    row = QHBoxLayout()
    row.addStretch(1)

    accept_btn = QPushButton(accept_text, parent)
    accept_btn.setProperty("primary", True)
    accept_btn.setAutoDefault(True)
    accept_btn.setDefault(True)
    accept_btn.clicked.connect(on_accept)

    reject_btn = QPushButton(reject_text, parent)
    reject_btn.setAutoDefault(False)
    reject_btn.setDefault(False)
    reject_btn.clicked.connect(on_reject)

    row.addWidget(accept_btn)
    row.addWidget(reject_btn)
    layout.addLayout(row)
    return accept_btn, reject_btn
