"""「证件信息提取设置」：维护证件类型、列映射、字段提取规则与有效期判定。

三个页：

- 「证件类型与列」：类型名、匹配关键词、列（列名、字段键、列宽）；
- 「字段提取规则」：显示名、取值方式、同义词；
- 「有效期判定规则」：与「检查证件有效期」同款可编辑规则，但单独存一份配置。

类型档案见 :mod:`fx_certscan.cert_profile`，字段规则见 :mod:`fx_certscan.field_rules`，
有效期规则见 :mod:`fx_certscan.rules`。
"""

from __future__ import annotations

from pathlib import Path

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fx.ui.dialogs.cert_field_rule_editor import (
    FieldRuleEditor,
    field_rules_file_path,
    load_cert_field_rules,
)
from fx.ui.dialogs.validity_rules_editor import ValidityRulesEditor
from fx.ui.user_preferences import (
    read_cert_extract_excel_autofit,
    write_cert_extract_excel_autofit,
)
from fx_certscan.field_rules import save_field_rules
from fx_certscan.cert_profile import (
    CertColumn,
    CertProfile,
    ProfileSet,
    builtin_profiles,
    load_profiles,
    save_profiles,
)
from fx_certscan.profile_excel import (
    ProfileExcelError,
    read_profile_set,
    write_profile_set,
)
from fx_certscan.fields import FIELD_REGISTRY, field_label
from fx_certscan.rules import RuleSet, load_rules, save_rules

__all__ = [
    "CertProfileSettingsDialog",
    "extract_rules_file_path",
    "field_rules_file_path",
    "load_cert_extract_rules",
    "profiles_file_path",
]


_PROFILE_FILE_NAME = "cert_profiles.json"
_PROFILE_EXPORT_FILE_NAME = "证件类型档案.xlsx"
"""「导出…」对话框里的默认文件名。生效中的档案仍存在 JSON 里。"""

_EXTRACT_RULE_FILE_NAME = "cert_extract_rules.json"
_EXTRACT_RULE_EXPORT_FILE_NAME = "证件提取有效期规则.xlsx"

_VALIDITY_HINT = (
    "本页只影响「提取证件信息」报表里的状态 / 到期日 / 剩余天数，"
    "与菜单「证件有效期规则…」（检查扫描）互不影响，可分别配置。\n"
    "例如：质检员证可改成发证日 + 3 年，不必改检查扫描那一套。"
    "参保证明、职称永久、质检员年限等都可在此直接改，无需动代码。"
)


def profiles_file_path() -> Path:
    """档案文件位置：应用数据目录下 ``cert_profiles.json``。"""
    from fx.paths import get_app_data_dir

    return get_app_data_dir() / _PROFILE_FILE_NAME


def extract_rules_file_path() -> Path:
    """提取功能专用的有效期规则文件（与扫描规则分文件）。"""
    from fx.paths import get_app_data_dir

    return get_app_data_dir() / _EXTRACT_RULE_FILE_NAME


def load_cert_extract_rules() -> RuleSet:
    """读取「提取证件信息」使用的有效期规则；缺失时退回内置默认。"""
    return load_rules(extract_rules_file_path())


