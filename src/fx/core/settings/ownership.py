"""配置与节点扩展字段的所有权规则。

读写入口见 :mod:`fx.core.settings.store` 与 Qt Adapter。
"""

from __future__ import annotations

from enum import StrEnum


class SettingKind(StrEnum):
    """一项配置属于哪一类所有者。"""

    USER = "user"
    WORKSPACE = "workspace"
    FEATURE = "feature"
    VFS = "vfs"


def classify_setting(key: str) -> SettingKind:
    """按键名前缀判断配置归属。"""
    if key.startswith("preferences/") or key.startswith("main_window/"):
        return SettingKind.USER
    if key.startswith("workspace/"):
        return SettingKind.WORKSPACE
    if key.startswith("feature."):
        return SettingKind.FEATURE
    return SettingKind.VFS


def extra_namespace_ok(key: str) -> bool:
    """新增 ``extra`` 字段必须带命名空间，例如 ``crossing_net.span``。

    历史键 ``fx_*`` 与 ``excel_*`` 继续可读，但新写入应使用命名空间。
    """
    if key.startswith(("fx_", "excel_")):
        return True
    return "." in key and not key.startswith(".")
