"""批量生成端口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from fx.core.vfs.service import VirtualFsService


class BatchGenerationPort(Protocol):
    """批量渲染、行选择与输出冲突检查。"""

    def create_service(self, workspace_root: Path, registry: Any | None = None) -> Any: ...

    def create_marker_validation_service(self, workspace_root: Path) -> Any: ...

    def rows_for_format(self, df: Any, row_indices: list[int], template_column: str, template_format: Any) -> list[int]: ...

    def planned_output_collides(self, vfs: VirtualFsService, workspace_root: Path, **kwargs: Any) -> bool: ...
