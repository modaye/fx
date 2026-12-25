"""批量生成 Port 的基础设施 Adapter。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.core.vfs.service import VirtualFsService
from fx.features.batch_generation.infrastructure.batch_docx.output import (
    planned_output_collides_existing_file,
)
from fx.features.batch_generation.infrastructure.batch_docx.row_selection import (
    rows_for_template_format,
)
from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService
from fx.features.batch_generation.infrastructure.template_marker_validation import (
    TemplateMarkerValidationService,
)


class BatchGenerationAdapter:
    """把现有批处理基础设施接到 :class:`BatchGenerationPort`。"""

    def create_service(self, workspace_root: Path, registry: Any | None = None) -> Any:
        return BatchDocxGenerationService(workspace_root, registry)

    def create_marker_validation_service(self, workspace_root: Path) -> Any:
        return TemplateMarkerValidationService(workspace_root)

    def rows_for_format(
        self,
        df: Any,
        row_indices: list[int],
        template_column: str,
        template_format: Any,
    ) -> list[int]:
        return rows_for_template_format(df, row_indices, template_column, template_format)

    def planned_output_collides(self, vfs: VirtualFsService, workspace_root: Path, **kwargs: Any) -> bool:
        return planned_output_collides_existing_file(vfs, workspace_root, **kwargs)
