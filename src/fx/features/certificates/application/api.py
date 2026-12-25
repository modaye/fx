"""证件 Application API。

本机目录扫描与信息提取从这里进入，Presentation 不直接导入基础设施。
"""

from fx.features.certificates.infrastructure.local_folder import extract_local_folder, scan_local_folder

__all__ = ["extract_local_folder", "scan_local_folder"]
