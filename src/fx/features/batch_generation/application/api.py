"""批量生成 Application API。

表格页和 Worker 通过这里启动批量渲染，不直接依赖内部批处理模块。
"""

from fx.features.batch_generation.infrastructure.batch_docx.output import (
    planned_output_collides_existing_file,
)
from fx.features.batch_generation.infrastructure.batch_docx.row_selection import (
    rows_for_template_format,
)
from fx.features.batch_generation.infrastructure.batch_docx.service import (
    BatchDocxBatchResult,
    BatchDocxGenerationService,
)

__all__ = [
    "BatchDocxBatchResult",
    "BatchDocxGenerationService",
    "planned_output_collides_existing_file",
    "rows_for_template_format",
]
