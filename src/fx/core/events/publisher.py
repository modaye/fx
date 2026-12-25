"""事件发布端口。Core 只依赖这个合同，不依赖 Qt 投递实现。"""

from __future__ import annotations

from typing import Protocol


class EventPublisherPort(Protocol):
    """把已经提交的事实交给订阅方。

    实现可以同步回调，也可以由 Presentation Adapter 排队投递到界面线程。
    发布方不关心投递线程，只保证在成功提交之后调用。
    """

    def publish(self, event: object) -> None:
        """发布一条已提交事件。"""
