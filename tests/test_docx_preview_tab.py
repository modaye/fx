"""Word 预览 Tab：打开示例文档后应由 QWebView 完成渲染。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Signal

from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.ui.signals import AppSignals
from fx.ui.tabs.docx_preview_tab import DocxPreviewTab

_SAMPLE = Path(__file__).resolve().parents[1] / "examples" / "安全目标.docx"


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


def test_docx_preview_tab_renders_sample(qtbot, vfs: VirtualFsService) -> None:  # noqa: ANN001
    node = vfs.create_file(ROOT_NODE_ID, "安全目标.docx", _SAMPLE.read_bytes())
    tab = DocxPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    qtbot.addWidget(tab)
    tab.resize(900, 640)
    tab.show()

    qtbot.waitUntil(lambda: tab._render_ready, timeout=20000)  # noqa: SLF001
    assert "安全目标" in tab._status.text()  # noqa: SLF001
    tab.prepare_destroy()
