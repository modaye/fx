"""批量生成控制器：按规则为每一列、每一种模板格式显示按钮。

用假的表格页替身驱动 :class:`SpreadsheetBatchGenerationController`，
只验证按钮可见性、文案与行归类，不启动任何后台线程。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from fx.domain.generation_rules import DocumentGenerationRule, default_generation_rules
from fx.services.template_engine.base import TemplateFormat
from fx.features.batch_generation.presentation.batch_generation import SpreadsheetBatchGenerationController

_COLUMN = "模板文件"
_SAVE_COLUMN = "保存文件名"


@pytest.fixture(autouse=True)
def _default_rules(monkeypatch: pytest.MonkeyPatch):
    """测试不读本机已保存的生成规则，默认只用内置的「模板文件」列。"""
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        default_generation_rules,
    )


class _FakeSheet:
    """满足 :class:`BatchGenerationSheet` 协议的最小替身。"""

    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame
        self.statuses: list[str] = []
        self._widget = QWidget()

    node_id = "data-node"
    file_name = "数据.xlsx"
    file_format = ".xlsx"

    @property
    def vfs(self) -> Any:
        return None

    def anchor(self) -> QWidget:
        return self._widget

    def feature_host(self) -> Any:
        return None

    def task_status_bar(self) -> Any:
        return None

    def preview_signals(self) -> Any:
        return None

    def rows_still_loading(self) -> bool:
        return False

    def checked_source_rows(self) -> list[int]:
        return []

    def preview_dataframe(self) -> pd.DataFrame:
        return self._frame

    def preview_column_names(self) -> list[str]:
        return [str(c) for c in self._frame.columns]

    def source_sha256(self) -> str:
        return ""

    def active_sheet_name(self) -> str:
        return "Sheet1"

    def generation_sheet_label(self) -> str:
        return "Sheet1"

    def workspace_root(self) -> Path | None:
        return None

    def output_parent_id(self) -> str:
        return "root"

    def emit_status(self, message: str, timeout_ms: int) -> None:
        self.statuses.append(message)

    def update_preview_status(self) -> None:
        return None

    def font(self) -> Any:
        return self._widget.font()


def _controller(qtbot, frame: pd.DataFrame):
    """用 qtbot 保证 QApplication 存在后再建按钮与字体。"""
    sheet = _FakeSheet(frame)
    qtbot.addWidget(sheet.anchor())
    actions = QWidget()
    layout = QHBoxLayout(actions)
    more = QPushButton("更多生成")
    validate = QPushButton("校验模板标记")
    for widget in (actions, more, validate):
        qtbot.addWidget(widget)
    controller = SpreadsheetBatchGenerationController(sheet, actions, layout, more, validate)
    controller.refresh_actions()
    return controller, sheet, layout, more, validate


def _button_texts(layout: QHBoxLayout) -> list[str]:
    texts: list[str] = []
    for index in range(layout.count()):
        widget = layout.itemAt(index).widget()
        if widget is not None:
            texts.append(widget.text())
    return texts


def test_both_buttons_visible_when_templates_are_mixed(qtbot) -> None:
    frame = pd.DataFrame({_COLUMN: ["a.docx", "b.xlsx"], _SAVE_COLUMN: ["a", "b"]})
    _controller_obj, _sheet, layout, more, validate = _controller(qtbot, frame)
    texts = _button_texts(layout)

    assert len(texts) == 2
    assert "Word" in texts[0]
    assert "Excel" in texts[1]
    assert "Sheet1" in texts[0]
    assert more.isHidden()
    assert not validate.isHidden()


def test_only_word_button_visible_for_docx_templates(qtbot) -> None:
    frame = pd.DataFrame({_COLUMN: ["a.docx"], _SAVE_COLUMN: ["a"]})
    _c, _sheet, layout, _more, _validate = _controller(qtbot, frame)

    texts = _button_texts(layout)
    assert len(texts) == 1
    assert "Word" in texts[0]
    assert "Excel" not in texts[0]


def test_only_excel_button_visible_for_xlsx_templates(qtbot) -> None:
    frame = pd.DataFrame({_COLUMN: ["b.xlsx"], _SAVE_COLUMN: ["b"]})
    _c, _sheet, layout, _more, _validate = _controller(qtbot, frame)

    texts = _button_texts(layout)
    assert len(texts) == 1
    assert "Excel" in texts[0]


def test_unknown_suffix_hides_generation_buttons(qtbot) -> None:
    frame = pd.DataFrame({_COLUMN: ["c.doc"], _SAVE_COLUMN: ["c"]})
    _c, _sheet, layout, more, validate = _controller(qtbot, frame)

    assert _button_texts(layout) == []
    assert more.isHidden()
    assert not validate.isHidden()


def test_missing_save_column_hides_buttons_and_reports_reason(qtbot) -> None:
    frame = pd.DataFrame({_COLUMN: ["a.docx", "b.xlsx"]})
    _c, sheet, layout, more, validate = _controller(qtbot, frame)

    assert _button_texts(layout) == []
    assert more.isHidden()
    assert validate.isHidden()
    assert any("保存文件名列" in message for message in sheet.statuses)


def test_custom_filename_column_enables_generation(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """保存列用业务列名时，只要规则里配上正则就能生成，不再依赖「保存文件名」。"""
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        lambda: [
            DocumentGenerationRule(
                id="luoxian",
                label="落线",
                header_pattern=r"^落线模板$",
                filename_header_pattern=r"^落线保存名$",
            ),
        ],
    )
    frame = pd.DataFrame({"落线模板": ["a.docx"], "落线保存名": ["报告/a"]})
    controller, _sheet, layout, _more, _validate = _controller(qtbot, frame)

    assert _button_texts(layout) == ["生成落线Word文档"]
    target = controller.targets_for(TemplateFormat.WORD)[0]
    assert target.filename_column == "落线保存名"


def test_ambiguous_filename_column_hides_buttons(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """保存列正则命中两列时同样不显示按钮，并在状态栏说明。"""
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        lambda: [
            DocumentGenerationRule(
                id="luoxian",
                label="落线",
                header_pattern=r"^落线模板$",
                filename_header_pattern="保存名",
            ),
        ],
    )
    frame = pd.DataFrame(
        {
            "落线模板": ["a.docx"],
            "甲保存名": ["a"],
            "乙保存名": ["b"],
        },
    )
    _c, sheet, layout, _more, validate = _controller(qtbot, frame)

    assert _button_texts(layout) == []
    assert validate.isHidden()
    assert any("保存文件名列" in message for message in sheet.statuses)


def test_ambiguous_rule_hides_buttons(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """一条规则命中两列时不显示按钮。"""
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        lambda: [
            DocumentGenerationRule(id="wide", label="宽", header_pattern="模板"),
        ],
    )
    frame = pd.DataFrame(
        {
            "封网模板": ["a.docx"],
            "落线模板": ["b.docx"],
            _SAVE_COLUMN: ["a"],
        },
    )
    _c, sheet, layout, _more, validate = _controller(qtbot, frame)

    assert _button_texts(layout) == []
    assert validate.isHidden()
    assert any("模板列" in message for message in sheet.statuses)


def test_overflow_rules_keep_three_buttons_and_a_menu(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """超过 3 个入口时，前 3 个直接显示，其余进「更多生成」。"""
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        lambda: [
            DocumentGenerationRule(id=name, label=name, header_pattern=f"^{name}模板$")
            for name in ("甲", "乙", "丙", "丁")
        ],
    )
    frame = pd.DataFrame(
        {
            "甲模板": ["a.docx"],
            "乙模板": ["b.docx"],
            "丙模板": ["c.xlsx"],
            "丁模板": ["d.docx"],
            _SAVE_COLUMN: ["a"],
        },
    )
    _c, _sheet, layout, more, _validate = _controller(qtbot, frame)

    assert _button_texts(layout) == ["生成甲Word文档", "生成乙Word文档", "生成丙Excel文档"]
    assert not more.isHidden()
    menu = more.menu()
    assert menu is not None
    assert [action.text() for action in menu.actions()] == ["生成丁Word文档"]


def test_mixed_formats_in_one_column_make_two_buttons(qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "fx.features.batch_generation.presentation.batch_generation.read_document_generation_rules",
        lambda: [DocumentGenerationRule(id="luoxian", label="落线", header_pattern=r"^落线模板$")],
    )
    frame = pd.DataFrame({"落线模板": ["a.docx", "b.xlsx"], _SAVE_COLUMN: ["a", "b"]})
    controller, _sheet, layout, more, _validate = _controller(qtbot, frame)

    assert _button_texts(layout) == ["生成落线Word文档", "生成落线Excel文档"]
    assert more.isHidden()
    assert controller.targets_for(TemplateFormat.WORD)[0].rows == (0,)
    assert controller.targets_for(TemplateFormat.EXCEL)[0].rows == (1,)


@pytest.mark.parametrize("template_format", list(TemplateFormat))
def test_entry_rows_match_format(qtbot, template_format: TemplateFormat) -> None:
    frame = pd.DataFrame(
        {_COLUMN: ["a.docx", "b.xlsx", "c.docx"], _SAVE_COLUMN: ["a", "b", "c"]},
    )
    controller, *_ = _controller(qtbot, frame)
    targets = controller.targets_for(template_format)

    assert len(targets) == 1
    if template_format is TemplateFormat.WORD:
        assert targets[0].rows == (0, 2)
    else:
        assert targets[0].rows == (1,)
