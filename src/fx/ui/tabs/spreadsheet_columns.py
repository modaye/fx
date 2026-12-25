"""表格列可见性与自适应列宽：读写节点 ``extra``，并把配置落到 ``QTableView`` 的表头上。

工作簿里每个 sheet 各有一份列配置，因此按工作表名分桶存进节点 ``extra``；非工作簿格式只存一份。
表格页只需给出节点、格式与当前表名，其余（隐藏列、列宽模式、过期定时器）都由本模块持有。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHeaderView
from loguru import logger

from fx.core.document.excel.metadata import is_workbook_extension
from fx.ui.qt_lifetime import is_alive

if TYPE_CHECKING:
    from PySide6.QtCore import QSortFilterProxyModel
    from PySide6.QtWidgets import QTableView
    from fx.core.vfs.service import VirtualFsService
    from fx.ui.models.dataframe_table_model import DataFrameTableModel

MAX_COLUMNS_FOR_AUTO_RESIZE = 64
"""列数上限：超过则不按内容估列宽，``ResizeToContents`` 会长时间阻塞主线程。"""

MAX_CELLS_FOR_COLUMN_AUTOSIZE = 4096
"""列 × 行单元格上限：即便只测一列，大表也会触发布局测量，超过即跳过自适应。"""

DEFAULT_AUTOFIT_COLUMN_COUNT = 5
"""没有保存过配置时，默认让可见列的前若干列按内容自适应。"""

_COLUMN_CONFIG_KEY = "spreadsheet_column_config"
_COLUMN_CONFIG_SHEETS_KEY = "sheets"
_AUTOFIT_COLUMNS_KEY = "autofit_columns"


def auto_column_width_heuristic_ok(col_count: int, row_count: int) -> bool:
    """是否适合在加载或「自适应所有列」时对整表做按内容列宽（避免主线程长时间阻塞）。"""
    if col_count <= 0 or row_count < 0:
        return False
    if col_count > MAX_COLUMNS_FOR_AUTO_RESIZE:
        return False
    return col_count * row_count <= MAX_CELLS_FOR_COLUMN_AUTOSIZE


class ColumnConfigHost(Protocol):
    """列配置控制器需要从表格页读取的上下文。"""

    @property
    def node_id(self) -> str:
        """工作区节点 id。"""

    @property
    def file_format(self) -> str:
        """小写扩展名，例如 ``.xlsx``。"""

    @property
    def vfs(self) -> VirtualFsService:
        """列配置写入的虚拟文件系统。"""

    @property
    def current_sheet_name(self) -> str:
        """当前工作表名；非工作簿时为空串。"""

    def refresh_generation_actions(self) -> None:
        """可见列变了，批量生成按钮的可用性要重算。"""

    def refresh_row_header_chrome(self) -> None:
        """列宽落定后刷新行头（全选按钮几何等）。"""


class SpreadsheetColumnConfigController:
    """持有「可见列 / 自适应列」两份状态，负责持久化并把它落到表头。"""

    def __init__(
        self,
        host: ColumnConfigHost,
        table: QTableView,
        model: DataFrameTableModel,
        proxy: QSortFilterProxyModel,
    ) -> None:
        self._host = host
        self._table = table
        self._model = model
        self._proxy = proxy
        self.visible_columns: set[str] = set()
        self.autofit_columns: set[str] = set()
        self._last_column_visibility: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        # 表头先 ResizeToContents 再延迟切 Interactive 时，用于丢弃过期 QTimer 回调。
        self._header_interactive_switch_seq: int = 0

    @property
    def visible_count(self) -> int:
        """状态栏显示的「显示列」数量；未配置过时为 0。"""
        return len(self.visible_columns)

    def load_from_extra(self) -> None:
        """按当前表的列名，从节点 ``extra`` 恢复列配置；没有匹配配置时用默认值。"""
        node = self._host.vfs.get(self._host.node_id)
        if node is None:
            return
        raw_cfg = node.extra.get(_COLUMN_CONFIG_KEY)
        cols = self._all_columns()
        cfg = self._config_for_current_sheet(raw_cfg, cols)
        if cfg is None:
            self.apply(cols, self.default_autofit_column_names(cols))
            return
        v = cfg.get("visible_columns")
        visible = [str(x) for x in v] if isinstance(v, list) else cols
        raw_af = cfg.get(_AUTOFIT_COLUMNS_KEY)
        if isinstance(raw_af, list):
            col_set = set(cols)
            autofit = [str(x) for x in raw_af if str(x) in col_set and str(x) in visible]
        else:
            autofit = self.default_autofit_column_names(visible)
        self.apply(visible, autofit)

    def save_patch(self, visible_columns: list[str], autofit_columns: list[str]) -> None:
        """把一列可见性与自适应列写入节点 ``extra``（工作簿按 sheet 分桶）。"""
        vis_set = set(visible_columns)
        af = [str(c) for c in autofit_columns if str(c) in vis_set]
        cfg = {
            "visible_columns": list(visible_columns),
            _AUTOFIT_COLUMNS_KEY: af,
        }
        if is_workbook_extension(self._host.file_format):
            node = self._host.vfs.get(self._host.node_id)
            raw = node.extra.get(_COLUMN_CONFIG_KEY) if node is not None else None
            root_cfg = dict(raw) if isinstance(raw, dict) else {}
            sheets = root_cfg.get(_COLUMN_CONFIG_SHEETS_KEY)
            if not isinstance(sheets, dict):
                sheets = {}
            sheet = self._host.current_sheet_name.strip()
            if sheet:
                sheets[sheet] = cfg
            root_cfg[_COLUMN_CONFIG_SHEETS_KEY] = sheets
            payload = {_COLUMN_CONFIG_KEY: root_cfg}
        else:
            payload = {_COLUMN_CONFIG_KEY: cfg}
        self._host.vfs.merge_node_extra(self._host.node_id, payload)

    def apply(self, visible_columns: list[str], autofit_columns: list[str]) -> None:
        """隐藏未勾选的列，并按自适应勾选决定列宽模式。"""
        all_columns = self._all_columns()
        all_set = set(all_columns)
        visible_set = {str(c) for c in visible_columns if str(c) in all_set}
        if not visible_set and all_columns:
            visible_set = set(all_columns)
        self.visible_columns = visible_set
        self.autofit_columns = {str(c) for c in autofit_columns if str(c) in visible_set}
        hidden_columns: list[str] = []
        self._table.setUpdatesEnabled(False)
        try:
            for index, column_name in enumerate(all_columns):
                user_hidden = column_name not in visible_set
                if user_hidden:
                    hidden_columns.append(column_name)
                self._table.setColumnHidden(index, user_hidden)
        finally:
            self._table.setUpdatesEnabled(True)
        visibility = (tuple(all_columns), tuple(hidden_columns))
        if visibility != self._last_column_visibility:
            logger.debug("hidden: {}->{}/{}", hidden_columns, len(hidden_columns), len(all_columns))
            self._last_column_visibility = visibility
        self._host.refresh_generation_actions()
        self.apply_header_resize_policy()

    def default_autofit_column_names(self, visible: list[str]) -> list[str]:
        """无保存配置时：默认让可见列的前若干列按内容自适应。"""
        return [str(c) for c in visible][:DEFAULT_AUTOFIT_COLUMN_COUNT]

    def dialog_visible_columns(self, columns: list[str]) -> list[str]:
        """列配置对话框的初始勾选：从未配置过时全选。"""
        if not self.visible_columns:
            return [str(c) for c in columns]
        return [str(c) for c in columns if str(c) in self.visible_columns]

    def dialog_autofit_columns(self, columns: list[str], visible: list[str]) -> list[str]:
        """列配置对话框「自适应列宽」的初始勾选。"""
        if self.autofit_columns:
            return [str(c) for c in columns if str(c) in self.autofit_columns]
        return self.default_autofit_column_names(visible)

    def schedule_table_view_refresh(self) -> None:
        """换表后重建代理，并在下一事件循环按新列宽刷新视图。"""
        self._proxy.invalidate()
        self._table.clearSelection()
        QTimer.singleShot(0, self.refresh_table_view_after_load)

    def refresh_table_view_after_load(self) -> None:
        if not is_alive(self._table):
            return
        self._header_interactive_switch_seq += 1
        self._table.setUpdatesEnabled(False)
        try:
            # 列很多时整表 doItemsLayout 会卡住主线程；默认列宽已够预览。
            if self._model.columnCount() <= MAX_COLUMNS_FOR_AUTO_RESIZE:
                self._table.doItemsLayout()
            self._table.horizontalHeader().viewport().update()
            self._table.verticalHeader().viewport().update()
            self.apply_header_resize_policy()
            self._table.updateGeometry()
            self._table.viewport().update()
            self._host.refresh_row_header_chrome()
        finally:
            self._table.setUpdatesEnabled(True)

    def apply_header_resize_policy(self) -> None:
        """
        仅对「列宽自适应」勾选的列短时 ``ResizeToContents``，再切回 ``Interactive``（可拖拽）。

        不对整表统一自适应，避免大表加载卡顿；未勾选列保持可手动拖拽列宽。
        """
        hdr = self._table.horizontalHeader()
        hdr.setStretchLastSection(False)
        all_columns = self._all_columns()
        n_row = self._proxy.rowCount()
        if not all_columns:
            hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            return

        any_autofit = False
        for index, col_name in enumerate(all_columns):
            if self._table.isColumnHidden(index):
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)
                continue
            if col_name in self.autofit_columns and auto_column_width_heuristic_ok(1, n_row):
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
                any_autofit = True
            else:
                hdr.setSectionResizeMode(index, QHeaderView.ResizeMode.Interactive)

        if any_autofit:
            self.schedule_header_interactive_switch()

    def schedule_header_interactive_switch(self) -> None:
        """下一事件循环把表头切回可拖拽；与短时 ``ResizeToContents`` 初始化配合（避免长期占用该模式）。"""
        self._header_interactive_switch_seq += 1
        seq = self._header_interactive_switch_seq
        QTimer.singleShot(0, lambda s=seq: self._switch_horizontal_header_to_interactive(s))

    def _switch_horizontal_header_to_interactive(self, seq: int) -> None:
        if seq != self._header_interactive_switch_seq or not is_alive(self._table):
            return
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)

    def _config_for_current_sheet(self, raw_cfg: object, cols: list[str]) -> dict | None:
        if not isinstance(raw_cfg, dict):
            return None
        if is_workbook_extension(self._host.file_format):
            sheets = raw_cfg.get(_COLUMN_CONFIG_SHEETS_KEY)
            sheet = self._host.current_sheet_name.strip()
            if isinstance(sheets, dict) and sheet:
                cfg = sheets.get(sheet)
                if isinstance(cfg, dict):
                    return cfg
            if self._config_intersects(raw_cfg, cols):
                return raw_cfg
            return None
        return raw_cfg

    def _config_intersects(self, cfg: dict, cols: list[str]) -> bool:
        col_set = set(cols)
        for key in ("visible_columns", "editable_columns", _AUTOFIT_COLUMNS_KEY):
            values = cfg.get(key)
            if isinstance(values, list) and any(str(v) in col_set for v in values):
                return True
        return False

    def _all_columns(self) -> list[str]:
        return [str(c) for c in self._model.dataframe.columns]


__all__ = [
    "DEFAULT_AUTOFIT_COLUMN_COUNT",
    "MAX_CELLS_FOR_COLUMN_AUTOSIZE",
    "MAX_COLUMNS_FOR_AUTO_RESIZE",
    "ColumnConfigHost",
    "SpreadsheetColumnConfigController",
    "auto_column_width_heuristic_ok",
]
