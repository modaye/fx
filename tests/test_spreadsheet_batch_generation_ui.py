"""批量生成控制器：按规则为每一列、每一种模板格式显示按钮。

用假的表格页替身驱动 :class:`SpreadsheetBatchGenerationController`，
只验证按钮可见性、文案与行归类，不启动任何后台线程。
另含 T-batch-stale：工作区表读失败或内容已变且解析失败时，生成必须停止。
"""

from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pandas as pd
import pytest
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from fx.domain.generation_rules import DocumentGenerationRule, default_generation_rules
from fx.core.document.templates.base import TemplateFormat
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsError, VirtualFsService
from fx.features.batch_generation.application.dtos import BatchDocxBatchResult
from fx.features.batch_generation.presentation.batch_generation import SpreadsheetBatchGenerationController
from fx.features.batch_generation.presentation.generation_worker import (
    BatchDocxGenerationWorker,
    GenerationSourceError,
    resolve_generation_dataframe,
)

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


def _xlsx_bytes(frame: pd.DataFrame) -> bytes:
    """把测试表写成 xlsx 字节，供摘要与解析失败用例使用。"""
    buffer = BytesIO()
    frame.to_excel(buffer, index=False)
    return buffer.getvalue()


def _snapshot_frame() -> pd.DataFrame:
    """点击生成时留在内存里的旧表。"""
    return pd.DataFrame(
        {
            _COLUMN: ["t.docx"],
            _SAVE_COLUMN: ["old.docx"],
            "名称": ["旧值"],
        },
    )


def _stale_worker(
    workspace_root: Path,
    data_node_id: str,
    output_parent_id: str,
    snapshot: pd.DataFrame,
    source_sha256: str,
) -> BatchDocxGenerationWorker:
    """构造会在生成前核对工作区字节的 worker。"""
    return BatchDocxGenerationWorker(
        workspace_root,
        data_node_id,
        snapshot,
        [0],
        _COLUMN,
        _SAVE_COLUMN,
        output_parent_id,
        "auto_rename",
        template_format=TemplateFormat.WORD,
        file_name="数据.xlsx",
        sheet_name="Sheet1",
        file_format=".xlsx",
        source_sha256=source_sha256,
    )


def _run_worker(worker: BatchDocxGenerationWorker) -> tuple[list[str], list[object]]:
    """在当前线程执行 worker，收集失败文案与成功结果。"""
    failures: list[str] = []
    successes: list[object] = []
    worker.failed.connect(failures.append)
    worker.finished_ok.connect(successes.append)
    worker.run()
    return failures, successes


def test_batch_stale_unreadable_workspace_bytes_raise() -> None:
    """T-batch-stale：工作区字节读不到时不得退回点击时快照。"""
    snapshot = _snapshot_frame()
    with pytest.raises(GenerationSourceError, match="重新加载"):
        resolve_generation_dataframe(
            snapshot,
            source_sha256="abc",
            workspace_bytes=None,
            row_indices=[0],
            load_fresh=lambda data: snapshot,
        )


def test_batch_stale_parse_failure_after_digest_change_raises() -> None:
    """T-batch-stale：摘要已变但新表解析失败时必须报错。"""
    snapshot = _snapshot_frame()

    def load_fresh(data: bytes) -> pd.DataFrame:
        raise ValueError("损坏的工作簿")

    with pytest.raises(GenerationSourceError, match="重新加载"):
        resolve_generation_dataframe(
            snapshot,
            source_sha256="stale",
            workspace_bytes=b"not-a-workbook",
            row_indices=[0],
            load_fresh=load_fresh,
        )


def test_batch_stale_unchanged_digest_keeps_memory_table() -> None:
    """T-batch-stale：摘要未变时继续使用内存表，即使重新解析会失败。"""
    snapshot = _snapshot_frame()
    raw = b"same-bytes"
    digest = hashlib.sha256(raw).hexdigest()
    calls = {"n": 0}

    def load_fresh(data: bytes) -> pd.DataFrame:
        calls["n"] += 1
        raise ValueError("不应解析")

    out = resolve_generation_dataframe(
        snapshot,
        source_sha256=digest,
        workspace_bytes=raw,
        row_indices=[0],
        load_fresh=load_fresh,
    )
    assert calls["n"] == 0
    assert out.iat[0, 2] == "旧值"