class CertProfileSettingsDialog(QDialog):
    """编辑证件类型档案与每个类型的列映射。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("证件信息提取设置")
        self.setMinimumSize(1000, 620)

        self._profiles: list[CertProfile] = list(builtin_profiles())

        root = QVBoxLayout(self)
        root.addWidget(self._build_hint())

        self._field_editor = FieldRuleEditor(self)
        self._field_editor.load_rules(load_cert_field_rules())
        self._validity_editor = ValidityRulesEditor(
            self,
            export_default_name=_EXTRACT_RULE_EXPORT_FILE_NAME,
            hint_text=_VALIDITY_HINT,
        )
        self._validity_editor.load(load_cert_extract_rules())

        tabs = QTabWidget(self)
        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_profile_panel())
        splitter.addWidget(self._build_column_panel())
        splitter.setSizes([420, 560])
        tabs.addTab(splitter, "证件类型与列")
        tabs.addTab(self._field_editor, "字段提取规则")
        tabs.addTab(self._validity_editor, "有效期判定规则")
        tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(tabs, stretch=1)

        root.addLayout(self._build_buttons())

        self._fit_columns = QCheckBox("输出 Excel 列宽按内容适应", self)
        self._fit_columns.setToolTip(
            "勾选后，提取证件信息生成的各类型 Excel 按单元格内容调整列宽。"
            "取消后使用「证件类型与列」里设置的列宽。默认勾选。"
        )
        self._fit_columns.setChecked(read_cert_extract_excel_autofit())
        root.addWidget(self._fit_columns)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load(load_profiles(profiles_file_path()))

    # -- 构建 -------------------------------------------------------------- #

    def _build_hint(self) -> QLabel:
        hint = QLabel(
            "一类证件一套表：材料先按「匹配关键词」归类，再按该类型的列提取信息，"
            "同一类型输出一个 Excel 文件。\n"
            "关键词越具体越不会被抢：出现「身份证号」栏的建造师证不会被判成身份证。"
            "列表越靠上，同分时越优先。\n"
            "「字段键」决定怎么清洗值（日期会转成 yyyy-mm-dd，身份证号会校验并派生"
            "性别与出生日期）。抽不到的字段在表里留空，不会填猜测值。\n"
            "标签和同义词在「字段提取规则」页修改；"
            "信息表里的有效期状态在「有效期判定规则」页单独配置，与检查扫描互不影响。\n"
            "参保证明的信息表还会写出「缴费月份」和「缺失月份」，"
            "与检查有效期用的是同一次缴费核对。",
            self,
        )
        hint.setWordWrap(True)
        hint.setProperty("secondary", True)
        return hint

    def _build_profile_panel(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        layout.addWidget(QLabel("证件类型（从上到下即匹配优先级）：", panel))

        self._profile_table = QTableWidget(0, 4, panel)
        self._profile_table.setHorizontalHeaderLabels(["类型名", "匹配关键词", "列数", "启用"])
        self._profile_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self._profile_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        header = self._profile_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._profile_table.itemSelectionChanged.connect(self._on_profile_selected)
        layout.addWidget(self._profile_table, stretch=1)

        buttons = QHBoxLayout()
        add = QPushButton("新增类型", panel)
        add.clicked.connect(self._add_profile)
        buttons.addWidget(add)

        remove = QPushButton("删除类型", panel)
        remove.clicked.connect(self._remove_profile)
        buttons.addWidget(remove)

        up = QPushButton("上移", panel)
        up.clicked.connect(lambda: self._move_profile(-1))
        buttons.addWidget(up)

        down = QPushButton("下移", panel)
        down.clicked.connect(lambda: self._move_profile(1))
        buttons.addWidget(down)
        buttons.addStretch()
        layout.addLayout(buttons)
        return panel

    def _build_column_panel(self) -> QWidget:
        panel = QWidget(self)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)

        self._column_caption = QLabel("列定义：", panel)
        layout.addWidget(self._column_caption)

        self._column_table = QTableWidget(0, 3, panel)
        self._column_table.setHorizontalHeaderLabels(["列名", "字段键", "列宽"])
        self._column_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        header = self._column_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self._column_table, stretch=1)

        buttons = QHBoxLayout()
        add_column = QPushButton("新增列", panel)
        add_column.clicked.connect(self._add_column)
        buttons.addWidget(add_column)

        remove_column = QPushButton("删除列", panel)
        remove_column.clicked.connect(self._remove_column)
        buttons.addWidget(remove_column)

        up = QPushButton("上移", panel)
        up.clicked.connect(lambda: self._move_column(-1))
        buttons.addWidget(up)

        down = QPushButton("下移", panel)
        down.clicked.connect(lambda: self._move_column(1))
        buttons.addWidget(down)
        buttons.addStretch()
        layout.addLayout(buttons)
        return panel

    def _build_buttons(self) -> QHBoxLayout:
        row = QHBoxLayout()

        default = QPushButton("恢复内置默认", self)
        default.clicked.connect(self._reset_defaults)
        row.addWidget(default)

        import_btn = QPushButton("导入…", self)
        import_btn.setToolTip("从 Excel 工作簿导入类型档案（也支持旧的 JSON 文件）")
        import_btn.clicked.connect(self._import_profiles)
        row.addWidget(import_btn)

        export_btn = QPushButton("导出…", self)
        export_btn.setToolTip("导出为 Excel 工作簿，可直接在表格里修改后再导入")
        export_btn.clicked.connect(self._export_profiles)
        row.addWidget(export_btn)
        row.addStretch()
        return row

    # -- 加载 / 保存 ------------------------------------------------------- #

    def _load(self, profile_set: ProfileSet) -> None:
        self._profiles = list(profile_set.profiles)
        self._refresh_profile_table()
        if self._profiles:
            self._profile_table.selectRow(0)
            self._load_columns(0)

    def _refresh_profile_table(self) -> None:
        self._profile_table.blockSignals(True)
        self._profile_table.setRowCount(0)
        for profile in self._profiles:
            row = self._profile_table.rowCount()
            self._profile_table.insertRow(row)
            name_item = QTableWidgetItem(profile.name)
            if profile.is_generic:
                name_item.setToolTip("兜底类型：其他类型都没命中时使用，不参与关键词匹配")
            self._profile_table.setItem(row, 0, name_item)
            keywords = QTableWidgetItem("、".join(profile.keywords))
            if profile.is_generic:
                keywords.setFlags(keywords.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._profile_table.setItem(row, 1, keywords)
            count_item = QTableWidgetItem(str(len(profile.columns)))
            count_item.setFlags(count_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._profile_table.setItem(row, 2, count_item)
            enabled_item = QTableWidgetItem()
            enabled_item.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            enabled_item.setCheckState(
                Qt.CheckState.Checked if profile.enabled else Qt.CheckState.Unchecked
            )
            if profile.is_generic:
                enabled_item.setFlags(enabled_item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            self._profile_table.setItem(row, 3, enabled_item)
        self._profile_table.blockSignals(False)

    def _on_profile_selected(self) -> None:
        row = self._profile_table.currentRow()
        if row < 0:
            return
        self._load_columns(row)

    def _load_columns(self, profile_row: int) -> None:
        """把选中类型的列填进右表。"""
        if not (0 <= profile_row < len(self._profiles)):
            self._column_table.setRowCount(0)
            return
        profile = self._profiles[profile_row]
        self._column_caption.setText(f"列定义（{profile.name}）：")
        self._column_table.setRowCount(0)
        for column in profile.columns:
            self._append_column_row(column)

    def _append_column_row(self, column: CertColumn) -> None:
        row = self._column_table.rowCount()
        self._column_table.insertRow(row)
        self._column_table.setItem(row, 0, QTableWidgetItem(column.header))

        box = QComboBox()
        for spec in self._field_choices():
            box.addItem(f"{spec.label}（{spec.key}）", spec.key)
        index = box.findData(column.field_key)
        box.setCurrentIndex(max(0, index))
        self._column_table.setCellWidget(row, 1, box)

        width = QSpinBox()
        width.setRange(6, 120)
        width.setValue(column.width)
        self._column_table.setCellWidget(row, 2, width)

    # -- 编辑操作 ---------------------------------------------------------- #

    def _add_profile(self) -> None:
        self._profiles.append(
            CertProfile(key=f"custom_{len(self._profiles) + 1}", name="新类型")
        )
        self._refresh_profile_table()
        self._profile_table.selectRow(len(self._profiles) - 1)

    def _remove_profile(self) -> None:
        row = self._profile_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "删除类型", "请先选中要删除的类型。")
            return
        if self._profiles[row].is_generic:
            QMessageBox.information(
                self, "删除类型", "「通用」是兜底类型，不能删除（未命中的材料要落到这里）。"
            )
            return
        self._profiles.pop(row)
        self._refresh_profile_table()
        if self._profiles:
            self._profile_table.selectRow(min(row, len(self._profiles) - 1))

    def _move_profile(self, delta: int) -> None:
        row = self._profile_table.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < len(self._profiles)):
            return
        self._commit_profile_table()
        self._profiles[row], self._profiles[target] = (
            self._profiles[target],
            self._profiles[row],
        )
        self._refresh_profile_table()
        self._profile_table.selectRow(target)

    def _add_column(self) -> None:
        row = self._profile_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "新增列", "请先在左侧选中一个证件类型。")
            return
        self._append_column_row(
            CertColumn(header=field_label("name"), field_key="name")
        )

    def _remove_column(self) -> None:
        row = self._column_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "删除列", "请先选中要删除的列。")
            return
        self._column_table.removeRow(row)

    def _move_column(self, delta: int) -> None:
        row = self._column_table.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < self._column_table.rowCount()):
            return
        # 表格换行最稳妥：先收集再整体重写，避免 cellWidget 跟随错位
        columns = self._collect_columns()
        columns[row], columns[target] = columns[target], columns[row]
        self._column_table.setRowCount(0)
        for column in columns:
            self._append_column_row(column)
        self._column_table.selectRow(target)

    # -- 收集 -------------------------------------------------------------- #

    def _collect_columns(self) -> list[CertColumn]:
        columns: list[CertColumn] = []
        for row in range(self._column_table.rowCount()):
            header_item = self._column_table.item(row, 0)
            box: QComboBox = self._column_table.cellWidget(row, 1)  # type: ignore[assignment]
            width: QSpinBox = self._column_table.cellWidget(row, 2)  # type: ignore[assignment]
            field_key = str(box.currentData() or "").strip() if box is not None else ""
            if not field_key:
                continue
            header = (header_item.text().strip() if header_item is not None else "") or field_label(
                field_key
            )
            columns.append(
                CertColumn(
                    header=header,
                    field_key=field_key,
                    width=int(width.value()) if width is not None else 18,
                )
            )
        return columns

    def _commit_profile_table(self) -> None:
        """把左表的名称 / 关键词 / 启用写回 ``self._profiles``。"""
        for row in range(min(self._profile_table.rowCount(), len(self._profiles))):
            profile = self._profiles[row]
            name_item = self._profile_table.item(row, 0)
            keywords_item = self._profile_table.item(row, 1)
            enabled_item = self._profile_table.item(row, 3)
            name = (name_item.text().strip() if name_item is not None else "") or profile.name
            keywords = profile.keywords
            if keywords_item is not None and not profile.is_generic:
                keywords = tuple(
                    part.strip()
                    for part in keywords_item.text().replace(",", "、").split("、")
                    if part.strip()
                )
            enabled = (
                enabled_item.checkState() == Qt.CheckState.Checked
                if enabled_item is not None and not profile.is_generic
                else profile.enabled
            )
            self._profiles[row] = CertProfile(
                key=profile.key,
                name=name,
                columns=profile.columns,
                keywords=keywords,
                enabled=enabled,
                is_generic=profile.is_generic,
            )

    def _collect(self) -> ProfileSet:
        """把界面上的内容收集成一份完整档案集合。"""
        self._commit_profile_table()
        selected = self._profile_table.currentRow()
        for row, profile in enumerate(self._profiles):
            if row == selected:
                self._profiles[row] = CertProfile(
                    key=profile.key,
                    name=profile.name,
                    columns=tuple(self._collect_columns()),
                    keywords=profile.keywords,
                    enabled=profile.enabled,
                    is_generic=profile.is_generic,
                )
        return ProfileSet(profiles=list(self._profiles))

    # -- 其他按钮 ---------------------------------------------------------- #

    def _reset_defaults(self) -> None:
        answer = QMessageBox.question(
            self, "恢复默认", "将丢弃当前类型档案并恢复内置默认，确定继续？"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._load(ProfileSet(profiles=builtin_profiles()))

    def _import_profiles(self) -> None:
        """从文件导入类型档案。Excel 是主格式，JSON 留给以前导出的文件。"""
        path, _ = QFileDialog.getOpenFileName(
            self,
            "导入证件类型档案",
            str(Path.home()),
            "Excel 工作簿 (*.xlsx);;JSON 文件 (*.json)",
        )
        if not path:
            return
        source = Path(path)
        try:
            if source.suffix.lower() == ".json":
                profile_set = ProfileSet.from_json(source.read_text(encoding="utf-8"))
                issues: tuple[str, ...] = ()
            else:
                result = read_profile_set(source)
                profile_set, issues = result.profile_set, result.issues
        except (OSError, ValueError, ProfileExcelError) as exc:
            logger.warning("导入证件类型档案失败: {} ({})", path, exc)
            QMessageBox.warning(self, "导入失败", f"文件格式不正确：\n{exc}")
            return
        self._load(profile_set)
        if issues:
            detail = "\n".join(f"　· {item}" for item in issues)
            QMessageBox.information(
                self,
                "导入完成（有提示）",
                "类型档案已导入，但有以下情况需要留意：\n\n" + detail,
            )

    def _export_profiles(self) -> None:
        """把当前类型和列导出为 Excel。"""
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出证件类型档案",
            str(Path.home() / _PROFILE_EXPORT_FILE_NAME),
            "Excel 工作簿 (*.xlsx)",
        )
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != ".xlsx":
            target = target.with_suffix(".xlsx")
        try:
            write_profile_set(self._collect(), target)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(
            self,
            "导出完成",
            f"证件类型档案已导出到：\n{target}\n\n"
            "「类型」表是证件类型，「列」表是每个类型的字段。"
            "「启用」「兜底」「字段」列带下拉选项。改完用「导入…」读回来。",
        )

    def _field_choices(self):  # noqa: ANN202
        """列映射可选的字段。优先用「字段提取规则」页上正在编辑的那份。"""
        if getattr(self, "_field_editor", None) is not None:
            rules = self._field_editor.collect()
            if rules.fields:
                return rules.fields
        return list(FIELD_REGISTRY.values())

    def _on_tab_changed(self, index: int) -> None:
        """回到类型页时，把新加的字段补进列的下拉框。"""
        if index == 0:
            self._refresh_field_combos()

    def _refresh_field_combos(self) -> None:
        choices = self._field_choices()
        for row in range(self._column_table.rowCount()):
            box = self._column_table.cellWidget(row, 1)
            if not isinstance(box, QComboBox):
                continue
            current = box.currentData()
            box.blockSignals(True)
            box.clear()
            for spec in choices:
                box.addItem(f"{spec.label}（{spec.key}）", spec.key)
            found = box.findData(current)
            box.setCurrentIndex(found if found >= 0 else 0)
            box.blockSignals(False)

    def _accept(self) -> None:
        profile_set = self._collect()
        field_rules = self._field_editor.collect()
        problems = _validate(profile_set) + self._field_editor.problems()
        known = {spec.key for spec in field_rules.fields}
        for profile in profile_set.profiles:
            missing = [column.header for column in profile.columns if column.field_key not in known]
            if missing:
                problems.append(
                    f"「{profile.name}」的列引用了未定义的字段：{'、'.join(missing)}。"
                    "请在「字段提取规则」中补上，或改用已有字段。"
                )
        invalid_rules = self._validity_editor.validation_problems()
        if invalid_rules:
            problems.append(
                "有效期判定规则未填写「匹配字符」："
                + "、".join(invalid_rules)
                + "。请补全或禁用这些规则。"
            )
        if problems:
            QMessageBox.warning(
                self,
                "档案不完整",
                "请先修正以下问题：\n\n" + "\n".join(f"　· {text}" for text in problems),
            )
            return
        try:
            save_field_rules(field_rules_file_path(), field_rules)
            save_profiles(profiles_file_path(), profile_set)
            save_rules(extract_rules_file_path(), self._validity_editor.collect())
        except OSError as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        write_cert_extract_excel_autofit(self._fit_columns.isChecked())
        self.accept()


def _validate(profile_set: ProfileSet) -> list[str]:
    """
    保存前校验，返回问题清单。

    只拦「必然出错」的情况，不干预风格问题：列名重复会导致同一字段写两列，
    没有关键词的具体类型永远不会被命中，兜底类型缺失则未命中的材料无处可去。
    """
    problems: list[str] = []
    for profile in profile_set.profiles:
        if not profile.columns:
            problems.append(f"「{profile.name}」没有任何列，无法生成信息表。")
        headers = [column.header for column in profile.columns]
        duplicates = {header for header in headers if headers.count(header) > 1}
        if duplicates:
            problems.append(
                f"「{profile.name}」的列名重复：{'、'.join(sorted(duplicates))}。"
            )
        if not profile.is_generic and profile.enabled and not profile.keywords:
            problems.append(
                f"「{profile.name}」没有匹配关键词，永远不会被命中（或用「通用」兜底）。"
            )
    if profile_set.generic is None:
        problems.append("缺少「通用」兜底类型：未命中的材料将无处归类。")
    return problems
