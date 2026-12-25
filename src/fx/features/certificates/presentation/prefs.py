"""证件界面读取的用户偏好，走 ``SettingsStore``。"""

from fx.presentation.settings_values import (
    read_cert_extract_excel_autofit,
    read_cert_result_reveal_in_explorer,
    read_cert_scan_excel_autofit,
    read_cert_scan_include_docx_images,
)

__all__ = [
    "read_cert_extract_excel_autofit",
    "read_cert_result_reveal_in_explorer",
    "read_cert_scan_excel_autofit",
    "read_cert_scan_include_docx_images",
]
