"""QSettings 的 Presentation Adapter。

界面和 Feature 偏好模块通过 :func:`user_settings` 读写，不再各自构造 ``QSettings``。
测试可以换上临时后端，避免改到本机配置。
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSettings

from fx.core.settings.store import SettingsStore, get_settings_store, set_settings_store

_BACKEND_FACTORY: Callable[[], QSettings] = QSettings


class QtSettingsStore:
    """把 ``QSettings`` 收成 :class:`~fx.core.settings.store.SettingsStore`。

    未指定后端时，每次读写都新建 ``QSettings``，这样测试改默认路径后仍能生效。
    """

    def __init__(self, backend: QSettings | None = None) -> None:
        self._backend = backend

    def _qt(self) -> QSettings:
        return self._backend if self._backend is not None else _BACKEND_FACTORY()

    def value(self, key: str, defaultValue: object = None) -> object:
        return self._qt().value(key, defaultValue)

    def setValue(self, key: str, value: object) -> None:
        self._qt().setValue(key, value)

    def remove(self, key: str) -> None:
        self._qt().remove(key)

    def sync(self) -> None:
        self._qt().sync()

    def allKeys(self) -> list[str]:
        return [str(key) for key in self._qt().allKeys()]


def install_qt_settings_store(*, backend: QSettings | None = None) -> SettingsStore:
    """登记 Qt 设置存储。可重复调用。"""
    store = QtSettingsStore(backend)
    set_settings_store(store)
    return store


def set_qsettings_factory(factory: Callable[[], QSettings] | None) -> None:
    """测试用：替换默认 ``QSettings`` 构造方式，并重新登记存储。"""
    global _BACKEND_FACTORY
    _BACKEND_FACTORY = factory if factory is not None else QSettings
    install_qt_settings_store()


def user_settings() -> SettingsStore:
    """返回当前设置存储。尚未登记时自动装上 Qt 实现。"""
    try:
        return get_settings_store()
    except RuntimeError:
        return install_qt_settings_store()


__all__ = [
    "QtSettingsStore",
    "install_qt_settings_store",
    "set_qsettings_factory",
    "user_settings",
]
