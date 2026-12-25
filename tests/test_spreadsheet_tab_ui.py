"""表格 Tab 控件搭建：结构、默认可见性与工具栏回调的接线。

``SpreadsheetTab`` 的控件全部由 :func:`build_spreadsheet_tab_ui` 一次建好，
这里脱离 Tab 直接验证构建结果，避免任何预览加载路径。
"""

from __future__ import annotations

from PySide6.QtWidgets import QFrame, QWidget

from fx.ui.tabs.spreadsheet_tab_ui import (
    SpreadsheetCellDelegate,
    SpreadsheetTabUi,
    SpreadsheetTabUiHooks,
    build_spreadsheet_tab_ui,
)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def sheet_changed(self, name: str) -> None:
        self.calls.append(("sheet", name))

    def search_changed(self, text: str) -> None:
        self.calls.append(("search", text))

    def open_in_excel(self) -> None:
        self.calls.append(("excel", None))

    def configure_columns(self) -> None:
        self.calls.append(("columns", None))


def _build(qtbot) -> tuple[QWidget, SpreadsheetTabUi, _Recorder]:  # noqa: ANN001
    tab = QWidget()
    qtbot.addWidget(tab)
    rec = _Recorder()
    ui = build_spreadsheet_tab_ui(
        tab,
        SpreadsheetTabUiHooks(
            sheet_changed=rec.sheet_changed,
            search_changed=rec.search_changed,
            open_in_excel=rec.open_in_excel,
            configure_columns=rec.configure_columns,
        ),
    )
    return tab, ui, rec


def test_builds_expected_widget_hierarchy(qtbot) -> None:  # noqa: ANN001
    tab, ui, _ = _build(qtbot)

    assert tab.layout() is not None
    assert ui.stack.parent() is tab
    assert ui.stack.currentWidget() is ui.busy
    assert ui.content.parent() is ui.stack
    assert ui.stack.count() == 2
    assert ui.table.viewport() is not None


def test_toolbar_labels_and_default_visibility(qtbot) -> None:  # noqa: ANN001
    _tab, ui, _ = _build(qtbot)

    assert ui.sheet_label.text() == "工作表:"
    assert ui.sheet_combo.minimumWidth() == 150
    assert ui.search.placeholderText() == "筛选显示…"
    assert ui.search.isClearButtonEnabled()
    assert ui.search.maximumWidth() == 280
    assert ui.config_btn.text() == "列配置"
    assert ui.config_btn.toolTip() == "配置表格中显示的列（只读预览下不可编辑单元格）"
    assert ui.excel_open_btn.text() == "Excel打开"
    assert ui.excel_open_btn.isHidden()
    assert ui.generation_actions.isHidden()
    assert ui.more_generation_btn.text() == "更多生成"
    assert ui.more_generation_btn.isHidden()
    assert ui.validate_tpl_btn.text() == "校验模板标记"
    assert ui.validate_tpl_btn.isHidden()
    assert ui.goal_seek_actions.isHidden()


def test_preview_table_is_read_only_and_unsorted(qtbot) -> None:  # noqa: ANN001
    _tab, ui, _ = _build(qtbot)

    assert ui.table.model() is ui.proxy
    assert ui.proxy.sourceModel() is ui.model
    assert ui.proxy.filterKeyColumn() == -1
    # 隔行底色会盖住选中态，改用网格线区分行；焦点虚线框也由代理去掉。
    assert not ui.table.alternatingRowColors()
    assert ui.table.showGrid()
    assert isinstance(ui.table.itemDelegate(), SpreadsheetCellDelegate)
    assert not ui.table.wordWrap()
    assert not ui.table.isSortingEnabled()
    assert ui.table.editTriggers() == ui.table.EditTrigger.NoEditTriggers
    assert ui.table.selectionBehavior() == ui.table.SelectionBehavior.SelectItems
    assert ui.table.selectionMode() == ui.table.SelectionMode.ExtendedSelection
    assert ui.table.horizontalHeader().defaultSectionSize() == 120
    assert not ui.table.horizontalHeader().stretchLastSection()
    assert not ui.table.horizontalHeader().isSortIndicatorShown()


def test_preview_frame_wraps_table_with_border_style(qtbot) -> None:  # noqa: ANN001
    _tab, ui, _ = _build(qtbot)

    frame = ui.table.parentWidget()
    assert isinstance(frame, QFrame)
    assert frame.objectName() == "spreadsheetPreviewFrame"
    # 预览框跟表体一致：直角、细边框、白底，不再用圆角。
    sheet = frame.styleSheet()
    assert "border: 1px solid #D4D4D4" in sheet
    assert "border-radius: 0" in sheet
    assert "background-color: #FFFFFF" in sheet


def test_search_and_sheet_combo_forward_to_hooks(qtbot) -> None:  # noqa: ANN001
    _tab, ui, rec = _build(qtbot)

    ui.search.setText("数量")
    ui.sheet_combo.addItem("甲表")
    ui.sheet_combo.setCurrentIndex(0)

    assert ("search", "数量") in rec.calls
    assert ("sheet", "甲表") in rec.calls


def test_buttons_forward_to_hooks(qtbot) -> None:  # noqa: ANN001
    _tab, ui, rec = _build(qtbot)

    ui.excel_open_btn.click()
    ui.config_btn.click()

    assert ("excel", None) in rec.calls
    assert ("columns", None) in rec.calls


def test_status_label_uses_secondary_property(qtbot) -> None:  # noqa: ANN001
    _tab, ui, _ = _build(qtbot)

    assert ui.status.property("secondary") is True
