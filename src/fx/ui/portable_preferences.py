"""把 QSettings 里的「设置」偏好收进 / 还原自工作空间备份。

只处理 ``preferences/`` 前缀。窗口几何（``main_window/``）留在本机。
JSON 配置文件的名单见 :data:`fx.core.settings.portable_app_settings.PORTABLE_APP_DATA_FILES`。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fx.paths import get_app_data_dir
from fx.presentation.adapters.qt_settings import user_settings
from fx.core.settings.portable_app_settings import (
    PORTABLE_APP_DATA_FILES,
    PREFERENCES_PREFIX,
    PortableAppSettings,
    apply_portable_files,
    is_portable_preference_key,
)

__all__ = [
    "apply_portable_app_settings",
    "capture_portable_app_settings",
]


def capture_portable_app_settings(app_data_dir: Path | None = None) -> PortableAppSettings:
    """读取当前本机配置，供打进工作空间备份。"""
    root = app_data_dir if app_data_dir is not None else get_app_data_dir()
    settings = user_settings()
    settings.sync()
    preferences: dict[str, dict[str, object]] = {}
    for raw_key in settings.allKeys():
        key = str(raw_key).replace("\\", "/")
        if not is_portable_preference_key(key):
            continue
        encoded = _encode_setting(settings.value(raw_key))
        if encoded is not None:
            preferences[key] = encoded
    files: dict[str, bytes] = {}
    for name in PORTABLE_APP_DATA_FILES:
        path = root / name
        if path.is_file():
            try:
                files[name] = path.read_bytes()
            except OSError:
                continue
    return PortableAppSettings(preferences=preferences, files=files)


def apply_portable_app_settings(
    snapshot: PortableAppSettings,
    app_data_dir: Path | None = None,
) -> None:
    """用备份里的配置覆盖本机 ``preferences/`` 和允许的 JSON 文件。"""
    root = app_data_dir if app_data_dir is not None else get_app_data_dir()
    apply_portable_files(snapshot, root)
    _replace_preferences(snapshot.preferences)


def _encode_setting(value: object) -> dict[str, object] | None:
    """把 QSettings 读出的值收成可放进 JSON 的对象。无法识别的类型跳过。"""
    if isinstance(value, bool):
        return {"type": "bool", "value": value}
    if isinstance(value, int):
        return {"type": "int", "value": value}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "str", "value": value}
    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return {"type": "list", "value": list(value)}
    return None


def _decode_setting(payload: dict[str, object]) -> Any:
    """还原 :func:`_encode_setting` 写出的对象。类型不明时按字符串处理。"""
    kind = payload.get("type")
    value = payload.get("value")
    if kind == "bool" and isinstance(value, bool):
        return value
    if kind == "int" and isinstance(value, int) and not isinstance(value, bool):
        return value
    if kind == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if kind == "list" and isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return str(value)


def _replace_preferences(encoded: dict[str, dict[str, object]]) -> None:
    """整组替换 ``preferences/``，使备份里没保存过的项回到程序默认。"""
    settings = user_settings()
    for raw_key in list(settings.allKeys()):
        key = str(raw_key).replace("\\", "/")
        if key.startswith(PREFERENCES_PREFIX):
            settings.remove(raw_key)
    for key, payload in encoded.items():
        if not is_portable_preference_key(key) or not isinstance(payload, dict):
            continue
        settings.setValue(key, _decode_setting(payload))
    settings.sync()
