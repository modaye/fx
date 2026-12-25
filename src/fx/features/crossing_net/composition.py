"""跨越封网 Feature 装配：把基础设施 Adapter 绑到 Application Port。"""

from __future__ import annotations

from fx.features.composition import PortContainer
from fx.features.crossing_net.application.ports.crossing_net import CrossingNetPort


def wire(container: PortContainer) -> None:
    """绑定默认跨越封网 Adapter。"""
    from fx.features.crossing_net.infrastructure.adapter import CrossingNetAdapter

    container.bind(CrossingNetPort, CrossingNetAdapter())


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def crossing_net_port() -> CrossingNetPort:
    """返回已装配的跨越封网 Port。"""
    return CONTAINER.get(CrossingNetPort)
