"""导航面板快捷项配置读写。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from fx.ui.navigation_panel_prefs import (
    DEFAULT_NAVIGATION_ACTION_IDS,
    NAV_CERT_INFO,
    NAV_CERT_SCAN,
    NAV_EXPORT_WORKSPACE,
    NAV_IMPORT_DATA,
    NAV_IMPORT_FILES,
    NAV_IMPORT_FOLDER,
    NAV_MERGE_DOCX,
    NAV_MERGE_PDF,
    NAV_REFRESH_TREE,
    NAV_WORD_TO_DOUBLE_PDF,
    NAV_WORD_TO_PDF,
    _normalize_action_ids,
    read_navigation_panel_action_ids,
    write_navigation_panel_action_ids,
)


@pytest.fixture
def isolated_nav_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> QSettings:
    ini = tmp_path / "nav_panel.ini"
    store = QSettings(str(ini), QSettings.Format.IniFormat)
    from fx.presentation.adapters.qt_settings import QtSettingsStore

    monkeypatch.setattr("fx.ui.navigation_panel_prefs.user_settings", lambda: QtSettingsStore(store))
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


def test_legacy_default_gains_cert_actions_once(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    """以前保存的默认导航会补上证件两项；用户随后取消勾选不会被加回来。"""
    legacy = [
        NAV_IMPORT_FILES,
        NAV_IMPORT_FOLDER,
        NAV_REFRESH_TREE,
        NAV_WORD_TO_PDF,
        NAV_WORD_TO_DOUBLE_PDF,
        NAV_MERGE_DOCX,
        NAV_MERGE_PDF,
    ]
    isolated_nav_settings.setValue("preferences/navigation_panel_actions", ",".join(legacy))

    assert read_navigation_panel_action_ids() == legacy + [NAV_CERT_SCAN, NAV_CERT_INFO]

    write_navigation_panel_action_ids(legacy)
    assert NAV_CERT_SCAN not in read_navigation_panel_action_ids()


def test_customized_nav_also_gains_cert_actions_once(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    """用户已加过数据源等工作项时，仍应补上证件两项并默认展示。"""
    custom = [
        NAV_IMPORT_FILES,
        NAV_IMPORT_FOLDER,
        NAV_REFRESH_TREE,
        NAV_IMPORT_DATA,
        NAV_EXPORT_WORKSPACE,
        NAV_WORD_TO_PDF,
        NAV_WORD_TO_DOUBLE_PDF,
        NAV_MERGE_DOCX,
        NAV_MERGE_PDF,
    ]
    isolated_nav_settings.setValue("preferences/navigation_panel_actions", ",".join(custom))

    assert read_navigation_panel_action_ids() == custom + [NAV_CERT_SCAN, NAV_CERT_INFO]


def test_v2_promotes_even_if_old_flag_already_set(isolated_nav_settings: QSettings) -> None:  # noqa: ARG001
    """旧版升级打过标但未补证件入口的配置，v2 仍应补上一次。"""
    custom = [NAV_IMPORT_FILES, NAV_IMPORT_DATA, NAV_WORD_TO_PDF]
    isolated_nav_settings.setValue("preferences/navigation_panel_actions", ",".join(custom))
    isolated_nav_settings.setValue("preferences/navigation_panel_cert_promoted", "1")

    assert read_navigation_panel_action_ids() == custom + [NAV_CERT_SCAN, NAV_CERT_INFO]
    write_navigation_panel_action_ids(custom)
    assert NAV_CERT_SCAN not in read_navigation_panel_action_ids()


def test_normalize_comma_string() -> None:
    assert _normalize_action_ids("import_files,import_data") == [
        NAV_IMPORT_FILES,
        NAV_IMPORT_DATA,
    ]
