"""设置所有权分类与存储契约。"""

from fx.core.settings.ownership import SettingKind, classify_setting, extra_namespace_ok
from fx.core.settings.store import SettingsStore, get_settings_store, set_settings_store

__all__ = [
    "SettingKind",
    "SettingsStore",
    "classify_setting",
    "extra_namespace_ok",
    "get_settings_store",
    "set_settings_store",
]
