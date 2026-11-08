"""排队回调与 Qt 控件销毁之间的竞态防护。"""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QObject


def is_alive(obj: QObject | None) -> bool:
    """
    C++ 侧对象是否仍存在。

    Tab 原位替换会 ``deleteLater()`` 掉旧表格，此前用 ``QTimer.singleShot`` 排队的回调
    仍会在下一个事件循环触发；此时必须先短路，否则访问控件会抛 ``RuntimeError``。
    """
    return obj is not None and shiboken6.isValid(obj)


__all__ = ["is_alive"]
