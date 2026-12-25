"""工作空间备份应带走应用级设置，而不是只带走工作空间目录。"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings

from fx.domain.generation_rules import DocumentGenerationRule
from fx.persistence.session import init_catalog_db, init_registry_db
from fx.core.settings.portable_app_settings import (
    PORTABLE_APP_DATA_FILES,
    SNAPSHOT_DIR_NAME,
    empty_portable_app_settings,
)
from fx.core.workspace.registry import export_workspace_to_zip, import_workspace_from_zip
from fx.ui.portable_preferences import apply_portable_app_settings, capture_portable_app_settings
from fx.ui.user_preferences import (
    DEFAULT_SYSTEM_TITLE,
    read_cert_extract_excel_autofit,
    read_document_generation_rules,
    read_system_title,
    write_cert_extract_excel_autofit,
    write_document_generation_rules,
    write_system_title,
)


@pytest.fixture
def isolated_qsettings(tmp_path, qapp):  # noqa: ARG001
    """把 QSettings 指到临时 ini，避免测试改到本机注册表。"""
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path))
    yield
    settings = QSettings()
    settings.clear()
    settings.sync()


def _workspace(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    root.mkdir()
    init_catalog_db(root)
    return root


def test_known_cert_setting_files_travel_with_the_workspace() -> None:
    """证件相关 JSON 都在可迁移名单里。新增同类文件时这个断言会失败。"""
    from fx.ui.dialogs.cert_field_rule_editor import field_rules_file_path
    from fx.ui.dialogs.cert_profile_settings_dialog import (
        extract_rules_file_path,
        profiles_file_path,
    )
    from fx.ui.dialogs.cert_rule_settings_dialog import rules_file_path

    names = {
        field_rules_file_path().name,
        extract_rules_file_path().name,
        profiles_file_path().name,
        rules_file_path().name,
    }
    assert names == set(PORTABLE_APP_DATA_FILES)


def test_archive_roundtrips_settings_outside_the_workspace(
    tmp_path: Path,
    isolated_qsettings,  # noqa: ARG001
) -> None:
    """证件档案、生成规则和其它 preferences 随备份走；窗口几何不走。"""
    source_app = tmp_path / "source-app"
    source_app.mkdir()
    (source_app / "cert_profiles.json").write_text('{"kinds":["建造师"]}', encoding="utf-8")
    (source_app / "cert_extract_rules.json").write_text('{"rules":[]}', encoding="utf-8")
    (source_app / "cert_field_rules.json").write_text('{"fields":[]}', encoding="utf-8")
    write_document_generation_rules(
        [
            DocumentGenerationRule(
                id="bid-rule",
                label="投标专用",
                header_pattern=r"^投标模板$",
                filename_header_pattern=r"^成果文件名$",
            )
        ]
    )
    write_cert_extract_excel_autofit(False)
    QSettings().setValue("main_window/geometry", "local-window")

    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(
        _workspace(tmp_path, "ws"),
        archive,
        template_library_root=tmp_path / "empty-library",
        portable_settings=capture_portable_app_settings(source_app),
    )
    with zipfile.ZipFile(archive, "r") as zipped:
        names = zipped.namelist()
    assert any(name.endswith(f"{SNAPSHOT_DIR_NAME}/manifest.json") for name in names)
    assert any(name.endswith("cert_profiles.json") for name in names)
    assert not any("main_window" in name for name in names)

    write_system_title("导入前的本机名称")
    write_cert_extract_excel_autofit(True)
    QSettings().remove("preferences/document_generation_rules")

    dest_app = tmp_path / "dest-app"
    init_registry_db(dest_app)
    (dest_app / "cert_profiles.json").write_text("旧档案", encoding="utf-8")
    (dest_app / "cert_scan_rules.json").write_text("旧扫描规则", encoding="utf-8")
    holder: list = []
    summary = import_workspace_from_zip(
        dest_app,
        archive,
        "导入后的空间",
        template_library_root=tmp_path / "dest-library",
        portable_settings_out=holder,
    )
    assert len(holder) == 1
    apply_portable_app_settings(holder[0], dest_app)

    assert json.loads((dest_app / "cert_profiles.json").read_text(encoding="utf-8")) == {"kinds": ["建造师"]}
    assert (dest_app / "cert_extract_rules.json").read_text(encoding="utf-8") == '{"rules":[]}'
    assert (dest_app / "cert_field_rules.json").read_text(encoding="utf-8") == '{"fields":[]}'
    assert not (dest_app / "cert_scan_rules.json").exists()
    assert not (Path(summary.root_path) / SNAPSHOT_DIR_NAME).exists()
    assert read_cert_extract_excel_autofit() is False
    assert [rule.label for rule in read_document_generation_rules()] == ["投标专用"]
    assert QSettings().value("main_window/geometry") == "local-window"
    assert read_system_title() == DEFAULT_SYSTEM_TITLE


def test_old_archive_without_settings_snapshot_leaves_local_config(
    tmp_path: Path,
    isolated_qsettings,  # noqa: ARG001
) -> None:
    """没有配置快照的旧备份不能清掉这台机器上的设置。"""
    app_data = tmp_path / "app"
    init_registry_db(app_data)
    (app_data / "cert_profiles.json").write_text("留在本机", encoding="utf-8")
    write_system_title("本机名称")

    archive = tmp_path / "old.tplx"
    export_workspace_to_zip(
        _workspace(tmp_path, "old-ws"),
        archive,
        template_library_root=tmp_path / "empty-library",
    )
    with zipfile.ZipFile(archive, "r") as zipped:
        assert not any(SNAPSHOT_DIR_NAME in name for name in zipped.namelist())

    import_workspace_from_zip(
        app_data,
        archive,
        "旧备份",
        template_library_root=tmp_path / "library",
    )
    assert (app_data / "cert_profiles.json").read_text(encoding="utf-8") == "留在本机"
    assert read_system_title() == "本机名称"


def test_empty_snapshot_restores_builtin_defaults(
    tmp_path: Path,
    isolated_qsettings,  # noqa: ARG001
) -> None:
    """备份当时没有自定义项时，导入后本机对应配置回到默认。"""
    app_data = tmp_path / "app"
    init_registry_db(app_data)
    (app_data / "cert_profiles.json").write_text("应被清掉", encoding="utf-8")
    write_system_title("应被清掉")

    archive = tmp_path / "defaults.tplx"
    export_workspace_to_zip(
        _workspace(tmp_path, "default-ws"),
        archive,
        template_library_root=tmp_path / "empty-library",
        portable_settings=empty_portable_app_settings(),
    )
    holder: list = []
    import_workspace_from_zip(
        app_data,
        archive,
        "默认配置",
        template_library_root=tmp_path / "library",
        portable_settings_out=holder,
    )
    apply_portable_app_settings(holder[0], app_data)
    assert not (app_data / "cert_profiles.json").exists()
    assert read_system_title() == DEFAULT_SYSTEM_TITLE
