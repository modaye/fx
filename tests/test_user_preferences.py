"""QSettings 用户偏好读写测试。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QSettings

from fx.ui.user_preferences import (
    DEFAULT_NAVIGATION_SUBTITLE,
    DEFAULT_OCR_MODEL,
    DEFAULT_SYSTEM_TITLE,
    OCR_MODEL_MEDIUM,
    OCR_MODEL_SMALL,
    apply_ocr_engine_preferences,
    format_main_window_title,
    normalize_ocr_model,
    read_cert_extract_excel_autofit,
    read_cert_result_reveal_in_explorer,
    read_cert_scan_excel_autofit,
    read_navigation_subtitle,
    read_ocr_model,
    read_system_title,
    write_cert_extract_excel_autofit,
    write_cert_result_reveal_in_explorer,
    write_cert_scan_excel_autofit,
    write_navigation_subtitle,
    write_ocr_model,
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


class TestOcrModelPreferences:
    def test_default_is_small(self, isolated_qsettings) -> None:
        assert DEFAULT_OCR_MODEL == "small"
        assert read_ocr_model() == "small"
        assert normalize_ocr_model("bogus") == "small"

    def test_write_and_read_roundtrip(self, isolated_qsettings, monkeypatch) -> None:
        calls: list[tuple[str, str]] = []

        def _fake_configure(*, backend: str | None = None, oar_size: str | None = None) -> None:
            calls.append((str(backend), str(oar_size)))

        monkeypatch.setattr("layer.ocr.engine.configure_ocr", _fake_configure)
        write_ocr_model(OCR_MODEL_MEDIUM)
        assert read_ocr_model() == OCR_MODEL_MEDIUM
        assert calls == [("oar", OCR_MODEL_MEDIUM)]

        write_ocr_model(OCR_MODEL_SMALL)
        assert read_ocr_model() == OCR_MODEL_SMALL

    def test_apply_preferences_pushes_oar_and_size(self, isolated_qsettings, monkeypatch) -> None:
        calls: list[tuple[str, str]] = []

        def _fake_configure(*, backend: str | None = None, oar_size: str | None = None) -> None:
            calls.append((str(backend), str(oar_size)))

        monkeypatch.setattr("layer.ocr.engine.configure_ocr", _fake_configure)
        write_ocr_model(OCR_MODEL_SMALL)
        calls.clear()
        apply_ocr_engine_preferences()
        assert calls == [("oar", OCR_MODEL_SMALL)]


class TestCertResultRevealPreference:
    def test_defaults_to_on_and_can_be_turned_off(self, isolated_qsettings) -> None:
        assert read_cert_result_reveal_in_explorer() is True
        write_cert_result_reveal_in_explorer(False)
        assert read_cert_result_reveal_in_explorer() is False


class TestCertExcelAutofitPreferences:
    def test_both_default_on_and_roundtrip(self, isolated_qsettings) -> None:
        assert read_cert_scan_excel_autofit() is True
        assert read_cert_extract_excel_autofit() is True
        write_cert_scan_excel_autofit(False)
        write_cert_extract_excel_autofit(False)
        assert read_cert_scan_excel_autofit() is False
        assert read_cert_extract_excel_autofit() is False
        write_cert_scan_excel_autofit(True)
        assert read_cert_scan_excel_autofit() is True
        assert read_cert_extract_excel_autofit() is False
