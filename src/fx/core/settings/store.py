"""设置存储契约。

Core 只认识读写接口，不依赖 Qt。真正的 QSettings 由 Presentation Adapter 提供。
"""

from __future__ import annotations

from typing import Protocol


class SettingsStore(Protocol):
    """跨会话键值存储。方法名与现有偏好模块的调用方式对齐。"""

    def value(self, key: str, defaultValue: object = None) -> object: ...

    def setValue(self, key: str, value: object) -> None: ...

    def remove(self, key: str) -> None: ...

    def sync(self) -> None: ...

    def allKeys(self) -> list[str]: ...


_STORE: SettingsStore | None = None


def set_settings_store(store: SettingsStore | None) -> None:
    """登记当前进程使用的设置存储。传入 ``None`` 时恢复未登记状态。"""
    global _STORE
    _STORE = store


def get_settings_store() -> SettingsStore:
    """返回已登记的设置存储。启动时必须先由 Qt Adapter 登记。"""
    if _STORE is None:
        raise RuntimeError("设置存储尚未登记")
    return _STORE
