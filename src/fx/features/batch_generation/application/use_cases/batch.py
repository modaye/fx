"""批量生成、行选择与冲突检查用例。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.batch_generation.application.ports.batch import BatchGenerationPort


class GenerateBatch:
    """按数据表批量渲染模板并写回工作区。"""

    def __init__(self, port: BatchGenerationPort) -> None:
        self._port = port

    def create_service(self, workspace_root: Path, registry: Any | None = None) -> Any:
        return self._port.create_service(workspace_root, registry)


class SelectRows:
    """按模板格式挑选本次生成行。"""

    def __init__(self, port: BatchGenerationPort) -> None:
        self._port = port

    def execute(
        self,
        df: Any,
        row_indices: list[int],
        template_column: str,
        template_format: Any,
    ) -> list[int]:
        return self._port.rows_for_format(df, row_indices, template_column, template_format)


class CheckOutputConflict:
    """生成前检查计划输出是否与已有文件重名。"""

    def __init__(self, port: BatchGenerationPort) -> None:
        self._port = port

    def execute(self, vfs: VirtualFsService, workspace_root: Path, **kwargs: Any) -> bool:
        return self._port.planned_output_collides(vfs, workspace_root, **kwargs)
