"""批量生成界面读取的用户偏好，走 ``SettingsStore``。"""

from fx.presentation.settings_values import (
    read_document_generation_rules,
    read_file_conflict_strategy,
)

__all__ = ["read_document_generation_rules", "read_file_conflict_strategy"]
