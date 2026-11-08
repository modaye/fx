"""
本机导入路径过滤。

规则放在领域模块里，这里保留原来的导入路径，避免界面和测试一起改。
"""

from __future__ import annotations

from fx.domain.local_import import should_skip_local_import_filename

__all__ = ["should_skip_local_import_filename"]
