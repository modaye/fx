"""协作式取消令牌。"""

from __future__ import annotations

import threading


class CancellationToken:
    """任务检查的取消标记。取消只表示“请尽快收尾”，不强制结束线程。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        """请求取消。可重复调用。"""
        self._event.set()

    def raise_if_cancelled(self) -> None:
        """已取消时抛出 ``InterruptedError``。"""
        if self.is_cancelled:
            raise InterruptedError("任务已取消")
