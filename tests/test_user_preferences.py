"""QSettings 用户偏好读写测试。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QSettings

from fx.ui.user_preferences import (
    DEFAULT_NAVIGATION_SUBTITLE,
    DEFAULT_SYSTEM_TITLE,
    format_main_window_title,
    read_navigation_subtitle,
    read_system_title,
    write_navigation_subtitle,
    write_system_title,
)


@pytest.fixture
def isolated_qsettings(tmp_path, qapp):  # noqa: ARG001
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    s = QSettings()
    s.clear()
    s.sync()


class TestSystemTitlePreferences:
    def test_default_system_title(self, isolated_qsettings) -> None:
        assert read_system_title() == DEFAULT_SYSTEM_TITLE

    def test_write_and_read_system_title(self, isolated_qsettings) -> None:
        write_system_title("自定义项目名")
        assert read_system_title() == "自定义项目名"

    def test_empty_write_restores_default(self, isolated_qsettings) -> None:
        write_system_title("临时")
        write_system_title("   ")
        assert read_system_title() == DEFAULT_SYSTEM_TITLE

    def test_format_main_window_title_with_workspace(self, isolated_qsettings) -> None:
        write_system_title("我的系统")
        assert format_main_window_title(workspace_display="演示空间") == "我的系统 — 演示空间"


class TestNavigationSubtitlePreferences:
    def test_default_navigation_subtitle(self, isolated_qsettings) -> None:
        assert read_navigation_subtitle() == DEFAULT_NAVIGATION_SUBTITLE

    def test_write_and_read_navigation_subtitle(self, isolated_qsettings) -> None:
        write_navigation_subtitle("自定义 · 副标题")
        assert read_navigation_subtitle() == "自定义 · 副标题"

    def test_empty_write_restores_default_subtitle(self, isolated_qsettings) -> None:
        write_navigation_subtitle("临时")
        write_navigation_subtitle("   ")
        assert read_navigation_subtitle() == DEFAULT_NAVIGATION_SUBTITLE
