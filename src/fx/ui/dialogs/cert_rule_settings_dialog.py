"""全局「证件有效期规则」设置对话框（仅用于「检查证件有效期」扫描）。

与「证件信息提取设置」里的有效期规则分文件保存，互不影响。
表格编辑见 :class:`~fx.ui.dialogs.validity_rules_editor.ValidityRulesEditor`。
"""

from __future__ import annotations

from pathlib import Path

from fx_certscan.rules import RuleSet, load_rules, save_rules
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from fx.ui.dialogs.validity_rules_editor import ValidityRulesEditor
from fx.ui.user_preferences import (
    read_cert_scan_excel_autofit,
    read_cert_scan_include_docx_images,
    write_cert_scan_excel_autofit,
    write_cert_scan_include_docx_images,
)

__all__ = ["CertRuleSettingsDialog", "load_cert_rules", "rules_file_path"]

_RULE_FILE_NAME = "cert_scan_rules.json"
_RULE_EXPORT_FILE_NAME = "cert_scan_rules.xlsx"

_HINT = (
    "本页只影响「检查证件有效期」。按表格从上到下逐条匹配证件识别文本，命中即停止。\n"
    "参保证明会先看纸面上的有效期（验证码、查询码上的日期不算），"
    "已过期则直接判过期；否则按「近几月 + 基准月 + 是否包含本月」核对缴费。\n"
    "「基准月」与「包含本月」是两个独立的轴。默认「扫描当天 + 不包含本月」。\n"
    "未命中任何规则时，取证件上最接近到期的日期。"
    "信息提取用的有效期规则请在「证件信息提取设置」里单独配置。"
)


class CertRuleSettingsDialog(QDialog):
    """编辑「检查证件有效期」使用的全局规则。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("证件有效期规则设置")
        self.setMinimumSize(1280, 600)

        root = QVBoxLayout(self)
        self._editor = ValidityRulesEditor(
            self,
            export_default_name=_RULE_EXPORT_FILE_NAME,
            hint_text=_HINT,
        )
        root.addWidget(self._editor, stretch=1)

        extras = QVBoxLayout()
        docx_row = QHBoxLayout()
        self._include_docx = QCheckBox("同时检查 Word 文档（正文、表格和插入的图片）", self)
        self._include_docx.setToolTip(
            "勾选后，.docx / .docm 按整份判定：正文、缴费月份表格和插入的图片"
            "合并成一条结论。确定后记住这个选项。"
        )
        self._include_docx.setChecked(read_cert_scan_include_docx_images())
        docx_row.addWidget(self._include_docx)
        docx_row.addStretch()
        extras.addLayout(docx_row)

        fit_row = QHBoxLayout()
        self._fit_columns = QCheckBox("输出 Excel 列宽按内容适应", self)
        self._fit_columns.setToolTip(
            "勾选后，检查证件有效期生成的 Excel 按单元格内容调整列宽，"
            "较长的缴费月份不会被固定列宽截断。取消后使用固定列宽。默认勾选。"
        )
        self._fit_columns.setChecked(read_cert_scan_excel_autofit())
        fit_row.addWidget(self._fit_columns)
        fit_row.addStretch()
        extras.addLayout(fit_row)
        root.addLayout(extras)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._editor.load(load_rules(rules_file_path()))

    # 兼容旧测试与内部调用：原先直接挂在对话框上的表格 API 转交给编辑器。
    @property
    def _table(self):  # noqa: ANN202
        return self._editor._table

    @property
    def _warn_days(self):  # noqa: ANN202
        return self._editor._warn_days

    def _load(self, rule_set: RuleSet) -> None:
        self._editor.load(rule_set)

    def _collect(self) -> RuleSet:
        return self._editor.collect()

    def _append_rule(self, rule) -> None:  # noqa: ANN001
        self._editor._append_rule(rule)

    def _remove_selected(self) -> None:
        self._editor._remove_selected()

    def _export_rules(self) -> None:
        self._editor._export_rules()

    def _import_rules(self) -> None:
        self._editor._import_rules()

    def _accept(self) -> None:
        invalid = self._editor.validation_problems()
        if invalid:
            QMessageBox.warning(
                self,
                "规则不完整",
                "下列规则未填写「匹配字符」，会导致该规则匹配全部证件：\n\n"
                + "\n".join(f"　· {name}" for name in invalid),
            )
            return
        rule_set = self._editor.collect()
        try:
            save_rules(rules_file_path(), rule_set)
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        write_cert_scan_include_docx_images(self._include_docx.isChecked())
        write_cert_scan_excel_autofit(self._fit_columns.isChecked())
        self.accept()


def rules_file_path() -> Path:
    """规则文件位置：应用数据目录下 ``cert_scan_rules.json``。"""
    from fx.paths import get_app_data_dir

    return get_app_data_dir() / _RULE_FILE_NAME


def load_cert_rules() -> RuleSet:
    """
    读取「检查证件有效期」当前生效的规则。

    文件不存在或损坏时退回内置默认规则，保证扫描功能始终可用。
    """
    return load_rules(rules_file_path())
