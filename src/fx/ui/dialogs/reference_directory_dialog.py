"""创建引用目录：列、源文件夹和名称按表格自动填好，只在需要时改。"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import TARGET_KIND_ANY, ReferenceDirSpec
from fx.services.reference_directory import (
    ColumnOption,
    FolderOption,
    ReferenceBindingPlan,
    ReferenceDirectoryService,
)
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService


class ReferenceDirectoryDialog(QDialog):
    """确认自动选出的列和源文件夹；名称跟着列走，除非用户自己改过。

    先立刻弹出窗体并显示「正在分析」，再在下一拍算匹配，避免右键后长时间无反馈。
    """

    def __init__(
        self,
        vfs: VirtualFsService,
        table: NodeDTO,
        *,
        default_parent_id: str,
        preferred_sheet_name: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._table = table
        self._default_parent_id = default_parent_id
        self._preferred_sheet_name = preferred_sheet_name.strip()
        self._directories = ReferenceDirectoryService(vfs)
        self._plan = ReferenceBindingPlan(
            sheets=(),
            sheet_name="",
            column="",
            source_folder_id=ROOT_NODE_ID,
            directory_name="本次人员",
            place_parent_id=ROOT_NODE_ID,
        )
        self._name_edited = False
        self._source_touched = False
        self._applying = False
        self._plan_started = False
        self.setWindowTitle("创建引用目录")
        self.resize(480, 240)
        self._build()
        self._set_planning_ui()

    def spec(self) -> ReferenceDirSpec:
        """确定后要写入引用目录的绑定。"""
        folder = self._current_folder()
        return ReferenceDirSpec(
            table_node_id=self._table.id,
            column=self._current_column(),
            source_folder_id=folder.folder_id if folder is not None else self._plan.source_folder_id,
            sheet_name=self._current_sheet(),
            target_kind=TARGET_KIND_ANY,
        )

    def directory_name(self) -> str:
        return self._name.text().strip()

    def place_parent_id(self) -> str:
        return self._plan.place_parent_id or ROOT_NODE_ID

    def showEvent(self, event) -> None:  # noqa: ANN001
        super().showEvent(event)
        if not self._plan_started:
            self._plan_started = True
            QTimer.singleShot(0, self._run_plan)

    def ensure_planned_for_tests(self) -> None:
        """测试用：同步跑完规划（不依赖 showEvent）。"""
        if self._plan_started and self._plan.sheets:
            return
        self._plan_started = True
        self._run_plan()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        hint = QLabel(
            "引用目录会建在工作空间顶层，默认名称是「本次人员」。列和源文件夹已按这张表选好。",
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        self._preview = QLabel(self)
        self._preview.setWordWrap(True)
        root.addWidget(self._preview)

        form = QFormLayout()
        self._form = form
        self._name = QLineEdit(self)
        self._name.textChanged.connect(self._on_name_edited)
        form.addRow("名称", self._name)

        self._sheet = QComboBox(self)
        self._sheet.currentIndexChanged.connect(self._on_sheet_changed)
        form.addRow("工作表", self._sheet)

        self._column = QComboBox(self)
        self._column.currentIndexChanged.connect(self._on_column_changed)
        form.addRow("匹配列", self._column)

        self._source = QComboBox(self)
        self._source.currentIndexChanged.connect(self._on_source_changed)
        form.addRow("源文件夹", self._source)
        root.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        root.addWidget(buttons)

    def _set_planning_ui(self) -> None:
        self._preview.setText("正在分析匹配，请稍候…")
        self._name.setEnabled(False)
        self._sheet.setEnabled(False)
        self._column.setEnabled(False)
        self._source.setEnabled(False)
        if self._ok is not None:
            self._ok.setEnabled(False)

    def _set_ready_ui(self) -> None:
        self._name.setEnabled(True)
        self._sheet.setEnabled(True)
        self._column.setEnabled(True)
        self._source.setEnabled(True)

    def _run_plan(self) -> None:
        QApplication.setOverrideCursor(QCursor(Qt.CursorShape.WaitCursor))
        QApplication.processEvents()
        try:
            data = self._vfs.read_file_bytes(self._table.id)
            plan = self._directories.plan_for(
                self._table,
                data,
                place_parent_id=self._default_parent_id,
                preferred_sheet_name=self._preferred_sheet_name,
            )
        except Exception as exc:  # noqa: BLE001
            self._set_ready_ui()
            self._preview.setText(f"分析失败：{exc}")
            if self._ok is not None:
                self._ok.setEnabled(False)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._plan = plan
        self._set_ready_ui()
        self._apply_plan(plan)

    def _apply_plan(self, plan: ReferenceBindingPlan) -> None:
        self._applying = True
        self._sheet.clear()
        for sheet in plan.sheets:
            self._sheet.addItem(sheet.name, sheet.name)
        self._select_data(self._sheet, plan.sheet_name)
        self._refill_columns(plan.column)
        self._refill_sources(plan.source_folder_id)
        self._name.setText(plan.directory_name)
        self._applying = False
        self._sync_visibility()
        self._sync_preview()
        self._refresh_accept()

    def _on_name_edited(self, _text: str) -> None:
        if not self._applying:
            self._name_edited = True
        self._refresh_accept()

    def _on_sheet_changed(self, _index: int) -> None:
        if self._applying:
            return
        sheet = self._plan.sheet(self._current_sheet())
        self._applying = True
        self._refill_columns(sheet.recommended_column if sheet is not None else "")
        if not self._source_touched:
            best = self._current_column_option()
            folder_id = best.best_folder.folder_id if best is not None and best.best_folder is not None else ""
            self._refill_sources(folder_id)
        else:
            self._refill_sources(self._source.currentData())
        self._sync_name()
        self._applying = False
        self._sync_visibility()
        self._sync_preview()
        self._refresh_accept()

    def _on_column_changed(self, _index: int) -> None:
        if self._applying:
            return
        self._applying = True
        option = self._current_column_option()
        if self._source_touched:
            preferred = self._source.currentData()
        elif option is not None and option.best_folder is not None:
            preferred = option.best_folder.folder_id
        else:
            preferred = ""
        self._refill_sources(preferred)
        self._sync_name()
        self._applying = False
        self._sync_preview()
        self._refresh_accept()

    def _on_source_changed(self, _index: int) -> None:
        if self._applying:
            return
        self._source_touched = True
        self._sync_preview()

    def _refill_columns(self, preferred: str) -> None:
        self._column.clear()
        sheet = self._plan.sheet(self._sheet.currentData() or self._plan.sheet_name)
        if sheet is None:
            return
        for column in sheet.columns:
            best = column.best_folder.match_count if column.best_folder is not None else 0
            label = column.name if best == 0 else f"{column.name}（{best}）"
            self._column.addItem(label, column.name)
        self._select_data(self._column, preferred or sheet.recommended_column)

    def _refill_sources(self, preferred: str) -> None:
        self._source.clear()
        option = self._current_column_option()
        if option is None:
            return
        for folder in option.folders:
            self._source.addItem(self._folder_label(folder), folder.folder_id)
        self._select_data(self._source, preferred)

    def _sync_name(self) -> None:
        if self._name_edited:
            return
        self._name.setText(self._directories.available_directory_name(self.place_parent_id(), self._current_column()))

    def _sync_visibility(self) -> None:
        self._form.setRowVisible(self._sheet, self._sheet.count() > 1)
        self._form.setRowVisible(self._column, self._column.count() > 1)
        self._form.setRowVisible(self._source, self._source.count() > 1)

    def _sync_preview(self) -> None:
        folder = self._current_folder()
        column = self._current_column() or "（没有可用的列）"
        if folder is None:
            self._preview.setText("这张表没有可用的列。")
            return
        if folder.match_count == 0:
            self._preview.setText(
                f"用「{column}」在「{folder.label}」里还没有同名项。"
                "创建后，表格或文件夹里一出现对应名字就会显示出来。"
            )
            return
        shown = "、".join(folder.sample_names)
        suffix = "" if folder.match_count <= len(folder.sample_names) else f" 等 {folder.match_count} 项"
        self._preview.setText(f"用「{column}」在「{folder.label}」中匹配到 {folder.match_count} 项：{shown}{suffix}。")

    def _refresh_accept(self) -> None:
        ready = bool(self._name.text().strip()) and bool(self._current_column()) and self._source.count() > 0
        if self._ok is not None:
            self._ok.setEnabled(ready)

    def _current_sheet(self) -> str:
        data = self._sheet.currentData()
        return str(data) if data else self._plan.sheet_name

    def _current_column(self) -> str:
        data = self._column.currentData()
        return str(data).strip() if data else ""

    def _current_column_option(self) -> ColumnOption | None:
        return self._plan.column_option(self._current_sheet(), self._current_column())

    def _current_folder(self) -> FolderOption | None:
        option = self._current_column_option()
        if option is None:
            return None
        folder_id = self._source.currentData()
        for folder in option.folders:
            if folder.folder_id == folder_id:
                return folder
        return option.best_folder

    @staticmethod
    def _folder_label(folder: FolderOption) -> str:
        if folder.match_count == 0:
            return folder.label
        return f"{folder.label}（{folder.match_count} 项）"

    @staticmethod
    def _select_data(combo: QComboBox, value: object) -> None:
        for index in range(combo.count()):
            if combo.itemData(index) == value:
                combo.setCurrentIndex(index)
                return
        if combo.count():
            combo.setCurrentIndex(0)
