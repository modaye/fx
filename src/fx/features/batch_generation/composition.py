"""批量生成 Feature 装配。"""

from __future__ import annotations

from fx.features.batch_generation.application.ports.batch import BatchGenerationPort
from fx.features.composition import PortContainer


def wire(container: PortContainer) -> None:
    """绑定默认批量生成 Adapter。"""
    from fx.features.batch_generation.infrastructure.adapter import BatchGenerationAdapter

    container.bind(BatchGenerationPort, BatchGenerationAdapter())


def _wire(container: PortContainer) -> None:
    wire(container)


CONTAINER = PortContainer(_wire)


def batch_port() -> BatchGenerationPort:
    """返回已装配的批量生成 Port。"""
    return CONTAINER.get(BatchGenerationPort)