def test_batch_stale_read_failure_does_not_generate_from_snapshot(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """T-batch-stale：读表失败时生成失败，且不按旧表写出文件。"""
    snapshot = _snapshot_frame()
    raw = _xlsx_bytes(snapshot)
    parent = vfs.create_folder(ROOT_NODE_ID, "batch_stale_read")
    data = vfs.create_file(parent.id, "数据.xlsx", raw)
    vfs.create_file(parent.id, "t.docx", b"template")
    worker = _stale_worker(
        workspace_root,
        data.id,
        parent.id,
        snapshot,
        hashlib.sha256(raw).hexdigest(),
    )
    original_read = VirtualFsService.read_file_bytes

    def fail_data_node(self: VirtualFsService, node_id: str) -> bytes:
        if node_id == data.id:
            raise VirtualFsError("blob 读取失败")
        return original_read(self, node_id)

    with (
        patch.object(VirtualFsService, "read_file_bytes", fail_data_node),
        patch(
            "fx.features.batch_generation.presentation.generation_worker.BatchDocxGenerationService.run",
        ) as generate,
    ):
        failures, successes = _run_worker(worker)

    generate.assert_not_called()
    assert successes == []
    assert failures
    assert "重新加载" in failures[0]
    names = {child.name for child in vfs.list_children(parent.id)}
    assert "old.docx" not in names


def test_batch_stale_changed_bytes_parse_failure_does_not_generate_from_snapshot(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """T-batch-stale：内容已变且解析失败时生成失败，且不按旧表写出文件。"""
    snapshot = _snapshot_frame()
    raw = _xlsx_bytes(snapshot)
    parent = vfs.create_folder(ROOT_NODE_ID, "batch_stale_parse")
    data = vfs.create_file(parent.id, "数据.xlsx", raw)
    vfs.create_file(parent.id, "t.docx", b"template")
    vfs.write_file_bytes(data.id, b"not-a-workbook")
    worker = _stale_worker(
        workspace_root,
        data.id,
        parent.id,
        snapshot,
        hashlib.sha256(raw).hexdigest(),
    )

    with patch(
        "fx.features.batch_generation.presentation.generation_worker.BatchDocxGenerationService.run",
    ) as generate:
        failures, successes = _run_worker(worker)

    generate.assert_not_called()
    assert successes == []
    assert failures
    assert "重新加载" in failures[0]
    names = {child.name for child in vfs.list_children(parent.id)}
    assert "old.docx" not in names


def test_batch_stale_unchanged_digest_generates_from_memory_table(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """T-batch-stale：摘要未变时仍把内存表交给生成服务。"""
    snapshot = _snapshot_frame()
    raw = _xlsx_bytes(snapshot)
    parent = vfs.create_folder(ROOT_NODE_ID, "batch_stale_same")
    data = vfs.create_file(parent.id, "数据.xlsx", raw)
    worker = _stale_worker(
        workspace_root,
        data.id,
        parent.id,
        snapshot,
        hashlib.sha256(raw).hexdigest(),
    )
    captured: dict[str, pd.DataFrame] = {}

    def fake_run(self: object, vfs_service: VirtualFsService, **kwargs: Any) -> BatchDocxBatchResult:
        del self, vfs_service
        captured["df"] = kwargs["df"]
        return BatchDocxBatchResult(success=1)

    with patch(
        "fx.features.batch_generation.presentation.generation_worker.BatchDocxGenerationService.run",
        fake_run,
    ):
        failures, successes = _run_worker(worker)

    assert failures == []
    assert successes
    assert captured["df"].iat[0, 2] == "旧值"
