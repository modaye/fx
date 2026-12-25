"""Qt 设置 Adapter。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings

from fx.core.settings.store import get_settings_store, set_settings_store
from fx.presentation.adapters.qt_settings import QtSettingsStore, install_qt_settings_store, user_settings


def test_user_settings_roundtrip(tmp_path: Path) -> None:
    backend = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    previous = None
    try:
        previous = get_settings_store()
    except RuntimeError:
        previous = None
    try:
        install_qt_settings_store(backend=backend)
        user_settings().setValue("preferences/demo", "ok")
        user_settings().sync()
        assert user_settings().value("preferences/demo") == "ok"
        assert "preferences/demo" in user_settings().allKeys()
        user_settings().remove("preferences/demo")
        assert user_settings().value("preferences/demo") is None
    finally:
        set_settings_store(previous)


def test_qt_settings_store_wraps_backend(tmp_path: Path) -> None:
    backend = QSettings(str(tmp_path / "wrap.ini"), QSettings.Format.IniFormat)
    store = QtSettingsStore(backend)
    store.setValue("main_window/geometry", "g")
    assert store.value("main_window/geometry") == "g"
