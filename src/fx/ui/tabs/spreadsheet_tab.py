"""表格 Tab：从工作区读字节做只读预览，装配加载、列配置、批量生成与变量求解。

本文件负责工具栏与表格控件的搭建、工作表切换和外部编辑同步；后台线程的加载编排在
:mod:`fx.ui.tabs.spreadsheet_preview_load`，可见列与自适应列宽的读写在
:mod:`fx.ui.tabs.spreadsheet_columns`，行勾选与列宽右键菜单在
:mod:`fx.ui.tabs.spreadsheet_table_chrome`，批量生成在 :mod:`fx.features.batch_generation.presentation.batch_generation`，
变量求解在 :mod:`fx.ui.tabs.spreadsheet_goal_seek`。
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QMessageBox, QTabWidget, QWidget

from fx.core.document.excel.service import SpreadsheetService
from fx.core.document.excel.metadata import is_workbook_extension
from fx.core.external_edit.types import ExternalEditCommit
from fx.core.events.workspace_types import (
    NodeContentChanged,
    Origin,
    Topic,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.external_edit_client import ExternalEditClient
from fx.ui.dialogs.column_config_dialog import ColumnConfigDialog
from fx.presentation.ports.host import HostShell
from fx.features.batch_generation.presentation.batch_generation import SpreadsheetBatchGenerationController
from fx.ui.tabs.spreadsheet_columns import SpreadsheetColumnConfigController
from fx.ui.tabs.spreadsheet_goal_seek import SpreadsheetGoalSeekController
from fx.ui.tabs.spreadsheet_preview_load import SpreadsheetPreviewLoader
from fx.ui.tabs.spreadsheet_tab_ui import SpreadsheetTabUiHooks, build_spreadsheet_tab_ui
from fx.ui.tabs.spreadsheet_table_chrome import SpreadsheetTableChrome

if TYPE_CHECKING:
    from fx.ui.signals import AppSignals


class SpreadsheetTab(QWidget):
    """
    从 VFS 读取字节并以**只读**表格展示；支持列可见性配置与按勾选行批量生成 Word。

    整表优先 ``pandas`` + ``python-calamine``，失败回退 ``openpyxl``。
    只取前若干行且工作表带 ``dimension`` 时，预览改用 ``openpyxl`` 以便提前停读。
    保留 Excel 隐藏列（批量生成与模板上下文均使用完整列集）。
    不提供单元格编辑与排序。

    同一工作簿多工作表时，从下拉框或树切换表会由主窗口**整页替换为新 Tab**（相同 ``fx_tab_key``），
    避免在同一 ``QTableView`` 上残留上一表的列宽与表头状态。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: HostShell,
        parent: QWidget | None = None,
        *,
        initial_sheet_name: str | None = None,
        preferred_sheet: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: AppSignals = host.signals
        self._ss = SpreadsheetService()
        self._initial_sheet_name = initial_sheet_name.strip() if initial_sheet_name else None
        self._preferred_sheet = preferred_sheet.strip() if preferred_sheet else None

        node = vfs.get(node_id)
        self._file_name = node.name if node is not None else node_id
        self._raw: bytes = b""
        # 当前预览表对应的工作区字节摘要。生成时用它判断文件有没有变。
        self._loaded_source_sha256 = ""
        self._file_format = ""
        self._external_generation = 0
        # 大表先显示前若干行时为 True。整表到达前不按这份快照生成文档。
        self._excel_rows_truncated = False
        self._prepare_spreadsheet_destroy_done: bool = False
        # 最近一次成功加载的工作表名；批量生成进行中阻止切换表时用于恢复下拉框。
        self._fx_last_committed_sheet: str | None = None
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(180)
        self._reload_timer.timeout.connect(self._reload_from_vfs_now)
        self._content_subscription = None
        """工作区内容订阅。页签销毁时随 owner 一起断开。"""

        self._setup_ui()
        self._chrome = SpreadsheetTableChrome(self._table, self._model, self._proxy, self)
        self._goal_seek = SpreadsheetGoalSeekController(
            self,
            self._goal_seek_actions,
            self._goal_seek_actions_layout,
        )
        self._generation = SpreadsheetBatchGenerationController(
            self,
            self._generation_actions,
            self._generation_actions_layout,
            self._more_generation_btn,
            self._validate_tpl_btn,
        )
        self._columns = SpreadsheetColumnConfigController(self, self._table, self._model, self._proxy)
        self._loader = SpreadsheetPreviewLoader(self)
        self._model.modelReset.connect(self._generation.refresh_actions)
        self._signals.cancel_generation_task.connect(
            self._on_cancel_generation_task,
            Qt.ConnectionType.UniqueConnection,
        )
        self._external_edit_client = ExternalEditClient(
            host.external_edits,
            self._node_id,
            self.apply_external_commit,
            self,
            signals=self._signals,
            reload_from_vfs=self.reload_from_vfs,
        )
        host_events = getattr(host, "workspace_events", None)
        if host_events is not None:
            # 外部保存走 ExternalEditClient 的提交字节；CAD 写点已就地改格子。
            # 两者都不该再触发整本重读，否则 1600 列的大表会重新解析一遍。
            self._content_subscription = host_events.subscribe(
                owner=self,
                slot=self._on_content_changed,
                topics={Topic.CONTENT},
                node_ids={self._node_id},
                ignore_origins={Origin.CAD_PICK, Origin.EXTERNAL_EXCEL},
                coalesce_ms=180,
            )
        QTimer.singleShot(0, self._load_file)

    def _on_content_changed(self, event: object) -> None:
        """工作区里这一节点被别的路径改写：重新读入表格。"""
        if isinstance(event, NodeContentChanged):
            self.reload_from_vfs()

    @property
    def destroyed_for_reload(self) -> bool:
        """页签已进入销毁流程，排队的加载不得再拉起线程。"""
        return self._prepare_spreadsheet_destroy_done

    def _on_cancel_generation_task(self, task_id: str) -> None:
        """任务中心取消批量生成时转到本页控制器。"""
        self._generation.cancel(task_id)

    def _setup_ui(self) -> None:
        ui = build_spreadsheet_tab_ui(
            self,
            SpreadsheetTabUiHooks(
                sheet_changed=self._on_sheet_changed,
                search_changed=self._on_search,
                open_in_excel=self._on_excel_open_clicked,
                configure_columns=self._show_column_config,
            ),
        )
        self._stack = ui.stack
        self._busy = ui.busy
        self._content = ui.content
        self._sheet_label = ui.sheet_label
        self._sheet_combo = ui.sheet_combo
        self._search = ui.search
        self._goal_seek_actions = ui.goal_seek_actions
        self._goal_seek_actions_layout = ui.goal_seek_actions_layout
        self._excel_open_btn = ui.excel_open_btn
        self._config_btn = ui.config_btn
        self._generation_actions = ui.generation_actions
        self._generation_actions_layout = ui.generation_actions_layout
        self._more_generation_btn = ui.more_generation_btn
        self._validate_tpl_btn = ui.validate_tpl_btn
        self._model = ui.model
        self._proxy = ui.proxy
        self._table = ui.table
        self._status = ui.status

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def file_name(self) -> str:
        return self._file_name

    @property
    def file_format(self) -> str:
        return self._file_format

    @property
    def raw_bytes(self) -> bytes:
        return self._raw

    @property
    def vfs(self) -> VirtualFsService:
        return self._vfs

    def anchor(self) -> QWidget:
        """求解和生成对话框的父控件。"""
        return self

    def feature_host(self) -> HostShell:
        return self._host

    def task_status_bar(self) -> AppStatusBar:
        return self._host.status_bar

    def preview_signals(self) -> AppSignals:
        return self._signals

    def preview_headers(self) -> list[str]:
        return [str(column) for column in self._model.dataframe.columns if str(column).strip()]

    def preview_column_names(self) -> list[str]:
        return [str(column) for column in self._model.dataframe.columns]

    def preview_dataframe(self) -> object:
        return self._model.dataframe

    def checked_source_rows(self) -> list[int]:
        return list(self._model.checked_rows())

    def active_sheet_name(self) -> str:
        return str(self.property("fx_sheet_name") or self._sheet_combo.currentText())

    def generation_sheet_label(self) -> str:
        name = self._sheet_combo.currentText().strip()
        if name:
            return name
        return Path(self._file_name).stem

    def rows_still_loading(self) -> bool:
        return self._excel_rows_truncated

    def source_sha256(self) -> str:
        return self._loaded_source_sha256

    def workspace_root(self) -> Path | None:
        catalog = self._host.workspace_catalog()
        root = getattr(catalog, "workspace_root", None)
        return Path(root).resolve() if root is not None else None

    def output_parent_id(self) -> str:
        node = self._vfs.get(self._node_id)
        if node is None or node.parent_id is None:
            return ROOT_NODE_ID
        return node.parent_id

    def replace_raw_and_reload(self, data: bytes, sheet_name: str) -> None:
        self._raw = data
        self._loader.start(sheet_name)

    def update_preview_status(self) -> None:
        self._update_status()

    def is_batch_generation_running(self) -> bool:
        """批量生成还在跑时，主窗口不允许换工作表。"""
        return self._generation.is_batch_running()

    def is_goal_seek_running(self) -> bool:
        """变量求解还在写回时，不能换工作表或关掉页签后继续回调旧表。"""
        return self._goal_seek.is_running()

    @property
    def is_dirty(self) -> bool:
        """只读预览不产生保存脏状态。"""
        return False

    def emit_status(self, message: str, timeout_ms: int = 3000) -> None:
        """求解和生成编排用来写状态栏。"""
        self._emit_status(message, timeout_ms)

    def _emit_status(self, message: str, timeout_ms: int = 3000) -> None:
        self._signals.status_message.emit(message, timeout_ms)

    def refresh_generation_actions(self) -> None:
        """可见列变更后，让批量生成按钮重新判断当前数据能不能生成。"""
        self._generation.refresh_actions()

    def refresh_row_header_chrome(self) -> None:
        """列宽落定后刷新行头全选按钮的位置与勾选态。"""
        self._chrome.refresh_geometry()

    def schedule_header_interactive_switch(self) -> None:
        """整表自适应结束后切回可拖拽表头；由列宽策略决定实际生效时机。"""
        self._columns.schedule_header_interactive_switch()

    def refresh_validity_row_highlight(self) -> None:
        """全局「有效期行底色」设置保存后，由主窗口调用以刷新当前表着色。"""
        self._model.refresh_validity_row_backgrounds()

    def refresh_goal_seek_ui(self) -> None:
        """全局变量求解规则保存后，由主窗口调用以刷新工具栏求解按钮。"""
        self._goal_seek.refresh_current()

    def refresh_generation_ui(self) -> None:
        """全局生成文档规则保存后，由主窗口调用以刷新工具栏生成按钮。"""
        self._generation.refresh_actions()

    def _load_file(self) -> None:
        if self._prepare_spreadsheet_destroy_done:
            return
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法读取文件:\n{e}")
            self.show_content()
            self._update_excel_open_button_visibility()
            return

        self._file_format = self._ss.detect_format_from_name(self._file_name)
        if not self._file_format:
            QMessageBox.warning(self, "打开失败", f"不支持的扩展名: {self._file_name}")
            self.show_content()
            self._update_excel_open_button_visibility()
            return

        sheets = self._ss.get_sheet_names_from_bytes(self._raw, name=self._file_name)
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.clear()
        self._sheet_combo.addItems(sheets)
        self._sheet_combo.blockSignals(False)

        is_workbook = is_workbook_extension(self._file_format)
        if is_workbook:
            self.setProperty("fx_workbook_node_id", self._node_id)

        hide_sheet_switcher = is_workbook and self._initial_sheet_name is not None
        show_sheet_switcher = is_workbook and len(sheets) > 1 and not hide_sheet_switcher
        self._sheet_combo.setVisible(show_sheet_switcher)
        self._sheet_label.setVisible(show_sheet_switcher)

        pick = 0
        if self._preferred_sheet:
            found = self._sheet_combo.findText(self._preferred_sheet)
            if found >= 0:
                pick = found
        elif is_workbook and self._initial_sheet_name:
            found = self._sheet_combo.findText(self._initial_sheet_name)
            if found >= 0:
                pick = found

        if sheets:
            self._sheet_combo.blockSignals(True)
            self._sheet_combo.setCurrentIndex(pick)
            self._sheet_combo.blockSignals(False)
            self._loader.start(self._sheet_combo.currentText())
        else:
            self.show_content()
        self._update_excel_open_button_visibility()

    def _update_excel_open_button_visibility(self) -> None:
        """仅 Excel 工作簿（.xlsx / .xlsm）显示「Excel打开」。"""
        is_excel = is_workbook_extension(self._file_format)
        self._excel_open_btn.setVisible(is_excel)
        if not is_excel:
            self._goal_seek.clear()

    def _on_excel_open_clicked(self) -> None:
        """导出临时副本并用系统默认程序打开；同一工作簿已打开则复用并聚焦。"""
        if not is_workbook_extension(self._file_format):
            return
        self._host.open_node_with_system_default(
            self._node_id,
            data=self._raw if self._raw else None,
            filename=self._file_name,
            prefix="fx_xlsx_open_",
        )

    def is_workbook_sheet_pinned(self) -> bool:
        """树中虚拟 sheet 行打开：隐藏工作表下拉框，只能从树切换表。"""
        return self._initial_sheet_name is not None

    @property
    def last_committed_sheet(self) -> str | None:
        """最近一次已加载并提交显示的工作表名（工作簿格式）。"""
        return self._fx_last_committed_sheet

    @property
    def current_sheet_name(self) -> str:
        """工作表下拉框当前文本。"""
        return str(self._sheet_combo.currentText())

    @property
    def has_loaded_rows(self) -> bool:
        """当前预览表已有数据行（可用于判断是否无需重建 Tab）。"""
        return self._model.rowCount() > 0

    def revert_sheet_combo_to_committed(self) -> None:
        """把下拉框恢复到已提交的工作表，不触发切换回调。"""
        target = self._fx_last_committed_sheet or self.property("fx_sheet_name") or ""
        if not isinstance(target, str) or not target.strip():
            return
        i = self._sheet_combo.findText(target)
        if i < 0:
            return
        self._sheet_combo.blockSignals(True)
        self._sheet_combo.setCurrentIndex(i)
        self._sheet_combo.blockSignals(False)

    def focus_sheet(self, sheet_name: str) -> bool:
        idx = self._sheet_combo.findText(sheet_name)
        if idx < 0:
            return False
        if (
            self._sheet_combo.currentIndex() == idx
            and self.property("fx_sheet_name") == sheet_name
            and self._model.rowCount() > 0
        ):
            return True
        self._host.replace_spreadsheet_preview_sheet(self, sheet_name)
        return True

    def _on_sheet_changed(self, sheet_name: str) -> None:
        if not sheet_name:
            return
        self._host.replace_spreadsheet_preview_sheet(self, sheet_name)

    def show_busy(self) -> None:
        """预览尚未就绪时显示等待页（由 :class:`SpreadsheetPreviewLoader` 调用）。"""
        self._stack.setCurrentWidget(self._busy)

    def show_content(self) -> None:
        """回到表格内容页；加载失败也回到这里，避免界面停在等待页。"""
        self._stack.setCurrentWidget(self._content)

    def bind_preview(
        self,
        df: object,
        sheet_name: str,
        *,
        complete: bool,
        source_sha256: str,
    ) -> None:
        """把读入的表交给模型。未完成时不记录字节摘要，避免用半张表生成文档。"""
        same_sheet = (
            self._fx_last_committed_sheet is not None and sheet_name == self._fx_last_committed_sheet
        )
        previous_checks = self._model.checked_rows() if same_sheet else None
        self._excel_rows_truncated = not complete
        self._model.set_dataframe(df, preserve_checked_rows=previous_checks)
        self._loaded_source_sha256 = source_sha256 if complete else ""
        self._columns.load_from_extra()
        is_workbook = is_workbook_extension(self._file_format)
        if is_workbook:
            self.setProperty("fx_sheet_name", sheet_name)
            self._fx_last_committed_sheet = sheet_name
            self._sync_workbook_tab_caption(sheet_name)
        self._generation.refresh_actions()
        if is_workbook:
            self._goal_seek.refresh(sheet_name)
        else:
            self._goal_seek.clear()
        self._columns.schedule_table_view_refresh()

    def accepts_external_generation(self, generation: int | None) -> bool:
        """外部保存触发的加载，只有仍是服务里的当前代次才允许绑到界面。"""
        if generation is None:
            return True
        return bool(self._host.external_edits.is_current(self._node_id, generation))

    def apply_external_commit(self, commit: ExternalEditCommit) -> None:
        """用外部保存提交的字节刷新当前表。代次由服务分配，旧加载不能覆盖它。"""
        if commit.generation < self._external_generation:
            return
        self._external_generation = commit.generation
        self._raw = commit.data
        sheet = self._sheet_combo.currentText()
        if sheet:
            self._loader.start(sheet, keep_visible=True, external_generation=commit.generation)
        else:
            # 表名还没就绪时也作废已经排队的旧加载，避免它稍后用旧字节盖住这次提交。
            self._loader.invalidate_pending()
        self._emit_status("已从外部更新数据预览", 3500)

    def apply_crossing_points(self, node_id: str, table: object) -> None:
        """点位刚写入时，先改当前跨越封网表上的可见格子，不必等整本大表重读完。"""
        if node_id != self._node_id:
            return
        sheet = self._sheet_combo.currentText()
        if sheet and "跨越封网" not in sheet:
            return
        from fx.features.crossing_net.domain.crossing_net import POINT_FIELDS
        from fx.features.crossing_net.application.api import CrossingPointsTable

        if not isinstance(table, CrossingPointsTable):
            return
        frame = self._model.dataframe
        if frame.empty or "档号" not in frame.columns:
            return
        matched = list(frame.index[frame["档号"].astype(str) == table.span_name])
        if not matched:
            return
        row = _crossing_preview_row(frame, matched, table)
        updated = frame.copy()
        for field in POINT_FIELDS:
            point = table.points.get(field.kind)
            if point is None:
                continue
            if field.header_x in updated.columns:
                updated.at[row, field.header_x] = f"{point.x:.3f}".rstrip("0").rstrip(".")
            if field.header_y in updated.columns:
                updated.at[row, field.header_y] = f"{point.y:.3f}".rstrip("0").rstrip(".")
        self._model.set_dataframe(updated, preserve_checked_rows=self._model.checked_rows())
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception:  # noqa: BLE001
            pass
        self._emit_status("点位已写入数据表", 3500)

    def reload_from_vfs(self) -> None:
        """工作区字节变了。连续拾取会合并成一次刷新，避免每点一个坐标都重解析大表。"""
        self._reload_timer.start()

    def _reload_from_vfs_now(self) -> None:
        try:
            self._raw = self._vfs.read_file_bytes(self._node_id)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "刷新失败", f"无法读取工作区文件:\n{e}")
            return
        sheet = self._sheet_combo.currentText()
        # 点位写在「跨越封网」表。当前若在看别的计算表，只更新缓存字节，不重画整张大表。
        if sheet and "跨越封网" not in sheet:
            self._emit_status("点位表已更新。切到「跨越封网」表即可看到新坐标。", 3500)
            return
        if sheet:
            # 外部保存到来时表格已经在显示，不要切回等待页把当前内容盖住。
            self._loader.start(sheet, keep_visible=True)
        self._emit_status("已从外部更新数据预览", 3500)

    def _sync_workbook_tab_caption(self, sheet_name: str) -> None:
        if not is_workbook_extension(self._file_format):
            return
        tw: QWidget | None = self.parentWidget()
        while tw is not None and not isinstance(tw, QTabWidget):
            tw = tw.parentWidget()
        if tw is None:
            return
        idx = tw.indexOf(self)
        if idx < 0:
            return
        base = Path(self._file_name).name
        single_sheet_from_tree = self._initial_sheet_name is not None
        if single_sheet_from_tree or self._sheet_combo.count() > 1:
            tw.setTabText(idx, f"{base} — {sheet_name}")
        else:
            tw.setTabText(idx, base)

    def save(self) -> None:
        """兼容主窗口：数据为只读预览，不落盘。"""
        self._emit_status("当前为只读数据预览，无需保存表格", 2500)

    def _on_search(self, text: str) -> None:
        self._proxy.setFilterFixedString(text)
        self._update_status()

    def _show_column_config(self) -> None:
        if self._model.dataframe.empty:
            return
        columns = list(self._model.dataframe.columns)
        visible = self._columns.dialog_visible_columns(columns)
        autofit = self._columns.dialog_autofit_columns(columns, visible)

        dialog = ColumnConfigDialog(
            columns,
            list(visible),
            None,
            self,
            visible_only=True,
            enable_autofit=True,
            autofit_columns=autofit,
        )
        if dialog.exec():
            vis = dialog.visible_columns
            af = dialog.autofit_columns
            self._columns.save_patch(vis, af)
            self._columns.apply(vis, af)
            self._emit_status("列配置已保存", 2000)

    def _update_status(self) -> None:
        df = self._model.dataframe
        filtered = ""
        if self._proxy.rowCount() != self._model.rowCount():
            filtered = f"  |  筛选显示: {self._proxy.rowCount()} 行"
        visible = ""
        if self._columns.visible_count:
            visible = f"  |  显示列: {self._columns.visible_count}"
        checked = f"  |  已勾选: {self._model.checked_count()} / {self._model.rowCount()}"
        loading = "  |  其余行仍在加载" if self._excel_rows_truncated else ""
        self._status.setText(
            f"{len(df)} 行 × {len(df.columns)} 列（只读）{filtered}{visible}{checked}{loading}",
        )

    def prepare_destroy(self) -> None:
        """在 ``removeTab``/``deleteLater`` 前释放加载线程（``closeEvent`` 在 deleteLater 路径可能不调）。"""
        if self._prepare_spreadsheet_destroy_done:
            return
        self._prepare_spreadsheet_destroy_done = True
        if self._content_subscription is not None:
            self._content_subscription.close()
            self._content_subscription = None
        with contextlib.suppress(Exception):
            self._signals.cancel_generation_task.disconnect(self._on_cancel_generation_task)
        self._loader.shutdown()
        self._generation.shutdown()
        self._goal_seek.shutdown()
        finder = getattr(self._host, "find_external_temp_path_for_node", None)
        unregister = getattr(self._host, "unregister_external_temp_path", None)
        if callable(finder) and callable(unregister):
            path = finder(self._node_id)
            if path is not None:
                unregister(path)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        """取消挂起的表格加载任务后再销毁。"""
        self.prepare_destroy()
        super().closeEvent(event)


def _crossing_preview_row(frame, matched: list, table) -> object:
    """
    预览表上要改的那一行。

    同名档号占两行时，不能总改第一行。写入落在 ``row_1based``，
    表头占一行时预览下标是 Excel 行号减 2。
    """
    if table.row_1based is not None:
        guess = table.row_1based - 2
        if guess in frame.index and guess in matched:
            return guess
        if table.row_1based in frame.index and table.row_1based in matched:
            return table.row_1based
    return matched[0]


__all__ = ["SpreadsheetTab"]
