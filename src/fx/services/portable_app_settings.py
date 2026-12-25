"""过渡 Facade：便携配置实现已迁到 :mod:`fx.core.settings.portable_app_settings`。

旧调用方仍可从本模块导入。新代码应直接依赖 Core。
"""

from fx.core.settings.portable_app_settings import (
    PORTABLE_APP_DATA_FILES,
    PREFERENCES_PREFIX,
    SNAPSHOT_DIR_NAME,
    PortableAppSettings,
    apply_portable_files,
    detach_snapshot_from_workspace,
    empty_portable_app_settings,
    is_portable_preference_key,
    read_snapshot_directory,
    snapshot_members,
)

__all__ = [
    "PORTABLE_APP_DATA_FILES",
    "PREFERENCES_PREFIX",
    "SNAPSHOT_DIR_NAME",
    "PortableAppSettings",
    "apply_portable_files",
    "detach_snapshot_from_workspace",
    "empty_portable_app_settings",
    "is_portable_preference_key",
    "read_snapshot_directory",
    "snapshot_members",
]
