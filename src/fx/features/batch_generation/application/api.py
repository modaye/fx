"""批量生成 Application API。

表格页和 Worker 通过这里启动批量渲染、挑选行和检查输出冲突。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.batch_generation.application.dtos import (
    BatchDocxBatchResult,
    TemplateMarkerValidationResult,
)
from fx.features.batch_generation.application.ports.batch import BatchGenerationPort
from fx.features.batch_generation.application.use_cases.batch import (
    CheckOutputConflict,
    GenerateBatch,
    SelectRows,
)


def _port() -> BatchGenerationPort:
    from fx.features.batch_generation.composition import batch_port

    return batch_port()


class BatchDocxGenerationService:
    """批量生成门面，保持原构造与 ``run`` 签名。"""

    def __init__(self, workspace_root: Path, registry: Any | None = None) -> None:
        self._inner = GenerateBatch(_port()).create_service(workspace_root, registry)

    def run(self, vfs: VirtualFsService, **kwargs: Any) -> BatchDocxBatchResult:
        return self._inner.run(vfs, **kwargs)


def rows_for_template_format(
    df: Any,
    row_indices: list[int],
    template_column: str,
    template_format: Any,
) -> list[int]:
    """从勾选行中挑出指定模板格式的行。"""
    return SelectRows(_port()).execute(df, row_indices, template_column, template_format)


def planned_output_collides_existing_file(
    vfs: VirtualFsService,
    workspace_root: Path,
    **kwargs: Any,
) -> bool:
    """预检计划输出是否与已有文件重名。"""
    return CheckOutputConflict(_port()).execute(vfs, workspace_root, **kwargs)


def create_template_marker_validation_service(workspace_root: Path) -> Any:
    """构造模板标记校验服务。界面与 Worker 只通过这里取得实现。"""
    return _port().create_marker_validation_service(workspace_root)


__all__ = [
    "BatchDocxBatchResult",
    "BatchDocxGenerationService",
    "TemplateMarkerValidationResult",
    "create_template_marker_validation_service",
    "planned_output_collides_existing_file",
    "rows_for_template_format",
]
