"""「设置」菜单项及其对话框流程。

主窗口只负责提供标题、导航面板和数据表 Tab 的刷新入口；「打开哪个对话框、保存后刷新什么、
提示什么文案」集中在这里，避免主窗口积累一批 ``_on_xxx_settings`` 方法。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtWidgets import QMenu, QWidget

from fx.ui.dialogs.cert_profile_settings_dialog import CertProfileSettingsDialog
from fx.ui.dialogs.cert_rule_settings_dialog import CertRuleSettingsDialog
from fx.features.crossing_net.presentation.settings_dialog import CrossingNetSettingsDialog
from fx.ui.dialogs.document_generation_settings_dialog import (
    DocumentGenerationSettingsDialog,
)
from fx.ui.dialogs.scene_rules_settings_dialog import SceneRulesSettingsDialog
from fx.ui.dialogs.double_pdf_settings_dialog import DoublePdfSettingsDialog
from fx.ui.dialogs.excel_goal_seek_settings_dialog import ExcelGoalSeekSettingsDialog
from fx.ui.dialogs.file_conflict_settings_dialog import FileConflictSettingsDialog
from fx.ui.dialogs.navigation_panel_settings_dialog import NavigationPanelSettingsDialog
from fx.ui.dialogs.ocr_settings_dialog import OcrSettingsDialog
from fx.ui.dialogs.preferences_dialog import PreferencesDialog
from fx.ui.dialogs.system_name_settings_dialog import SystemNameSettingsDialog
from fx.ui.dialogs.template_library_dialog import TemplateLibraryDialog
from fx.ui.dialogs.validity_period_settings_dialog import ValidityPeriodSettingsDialog

if TYPE_CHECKING:
    from fx.ui.components.status_bar import AppStatusBar

_SAVED_TIMEOUT_MS = 2500


class SettingsActionHost(Protocol):
    """设置流程需要的窗口能力。"""

    def widget(self) -> QWidget:
        """对话框父窗口。"""

    @property
    def status_bar(self) -> AppStatusBar:
        """保存成功后的提示。"""

    def apply_main_window_title(self) -> None:
        """系统名称变更后刷新窗口标题与导航面板。"""

    def refresh_navigation_panel_actions(self) -> None:
        """导航面板设置变更后重建快捷卡片。"""

    def refresh_all_spreadsheet_validity_highlights(self) -> None:
        """有效期字符设置变更后重刷已打开的数据表底色。"""

    def refresh_all_spreadsheet_goal_seek_ui(self) -> None:
        """变量求解规则变更后重刷已打开数据表的求解入口。"""

    def refresh_all_spreadsheet_generation_ui(self) -> None:
        """生成文档规则变更后重刷已打开数据表的生成入口。"""


class SettingsActions:
    """菜单里每一项设置动作的落点。"""

    def __init__(self, host: SettingsActionHost) -> None:
        self._host = host

    def add_menu_items(self, menu: QMenu) -> None:
        """把「设置」菜单项绑到本控制器的动作上。"""
        menu.addAction("系统名称配置", self.open_system_name_settings)
        menu.addAction("导航面板设置…", self.open_navigation_panel_settings)
        menu.addSeparator()
        menu.addAction("文件冲突设置…", self.open_file_conflict_settings)
        menu.addAction("模板库设置", self.open_template_library)
        menu.addAction("转换为双层 PDF 设置…", self.open_double_pdf_settings)
        menu.addAction("OCR 模型设置…", self.open_ocr_settings)
        menu.addAction("有效期标识字符设置", self.open_validity_period_settings)
        menu.addAction("证件有效期规则…", self.open_cert_rule_settings)
        menu.addAction("证件信息提取设置…", self.open_cert_profile_settings)
        menu.addAction("生成文档规则…", self.open_document_generation_settings)
        menu.addAction("Excel 变量求解规则…", self.open_excel_goal_seek_settings)
        menu.addAction("跨越封网设置…", self.open_crossing_net_settings)
        menu.addAction("场景规则设置…", self.open_scene_rules_settings)
        menu.addSeparator()
        menu.addAction("导出文件设置…", self.open_preferences)

    def open_system_name_settings(self) -> None:
        """打开系统显示名称配置。"""
        if SystemNameSettingsDialog(self._host.widget()).exec():
            self._host.apply_main_window_title()
            self._host.status_bar.show_info("已保存系统名称", _SAVED_TIMEOUT_MS)

    def open_navigation_panel_settings(self) -> None:
        if NavigationPanelSettingsDialog(self._host.widget()).exec():
            self._host.refresh_navigation_panel_actions()
            self._host.status_bar.show_info("已保存导航面板设置", _SAVED_TIMEOUT_MS)

    def open_preferences(self) -> None:
        """打开导出文件设置（本机另存为行为等）。"""
        if PreferencesDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存导出文件设置", _SAVED_TIMEOUT_MS)

    def open_file_conflict_settings(self) -> None:
        """打开单独的文件冲突策略设置。"""
        if FileConflictSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存文件冲突设置", _SAVED_TIMEOUT_MS)

    def open_template_library(self) -> None:
        """打开应用级模板库管理（增删改模板文件）。"""
        TemplateLibraryDialog(self._host.widget()).exec()

    def open_double_pdf_settings(self) -> None:
        """打开转换为双层 PDF 参数设置。"""
        if DoublePdfSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存转换为双层 PDF 设置", _SAVED_TIMEOUT_MS)

    def open_ocr_settings(self) -> None:
        """打开 OCR 模型（oar tiny/small/medium）全局设置。"""
        if OcrSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存 OCR 模型设置", _SAVED_TIMEOUT_MS)

    def open_validity_period_settings(self) -> None:
        """打开数据表「终止日期」整行底色相关全局设置。"""
        if ValidityPeriodSettingsDialog(self._host.widget()).exec():
            self._host.refresh_all_spreadsheet_validity_highlights()
            self._host.status_bar.show_info("已保存数据表有效期行底色设置", _SAVED_TIMEOUT_MS)

    def open_excel_goal_seek_settings(self) -> None:
        """打开 Excel 单变量求解（Goal Seek）全局正则规则设置。"""
        if ExcelGoalSeekSettingsDialog(self._host.widget()).exec():
            self._host.refresh_all_spreadsheet_goal_seek_ui()
            self._host.status_bar.show_info("已保存 Excel 变量求解规则", _SAVED_TIMEOUT_MS)

    def open_crossing_net_settings(self) -> None:
        """打开跨越封网命名规则与绘制参数。"""
        vfs = None
        model = self._host.vfs_tree_model()
        if model is not None:
            # VfsTreeModel.vfs 是方法，不是属性。
            vfs = model.vfs()
        dialog = CrossingNetSettingsDialog(
            self._host.widget(),
            vfs=vfs,
            on_structure_changed=self._host.refresh_tree if vfs is not None else None,
        )
        if dialog.exec():
            self._host.status_bar.show_info("已保存跨越封网设置", _SAVED_TIMEOUT_MS)
            if vfs is not None:
                self._host.refresh_tree()

    def open_scene_rules_settings(self) -> None:
        """打开通用场景规则（总平面图 / 跨越封网文件夹名）。"""
        if SceneRulesSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info(
                "已保存场景规则；请重新打开相关页签以刷新工具",
                _SAVED_TIMEOUT_MS,
            )

    def open_document_generation_settings(self) -> None:
        """打开批量生成文档的模板列规则设置。"""
        if DocumentGenerationSettingsDialog(self._host.widget()).exec():
            self._host.refresh_all_spreadsheet_generation_ui()
            self._host.status_bar.show_info("已保存生成文档规则", _SAVED_TIMEOUT_MS)

    def open_cert_rule_settings(self) -> None:
        """打开证件图片有效期扫描的全局规则设置。"""
        if CertRuleSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存证件有效期规则", _SAVED_TIMEOUT_MS)

    def open_cert_profile_settings(self) -> None:
        """打开「提取证件信息」的证件类型、列映射、字段规则与有效期判定设置。"""
        if CertProfileSettingsDialog(self._host.widget()).exec():
            self._host.status_bar.show_info("已保存证件类型档案", _SAVED_TIMEOUT_MS)

__all__ = ["SettingsActionHost", "SettingsActions"]
