"""随工作空间备份迁移的应用级配置。Core 实现，不依赖旧 services。

证件规则、生成文档规则、OCR、导航面板等写在应用数据目录或 QSettings 里，
不在工作空间目录中。只打包工作空间目录时这些配置会留在本机。

导出时把它们收进备份里的 ``.fx-app-settings``，导入时再写回。
旧备份没有这个目录时，不改本机已有配置。

不包含窗口几何、授权文件、工作空间注册表。模板库另有自己的快照。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

# 备份包内的目录名。不要放进虚拟目录树，导入后从工作空间目录里拿走。
SNAPSHOT_DIR_NAME = ".fx-app-settings"
_MANIFEST_NAME = "manifest.json"
_FILES_DIR_NAME = "files"
_MANIFEST_VERSION = 1

# QSettings 里「设置」菜单维护的键都以这个前缀开头。
# 新增 preferences/ 键会自动跟着备份走，不必再改打包代码。
PREFERENCES_PREFIX = "preferences/"

# 应用数据目录根上、由设置对话框维护的 JSON。
# 新增同类文件时把文件名加到这里，并在测试里对上路径函数。
PORTABLE_APP_DATA_FILES: tuple[str, ...] = (
    "cert_profiles.json",
    "cert_field_rules.json",
    "cert_extract_rules.json",
    "cert_scan_rules.json",
)

_ALLOWED_FILE_NAMES = frozenset(PORTABLE_APP_DATA_FILES)


@dataclass(frozen=True, slots=True)
class PortableAppSettings:
    """一次可迁移配置的内存快照。

    ``preferences`` 的值是带 ``type`` 的 JSON 对象，便于不依赖 Qt 地写进备份。
    ``files`` 的键是应用数据目录根上的文件名，值是文件字节。
    """

    preferences: dict[str, dict[str, object]]
    files: dict[str, bytes]

    def is_empty(self) -> bool:
        """没有任何已保存的偏好或配置文件。"""
        return not self.preferences and not self.files


def empty_portable_app_settings() -> PortableAppSettings:
    """空快照：导入后会把本机对应配置恢复成「尚未保存过」的默认状态。"""
    return PortableAppSettings(preferences={}, files={})


def is_portable_preference_key(key: str) -> bool:
    """只接受 ``preferences/`` 下的普通键，拒绝路径穿越。"""
    normalized = key.replace("\\", "/").strip()
    if not normalized.startswith(PREFERENCES_PREFIX):
        return False
    rest = normalized[len(PREFERENCES_PREFIX) :]
    if not rest or rest.startswith("/") or ".." in rest.split("/"):
        return False
    return True


def snapshot_members(snapshot: PortableAppSettings) -> list[tuple[str, bytes]]:
    """快照目录内的相对路径和内容，供打进工作空间备份。"""
    file_names = [name for name in snapshot.files if name in _ALLOWED_FILE_NAMES]
    manifest = {
        "version": _MANIFEST_VERSION,
        "preferences": {
            key: value
            for key, value in snapshot.preferences.items()
            if is_portable_preference_key(key) and isinstance(value, dict)
        },
        "files": file_names,
    }
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    members: list[tuple[str, bytes]] = [(_MANIFEST_NAME, payload)]
    for name in file_names:
        members.append((f"{_FILES_DIR_NAME}/{name}", snapshot.files[name]))
    return members


def read_snapshot_directory(directory: Path) -> PortableAppSettings | None:
    """读取已解压的快照目录。目录或清单缺失、损坏时返回 ``None``（调用方应保持本机配置不动）。"""
    manifest_path = directory / _MANIFEST_NAME
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    preferences = data.get("preferences", {})
    if not isinstance(preferences, dict):
        preferences = {}
    cleaned_preferences: dict[str, dict[str, object]] = {}
    for key, value in preferences.items():
        if isinstance(key, str) and isinstance(value, dict) and is_portable_preference_key(key):
            cleaned_preferences[key.replace("\\", "/")] = value
    listed = data.get("files", [])
    files: dict[str, bytes] = {}
    if isinstance(listed, list):
        for name in listed:
            if not isinstance(name, str) or name not in _ALLOWED_FILE_NAMES:
                continue
            blob_path = directory / _FILES_DIR_NAME / name
            if blob_path.is_file():
                try:
                    files[name] = blob_path.read_bytes()
                except OSError:
                    continue
    return PortableAppSettings(preferences=cleaned_preferences, files=files)


def detach_snapshot_from_workspace(extracted_root: Path) -> PortableAppSettings | None:
    """取出并删除工作空间根下的配置快照，避免它留在新工作空间目录里。"""
    directory = extracted_root / SNAPSHOT_DIR_NAME
    if not directory.exists():
        return None
    snapshot = read_snapshot_directory(directory) if directory.is_dir() else None
    shutil.rmtree(directory, ignore_errors=True)
    return snapshot


def apply_portable_files(snapshot: PortableAppSettings, app_data_dir: Path) -> None:
    """把快照里的 JSON 写回应用数据目录。

    清单里没有的允许文件会删掉，这样「备份当时用的是内置默认」也会覆盖本机旧文件。
    """
    app_data_dir.mkdir(parents=True, exist_ok=True)
    for name in PORTABLE_APP_DATA_FILES:
        path = app_data_dir / name
        if name in snapshot.files:
            path.write_bytes(snapshot.files[name])
        elif path.is_file():
            path.unlink()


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
