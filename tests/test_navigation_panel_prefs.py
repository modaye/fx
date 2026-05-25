"""导航面板快捷项配置读写。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from fx.ui.navigation_panel_prefs import (
    DEFAULT_NAVIGATION_ACTION_IDS,
    NAV_EXPORT_WORKSPACE,
    NAV_IMPORT_DATA,
    NAV_IMPORT_FILES,
    _normalize_action_ids,
    read_navigation_panel_action_ids,
    write_navigation_panel_action_ids,
)


@pytest.fixture
def isolated_nav_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> QSettings:
    ini = tmp_path / "nav_panel.ini"
    store = QSettings(str(ini), QSettings.Format.IniFormat)
    monkeypatch.setattr("fx.ui.navigation_panel_prefs.QSettings", lambda: store)
    return store


def test_default_actions_when_unset(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    assert read_navigation_panel_action_ids() == list(DEFAULT_NAVIGATION_ACTION_IDS)


def test_write_and_read_roundtrip(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    ids = [NAV_IMPORT_FILES, NAV_IMPORT_DATA, NAV_EXPORT_WORKSPACE]
    write_navigation_panel_action_ids(ids)
    assert read_navigation_panel_action_ids() == ids


def test_unknown_ids_filtered(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    write_navigation_panel_action_ids([NAV_IMPORT_FILES, "not_a_real_action", NAV_IMPORT_DATA])
    assert read_navigation_panel_action_ids() == [NAV_IMPORT_FILES, NAV_IMPORT_DATA]


def test_normalize_comma_string() -> None:
    assert _normalize_action_ids("import_files,import_data") == [
        NAV_IMPORT_FILES,
        NAV_IMPORT_DATA,
    ]
