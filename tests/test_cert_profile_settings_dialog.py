"""「证件信息提取设置」对话框：加载、收集、校验与持久化。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtWidgets import QApplication

from fx.ui.dialogs import cert_field_rule_editor as rules_mod
from fx.ui.dialogs import cert_profile_settings_dialog as dlg_mod
from fx_certscan.cert_profile import CertColumn, CertProfile, ProfileSet, builtin_profiles
from fx_certscan.field_rules import load_field_rules
from fx_certscan.fields import field_label
from fx_certscan.profile_excel import profile_set_to_bytes, read_profile_set


@pytest.fixture(autouse=True)
def _isolate_profiles_file(tmp_path: Path):
    """把档案和字段规则都重定向到临时目录，避免污染真实配置。"""
    target = tmp_path / "cert_profiles.json"
    rules = tmp_path / "cert_field_rules.json"
    with (
        patch.object(dlg_mod, "profiles_file_path", return_value=target),
        patch.object(dlg_mod, "field_rules_file_path", return_value=rules),
        patch.object(rules_mod, "field_rules_file_path", return_value=rules),
    ):
        yield target


@pytest.fixture(autouse=True)
def _isolate_extract_autofit():
    """列宽开关不要写进本机设置。"""
    with (
        patch.object(dlg_mod, "read_cert_extract_excel_autofit", return_value=True),
        patch.object(dlg_mod, "write_cert_extract_excel_autofit") as write_fit,
    ):
        yield write_fit


def _make_dialog(qapp: QApplication) -> dlg_mod.CertProfileSettingsDialog:
    return dlg_mod.CertProfileSettingsDialog()


class TestLoad:
    def test_shows_builtin_profiles(self, qapp: QApplication) -> None:
        """首次打开时展示内置类型。"""
        dialog = _make_dialog(qapp)
        try:
            names = [
                dialog._profile_table.item(row, 0).text()
                for row in range(dialog._profile_table.rowCount())
            ]
            assert "建造师证" in names
            assert "通用" in names
        finally:
            dialog.deleteLater()

    def test_selecting_profile_loads_its_columns(self, qapp: QApplication) -> None:
        """切到身份证时，右侧显示它的 7 列。"""
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "身份证")
            dialog._profile_table.selectRow(row)
            dialog._on_profile_selected()

            assert dialog._column_table.rowCount() == 7
            assert dialog._column_table.item(0, 0).text() == "姓名"
        finally:
            dialog.deleteLater()

    def test_generic_row_is_marked(self, qapp: QApplication) -> None:
        """兜底类型在界面上给出提示，避免用户误以为它靠关键词命中。"""
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "通用")
            tooltip = dialog._profile_table.item(row, 0).toolTip()
            assert "兜底" in tooltip
        finally:
            dialog.deleteLater()


class TestCollect:
    def test_collect_roundtrips_loaded_profiles(self, qapp: QApplication) -> None:
        """不改动时，收集结果与加载的内置档案等价。"""
        dialog = _make_dialog(qapp)
        try:
            collected = dialog._collect()
            keys = [profile.key for profile in collected.profiles]
            assert keys == [profile.key for profile in builtin_profiles()]
            builder = collected.by_key("builder")
            assert builder is not None
            assert len(builder.columns) == 12
        finally:
            dialog.deleteLater()

    def test_editing_keywords_is_collected(self, qapp: QApplication) -> None:
        """用户改写关键词后要生效。"""
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "建造师证")
            dialog._profile_table.selectRow(row)
            dialog._profile_table.item(row, 1).setText("一级建造师、二级建造师")

            profile = dialog._collect().by_key("builder")

            assert profile.keywords == ("一级建造师", "二级建造师")
        finally:
            dialog.deleteLater()

    def test_editing_column_header_is_collected(self, qapp: QApplication) -> None:
        """改列名后导出表头随之变化。"""
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            dialog._column_table.item(0, 0).setText("持证人")

            profile = dialog._collect().by_key("id_card")

            assert profile.columns[0].header == "持证人"
        finally:
            dialog.deleteLater()

    def test_disabled_profile_is_collected(self, qapp: QApplication) -> None:
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "质检员证")
            dialog._profile_table.item(row, 3).setCheckState(
                __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.CheckState.Unchecked
            )

            profile = dialog._collect().by_key("inspector")

            assert profile.enabled is False
        finally:
            dialog.deleteLater()


class TestEditing:
    def test_add_and_remove_profile(self, qapp: QApplication) -> None:
        dialog = _make_dialog(qapp)
        try:
            before = dialog._profile_table.rowCount()
            dialog._add_profile()
            assert dialog._profile_table.rowCount() == before + 1

            dialog._remove_profile()
            assert dialog._profile_table.rowCount() == before
        finally:
            dialog.deleteLater()

    def test_generic_profile_cannot_be_removed(
        self, qapp: QApplication
    ) -> None:
        """兜底类型删掉后材料将无处归类，因此禁止删除。"""
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "通用"))
            with patch.object(dlg_mod.QMessageBox, "information") as info:
                dialog._remove_profile()

            assert info.called
            assert any(
                dialog._profile_table.item(row, 0).text() == "通用"
                for row in range(dialog._profile_table.rowCount())
            )
        finally:
            dialog.deleteLater()

    def test_move_profile_up_changes_order(self, qapp: QApplication) -> None:
        """上移会改变分类优先级顺序。"""
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "身份证")
            dialog._profile_table.selectRow(row)
            dialog._move_profile(-1)

            assert dialog._profile_table.item(row - 1, 0).text() == "身份证"
        finally:
            dialog.deleteLater()

    def test_add_and_remove_column(self, qapp: QApplication) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            before = dialog._column_table.rowCount()

            dialog._add_column()
            assert dialog._column_table.rowCount() == before + 1

            dialog._column_table.selectRow(before)
            dialog._remove_column()
            assert dialog._column_table.rowCount() == before
        finally:
            dialog.deleteLater()

    def test_column_defaults_to_name_field(self, qapp: QApplication) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            dialog._add_column()

            last = dialog._column_table.rowCount() - 1
            assert dialog._column_table.item(last, 0).text() == field_label("name")
        finally:
            dialog.deleteLater()

    def test_move_column_up(self, qapp: QApplication) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            dialog._column_table.selectRow(1)

            dialog._move_column(-1)

            assert dialog._column_table.item(0, 0).text() == "性别"
        finally:
            dialog.deleteLater()


class TestValidation:
    def test_accept_saves_profiles(self, qapp: QApplication, _isolate_profiles_file: Path) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._accept()

            assert _isolate_profiles_file.is_file()
            restored = ProfileSet.from_json(
                _isolate_profiles_file.read_text(encoding="utf-8")
            )
            assert restored.by_key("builder") is not None
        finally:
            dialog.deleteLater()

    def test_accept_saves_field_synonym(
        self, qapp: QApplication, _isolate_profiles_file: Path
    ) -> None:
        """字段提取规则页上改的同义词会随确定一起保存。"""
        dialog = _make_dialog(qapp)
        try:
            table = dialog._field_editor._table
            for row in range(table.rowCount()):
                if table.item(row, 0).text() == "name":
                    table.item(row, 3).setText("持证人、人员姓名")
                    break
            dialog._accept()
        finally:
            dialog.deleteLater()

        rules = load_field_rules(_isolate_profiles_file.parent / "cert_field_rules.json")
        assert "人员姓名" in rules.as_registry()["name"].synonyms

    def test_profile_without_keywords_is_rejected(
        self, qapp: QApplication, _isolate_profiles_file: Path
    ) -> None:
        """具体类型没有关键词就永远命中不到，保存前拦下来。"""
        dialog = _make_dialog(qapp)
        try:
            row = _profile_row(dialog, "建造师证")
            dialog._profile_table.selectRow(row)
            dialog._profile_table.item(row, 1).setText("")

            with patch.object(dlg_mod.QMessageBox, "warning") as warn:
                dialog._accept()

            assert warn.called
            assert not _isolate_profiles_file.exists()
        finally:
            dialog.deleteLater()

    def test_duplicate_headers_are_rejected(
        self, qapp: QApplication, _isolate_profiles_file: Path
    ) -> None:
        """列名重复会让同一字段写两列。"""
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            dialog._column_table.item(1, 0).setText(
                dialog._column_table.item(0, 0).text()
            )

            with patch.object(dlg_mod.QMessageBox, "warning") as warn:
                dialog._accept()

            assert warn.called
            assert "重复" in warn.call_args[0][2]
        finally:
            dialog.deleteLater()

    def test_profile_without_columns_is_rejected(
        self, qapp: QApplication, _isolate_profiles_file: Path
    ) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.selectRow(_profile_row(dialog, "身份证"))
            dialog._on_profile_selected()
            dialog._column_table.setRowCount(0)

            with patch.object(dlg_mod.QMessageBox, "warning") as warn:
                dialog._accept()

            assert warn.called
            assert not _isolate_profiles_file.exists()
        finally:
            dialog.deleteLater()

    def test_validate_flags_missing_generic(self) -> None:
        """没有兜底类型时材料无处归类。"""
        profiles = [
            CertProfile(
                key="x",
                name="X",
                columns=(CertColumn(header="姓名", field_key="name"),),
                keywords=("甲",),
            )
        ]
        problems = dlg_mod._validate(ProfileSet(profiles=profiles))
        # ProfileSet 会自动补兜底，因此这里应当没有问题
        assert not any("通用" in text for text in problems)


class TestImportExport:
    def test_import_json_loads_profiles(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        source = tmp_path / "profiles.json"
        source.write_text(
            ProfileSet(
                profiles=[
                    CertProfile(
                        key="custom",
                        name="自定义证",
                        columns=(CertColumn(header="姓名", field_key="name"),),
                        keywords=("自定义",),
                    )
                ]
            ).to_json(),
            encoding="utf-8",
        )

        dialog = _make_dialog(qapp)
        try:
            with patch.object(
                dlg_mod.QFileDialog, "getOpenFileName", return_value=(str(source), "")
            ):
                dialog._import_profiles()

            names = [
                dialog._profile_table.item(row, 0).text()
                for row in range(dialog._profile_table.rowCount())
            ]
            assert "自定义证" in names
        finally:
            dialog.deleteLater()

    def test_import_bad_file_warns(self, qapp: QApplication, tmp_path: Path) -> None:
        broken = tmp_path / "bad.json"
        broken.write_text("{not json", encoding="utf-8")

        dialog = _make_dialog(qapp)
        try:
            with patch.object(
                dlg_mod.QFileDialog, "getOpenFileName", return_value=(str(broken), "")
            ), patch.object(dlg_mod.QMessageBox, "warning") as warn:
                dialog._import_profiles()

            assert warn.called
        finally:
            dialog.deleteLater()

    def test_export_writes_xlsx(self, qapp: QApplication, tmp_path: Path) -> None:
        target = tmp_path / "out.xlsx"
        dialog = _make_dialog(qapp)
        try:
            with patch.object(
                dlg_mod.QFileDialog, "getSaveFileName", return_value=(str(target), "")
            ), patch.object(dlg_mod.QMessageBox, "information"):
                dialog._export_profiles()

            assert target.is_file()
            restored = read_profile_set(target).profile_set
            assert restored.by_key("builder") is not None
        finally:
            dialog.deleteLater()

    def test_import_xlsx_loads_profiles(
        self, qapp: QApplication, tmp_path: Path
    ) -> None:
        source = tmp_path / "profiles.xlsx"
        source.write_bytes(
            profile_set_to_bytes(
                ProfileSet(
                    profiles=[
                        CertProfile(
                            key="custom",
                            name="表格类型",
                            columns=(CertColumn(header="姓名", field_key="name"),),
                            keywords=("表格",),
                        )
                    ]
                )
            )
        )

        dialog = _make_dialog(qapp)
        try:
            with patch.object(
                dlg_mod.QFileDialog, "getOpenFileName", return_value=(str(source), "")
            ):
                dialog._import_profiles()

            names = [
                dialog._profile_table.item(row, 0).text()
                for row in range(dialog._profile_table.rowCount())
            ]
            assert "表格类型" in names
        finally:
            dialog.deleteLater()

    def test_reset_restores_builtin(
        self, qapp: QApplication
    ) -> None:
        dialog = _make_dialog(qapp)
        try:
            dialog._profile_table.item(0, 0).setText("被改过")
            with patch.object(
                dlg_mod.QMessageBox,
                "question",
                return_value=__import__(
                    "PySide6.QtWidgets", fromlist=["QMessageBox"]
                ).QMessageBox.StandardButton.Yes,
            ):
                dialog._reset_defaults()

            assert dialog._profile_table.item(0, 0).text() == "建造师证"
        finally:
            dialog.deleteLater()


def test_excel_autofit_option_defaults_on_and_is_saved(
    qapp: QApplication,
    _isolate_extract_autofit,
) -> None:
    """「列宽按内容适应」默认勾选，取消后点确定会记住。"""
    dialog = _make_dialog(qapp)
    try:
        assert dialog._fit_columns.isChecked()
        assert dialog._fit_columns.text() == "输出 Excel 列宽按内容适应"
        dialog._fit_columns.setChecked(False)
        dialog._accept()
        _isolate_extract_autofit.assert_called_once_with(False)
    finally:
        dialog.deleteLater()


def _profile_row(dialog: dlg_mod.CertProfileSettingsDialog, name: str) -> int:
    """按类型名找行号。"""
    for row in range(dialog._profile_table.rowCount()):
        if dialog._profile_table.item(row, 0).text() == name:
            return row
    raise AssertionError(f"没有找到类型「{name}」")
