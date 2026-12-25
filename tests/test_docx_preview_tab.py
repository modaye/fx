"""Word 预览 Tab：打开示例文档后应由 QWebView 完成渲染。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QLabel, QPushButton

from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.signals import AppSignals
from fx.ui.tabs.docx_preview_tab import DocxPreviewTab

_SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "安全目标.docx"
"""本地样例文档。``examples/`` 不入库，缺文件时跳过渲染用例。"""

requires_sample = pytest.mark.skipif(
    not _SAMPLE.is_file(),
    reason=f"缺少样例文档 {_SAMPLE.name}（examples/ 不入库）",
)

requires_webview_platform = pytest.mark.skipif(
    os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="offscreen 平台下 QWebView 加载页面会直接崩溃，渲染用例需在有窗口平台运行",
)
"""``QWebView`` 是原生窗口，offscreen 平台没有可用的渲染后端，一加载就访问冲突。"""


class _FakeEdits(QObject):
    """预览 Tab 只订阅提交信号，并在刷新时询问代次是否仍有效。"""

    committed = Signal(object)

    def is_current(self, node_id: str, generation: int) -> bool:
        del node_id, generation
        return True


class _FakeHost:
    """最小宿主：提供预览 Tab 需要的信号、外部编辑服务和临时文件注销。"""

    def __init__(self) -> None:
        self.signals = AppSignals()
        self.external_edits = _FakeEdits()
        self.unregistered: list[Path] = []

    def unregister_external_temp_path(self, path: Path) -> None:
        self.unregistered.append(path)

    def open_node_with_system_default(self, node_id: str, **_kwargs) -> None:  # noqa: ANN003
        del node_id


@requires_sample
@requires_webview_platform
def test_docx_preview_tab_renders_sample(qtbot, vfs: VirtualFsService) -> None:  # noqa: ANN001
    node = vfs.create_file(ROOT_NODE_ID, "安全目标.docx", _SAMPLE.read_bytes())
    tab = DocxPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    qtbot.addWidget(tab)
    tab.resize(900, 640)
    tab.show()

    qtbot.waitUntil(lambda: tab._render_ready, timeout=20000)  # noqa: SLF001
    # 页签里只剩网页预览区：没有工具条、状态行和说明行。
    assert tab.findChildren(QPushButton) == []
    assert tab.findChildren(QLabel) == []
    tab.prepare_destroy()
