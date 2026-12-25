"""地图 Feature 装配。"""

from __future__ import annotations

from fx.features.composition import PortContainer
from fx.features.map.application.ports.map import MapPort


def wire(container: PortContainer) -> None:
    """绑定默认地图 Adapter。"""
    from fx.features.map.infrastructure.adapter import MapAdapter

    container.bind(MapPort, MapAdapter())


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def map_port() -> MapPort:
    """返回已装配的地图 Port。"""
    return CONTAINER.get(MapPort)
