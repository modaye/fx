"""表格 Tab 的控件搭建：工具栏、工作表切换、预览表格与状态行。

控件全部以传入的父控件构造，构建完成后由 :class:`~fx.ui.tabs.spreadsheet_tab.SpreadsheetTab`
持有并继续绑定模型与协作者；本模块不保存任何状态。

批量生成入口按规则动态生成按钮：一条规则唯一对上一列模板时，
Word 与 Excel 各出现一个「生成…文档」按钮。直接显示的按钮最多 3 个，
其余放在「更多生成」菜单里。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from fx.ui.models.dataframe_table_model import DataFrameTableModel
from fx.ui.widgets.busy_indicator import BusyLoadingPanel

class SpreadsheetCellDelegate(QStyledItemDelegate):
    """单元格只保留选中底色，不绘制焦点虚线框。"""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        """绘制前去掉 ``State_HasFocus``，避免 Windows 风格再画一圈焦点框。"""
        opt = QStyleOptionViewItem(option)
        opt.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, opt, index)


__all__ = [
    "SpreadsheetCellDelegate",
    "SpreadsheetTabUi",
    "SpreadsheetTabUiHooks",
    "build_spreadsheet_tab_ui",
]


@dataclass(frozen=True, slots=True)
class SpreadsheetTabUiHooks:
    """搭建过程中需要连到 Tab 上的交互回调。"""

    sheet_changed: Callable[[str], None]
    search_changed: Callable[[str], None]
    open_in_excel: Callable[[], None]
    configure_columns: Callable[[], None]


@dataclass(frozen=True, slots=True)
class SpreadsheetTabUi:
    """搭建完成的控件集合（名称与 Tab 上的属性一一对应）。"""

    stack: QStackedWidget
    busy: BusyLoadingPanel
    content: QWidget
    sheet_label: QLabel
    sheet_combo: QComboBox
    search: QLineEdit
    goal_seek_actions: QWidget
    goal_seek_actions_layout: QHBoxLayout
    excel_open_btn: QPushButton
    config_btn: QPushButton
    generation_actions: QWidget
    generation_actions_layout: QHBoxLayout
    more_generation_btn: QPushButton
    validate_tpl_btn: QPushButton
    model: DataFrameTableModel
    proxy: QSortFilterProxyModel
    table: QTableView
    status: QLabel


def build_spreadsheet_tab_ui(tab: QWidget, hooks: SpreadsheetTabUiHooks) -> SpreadsheetTabUi:
    """按既定层级搭建表格 Tab 的全部控件，并接好四个工具栏/下拉框回调。"""
    root = QVBoxLayout(tab)
    root.setContentsMargins(4, 4, 4, 4)
    root.setSpacing(0)

    stack = QStackedWidget(tab)
    busy = BusyLoadingPanel(
        stack,
        title="正在加载表格",
        subtitle="正在读取文件并解析数据，请稍候。",
        show_bar=True,
    )
    stack.addWidget(busy)

    content = QWidget(stack)
    content_layout = QVBoxLayout(content)
    content_layout.setContentsMargins(4, 4, 4, 4)
    content_layout.setSpacing(4)

    top = QHBoxLayout()
    sheet_label = QLabel("工作表:")
    top.addWidget(sheet_label)
    sheet_combo = QComboBox()
    sheet_combo.setMinimumWidth(150)
    sheet_combo.currentTextChanged.connect(hooks.sheet_changed)
    top.addWidget(sheet_combo)
    top.addSpacing(16)

    search = QLineEdit()
    search.setPlaceholderText("筛选显示…")
    search.setClearButtonEnabled(True)
    search.setMaximumWidth(280)
    search.textChanged.connect(hooks.search_changed)
    top.addWidget(search)
    top.addStretch()

    goal_seek_actions = QWidget(content)
    goal_seek_actions_layout = QHBoxLayout(goal_seek_actions)
    goal_seek_actions_layout.setContentsMargins(0, 0, 0, 0)
    goal_seek_actions_layout.setSpacing(6)
    goal_seek_actions.setVisible(False)
    top.addWidget(goal_seek_actions)

    excel_open_btn = QPushButton("Excel打开")
    excel_open_btn.setToolTip(
        "将工作区中的工作簿导出为临时副本，使用系统默认程序（如 Microsoft Excel）打开；"
        "同一文件已打开时复用临时副本并尝试聚焦；保存后可将更改同步回工作区。",
    )
    excel_open_btn.clicked.connect(hooks.open_in_excel)
    excel_open_btn.setVisible(False)
    top.addWidget(excel_open_btn)

    config_btn = QPushButton("列配置")
    config_btn.setToolTip("配置表格中显示的列（只读预览下不可编辑单元格）")
    config_btn.clicked.connect(hooks.configure_columns)
    top.addWidget(config_btn)

    generation_actions = QWidget(content)
    generation_actions_layout = QHBoxLayout(generation_actions)
    generation_actions_layout.setContentsMargins(0, 0, 0, 0)
    generation_actions_layout.setSpacing(6)
    generation_actions.setVisible(False)
    top.addWidget(generation_actions)

    more_generation_btn = QPushButton("更多生成")
    more_generation_btn.setToolTip("当前表对上的生成入口较多，其余放在这里。")
    more_generation_btn.setVisible(False)
    top.addWidget(more_generation_btn)

    validate_tpl_btn = QPushButton("校验模板标记")
    validate_tpl_btn.setVisible(False)
    top.addWidget(validate_tpl_btn)

    content_layout.addLayout(top)

    model = DataFrameTableModel(read_only=True)
    proxy = QSortFilterProxyModel()
    proxy.setSourceModel(model)
    proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    proxy.setFilterKeyColumn(-1)

    table = QTableView()
    table.setObjectName("spreadsheetPreview")
    table.setModel(proxy)
    table.setItemDelegate(SpreadsheetCellDelegate(table))
    table.setAlternatingRowColors(False)
    table.setShowGrid(True)
    table.setWordWrap(False)
    table.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
    table.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
    table.setSortingEnabled(False)
    table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
    table.horizontalHeader().setSortIndicatorShown(False)
    table.horizontalHeader().setDefaultSectionSize(120)
    table.horizontalHeader().setStretchLastSection(False)
    table.setSelectionBehavior(QTableView.SelectionBehavior.SelectItems)
    table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)

    frame = QFrame(content)
    frame.setObjectName("spreadsheetPreviewFrame")
    frame.setStyleSheet(
        "#spreadsheetPreviewFrame {"
        " border: 1px solid #D4D4D4;"
        " border-radius: 0;"
        " background-color: #FFFFFF;"
        "}",
    )
    fl = QVBoxLayout(frame)
    fl.setContentsMargins(0, 0, 0, 0)
    fl.addWidget(table)
    content_layout.addWidget(frame, 1)

    status = QLabel()
    status.setProperty("secondary", True)
    content_layout.addWidget(status)

    stack.addWidget(content)
    root.addWidget(stack)
    stack.setCurrentWidget(busy)

    return SpreadsheetTabUi(
        stack=stack,
        busy=busy,
        content=content,
        sheet_label=sheet_label,
        sheet_combo=sheet_combo,
        search=search,
        goal_seek_actions=goal_seek_actions,
        goal_seek_actions_layout=goal_seek_actions_layout,
        excel_open_btn=excel_open_btn,
        config_btn=config_btn,
        generation_actions=generation_actions,
        generation_actions_layout=generation_actions_layout,
        more_generation_btn=more_generation_btn,
        validate_tpl_btn=validate_tpl_btn,
        model=model,
        proxy=proxy,
        table=table,
        status=status,
    )
