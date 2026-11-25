"""表格视图的行勾选外壳：行头复选框、左上角全选按钮与列宽右键菜单。

``QTableView`` 自带的行头只显示行号，这里换成按源模型行号绘制复选框的
:class:`RowSelectionHeader`，并在左上角放一个三态全选按钮（Qt 的 corner button 不支持
自定义绘制）。列宽自适应的安全上限判定放在 :func:`autofit_all_warning`，菜单只负责执行。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QRect, Qt, QSortFilterProxyModel, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QHeaderView,
    QMenu,
    QStyle,
    QStyleOptionButton,
    QTableView,
    QWidget,
)

from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.qt_lifetime import is_alive
from fx.ui.tabs.spreadsheet_columns import (
    MAX_CELLS_FOR_COLUMN_AUTOSIZE,
    MAX_COLUMNS_FOR_AUTO_RESIZE,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QMouseEvent


class TableChromeSink(Protocol):
    """外壳需要回写表格页的三件事：状态栏文案、底部行汇总、表头列宽模式回收。"""

    def emit_status(self, message: str, timeout_ms: int) -> None:
        """状态栏短消息。"""

    def update_preview_status(self) -> None:
        """勾选数变了，重画表格下方的汇总行。"""

    def schedule_header_interactive_switch(self) -> None:
        """整表自适应结束后，把表头切回可拖拽（由列宽策略决定何时生效）。"""


def autofit_all_warning(column_count: int, row_count: int) -> tuple[str, int] | None:
    """整表自适应超出安全上限时返回「文案 + 停留毫秒」；可以安全执行时返回 ``None``。"""
    if column_count > MAX_COLUMNS_FOR_AUTO_RESIZE:
        return (
            f"当前共 {column_count} 列，超过全表自适应列数上限（{MAX_COLUMNS_FOR_AUTO_RESIZE}），"
            "请使用「自适应列宽」逐列操作，以免界面长时间无响应。",
            7000,
        )
    cells = column_count * row_count
    if cells > MAX_CELLS_FOR_COLUMN_AUTOSIZE:
        return (
            f"当前约 {row_count} 行 × {column_count} 列（约 {cells} 格），超过全表自适应安全上限 "
            f"（{MAX_CELLS_FOR_COLUMN_AUTOSIZE} 格），批量测量会长时间阻塞界面。"
            "请逐列「自适应列宽」或先缩小筛选范围。",
            9000,
        )
    return None


class CornerToggleButton(QCheckBox):
    """表头左上角全选/取消勾选。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("全选", parent)
        self.setTristate(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("compact", True)
        self.setProperty("headerToggle", True)

    def sync_state(self, checked_count: int, row_count: int) -> None:
        if row_count <= 0 or checked_count <= 0:
            self.setCheckState(Qt.CheckState.Unchecked)
            self.setToolTip("点击全选当前数据")
            return
        if checked_count >= row_count:
            self.setCheckState(Qt.CheckState.Checked)
            self.setToolTip("点击取消全选")
            return
        self.setCheckState(Qt.CheckState.PartiallyChecked)
        self.setToolTip("当前为部分选中，点击全选")


class RowSelectionHeader(QHeaderView):
    """行头勾选（基于源模型行号）。"""

    def __init__(self, model: DataFrameTableModel, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._model = model
        self.setSectionsClickable(True)
        self.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumWidth(56)

    def paintSection(self, painter: QPainter, rect: QRect, logical_index: int) -> None:  # noqa: N802
        super().paintSection(painter, rect, logical_index)

        if logical_index < 0:
            return

        option = QStyleOptionButton()
        option.state = QStyle.StateFlag.State_Enabled
        if self._model.is_row_checked(logical_index):
            option.state |= QStyle.StateFlag.State_On
        else:
            option.state |= QStyle.StateFlag.State_Off

        indicator_rect = self.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator,
            option,
            self,
        )
        option.rect = QRect(
            rect.left() + 6,
            rect.center().y() - indicator_rect.height() // 2,
            indicator_rect.width(),
            indicator_rect.height(),
        )
        self.style().drawControl(
            QStyle.ControlElement.CE_CheckBox,
            option,
            painter,
            self,
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        index = self.logicalIndexAt(event.pos())
        if index >= 0:
            self._model.toggle_row_checked(index)
        super().mousePressEvent(event)


class SpreadsheetTableChrome:
    """将行头、全选按钮与列宽菜单装到已有的 ``QTableView`` 上。"""

    _CORNER_MIN_WIDTH = 72

    def __init__(
        self,
        table: QTableView,
        model: DataFrameTableModel,
        proxy: QSortFilterProxyModel,
        sink: TableChromeSink,
    ) -> None:
        self._table = table
        self._model = model
        self._proxy = proxy
        self._sink = sink

        row_header = RowSelectionHeader(model, table)
        # 行高固定后，滚动只取可见格子，不再为每一行测量高度。
        row_header.setDefaultSectionSize(28)
        row_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.setVerticalHeader(row_header)

        self._corner = self._install_corner_toggle(table)

        header = table.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._show_context_menu)
        model.headerDataChanged.connect(lambda *_: self.on_header_state_changed())

    @property
    def corner(self) -> CornerToggleButton:
        """左上角全选按钮（三态由 :meth:`refresh_geometry` 同步）。"""
        return self._corner

    def refresh_geometry(self) -> None:
        """按当前表头尺寸摆放全选按钮，并同步它的三态。"""
        if not is_alive(self._table):
            return
        frame = self._table.frameWidth()
        header_height = self._table.horizontalHeader().height()
        header_width = max(self._table.verticalHeader().width(), self._CORNER_MIN_WIDTH)
        self._corner.setGeometry(
            frame + 2,
            frame,
            max(header_width - 4, 56),
            header_height,
        )
        self._corner.raise_()
        self._corner.sync_state(self._model.checked_count(), self._model.rowCount())

    def on_header_state_changed(self) -> None:
        """行勾选列变化后刷新按钮状态与底部汇总。"""
        if not is_alive(self._table):
            return
        self.refresh_geometry()
        self._sink.update_preview_status()

    def _install_corner_toggle(self, table: QTableView) -> CornerToggleButton:
        table.setCornerButtonEnabled(False)
        corner = CornerToggleButton(table)
        corner.clicked.connect(self._toggle_all_rows)
        table.horizontalHeader().geometriesChanged.connect(self.refresh_geometry)
        table.verticalHeader().geometriesChanged.connect(self.refresh_geometry)
        QTimer.singleShot(0, self.refresh_geometry)
        return corner

    def _toggle_all_rows(self) -> None:
        should_check_all = self._model.checked_count() != self._model.rowCount()
        self._model.set_all_checked(should_check_all)
        self.refresh_geometry()
        self._sink.emit_status("已全选当前数据" if should_check_all else "已取消全选", 2000)
        self._sink.update_preview_status()

    def _show_context_menu(self, pos: QPoint) -> None:
        header = self._table.horizontalHeader()
        col = header.logicalIndexAt(pos)
        if col < 0:
            return
        menu = QMenu(self._table)
        act_auto_fit = menu.addAction("自适应列宽")
        act_auto_fit_all = menu.addAction("自适应所有列宽")
        action = menu.exec(header.mapToGlobal(pos))
        if action == act_auto_fit:
            self._table.resizeColumnToContents(col)
        elif action == act_auto_fit_all:
            warning = autofit_all_warning(self._model.columnCount(), self._proxy.rowCount())
            if warning is not None:
                self._sink.emit_status(warning[0], warning[1])
            else:
                header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
                self._sink.schedule_header_interactive_switch()


__all__ = [
    "CornerToggleButton",
    "RowSelectionHeader",
    "SpreadsheetTableChrome",
    "TableChromeSink",
    "autofit_all_warning",
]
