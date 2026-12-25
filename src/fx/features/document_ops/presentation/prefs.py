"""文档操作界面读取的用户偏好，走 ``SettingsStore``。"""

from fx.presentation.settings_values import (
    read_file_conflict_strategy,
    read_layer_double_pdf_dpi,
)

__all__ = ["read_file_conflict_strategy", "read_layer_double_pdf_dpi"]
