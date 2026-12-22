"""Word 预览页签：重新注册后按 ``.docx`` 打开，而不是交给系统程序。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from fx.services.virtual_fs import VirtualFsService
from fx.ui.tabs import DocxPreviewTabProvider, build_default_special_tab_registry
from fx.ui.tabs.tab_registry import TabOpenContext


class _FakeNode:
    """只提供页签匹配需要的节点字段。"""

    def __init__(self, name: str, *, is_file: bool = True, mime_type: str = "") -> None:
        self.name = name
        self.is_file = is_file
        self.mime_type = mime_type


class _FakeHost:
    """最小宿主：页签匹配不依赖真实主窗口。"""

    def __init__(self) -> None:
        class _Signals(QObject):
            status_message = Signal(str, int)

        self.signals = _Signals()


def _context(vfs: VirtualFsService, name: str, *, is_file: bool = True, mime: str = "") -> TabOpenContext:
    return TabOpenContext(
        node_id="n1",
        node=_FakeNode(name, is_file=is_file, mime_type=mime),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )


def test_docx_provider_matches_word_files(vfs: VirtualFsService) -> None:
    provider = DocxPreviewTabProvider()

    assert provider.applies_to(_context(vfs, "方案.docx")) is True
    assert provider.applies_to(_context(vfs, "方案.DOCX")) is True
    assert provider.applies_to(
        _context(
            vfs,
            "方案.bin",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ) is True
    assert provider.applies_to(_context(vfs, "说明.pdf")) is False
    assert provider.applies_to(_context(vfs, "方案.docx", is_file=False)) is False


def test_registry_resolves_docx_to_qwebview_preview(vfs: VirtualFsService) -> None:
    provider = build_default_special_tab_registry().resolve(_context(vfs, "安全目标.docx"))
    assert isinstance(provider, DocxPreviewTabProvider)
