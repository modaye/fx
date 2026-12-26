"""DWG 预览页签：加载流程、脏标记、写回虚拟文件与临时文件清理。"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox, QWidget

from fx.features.cad.application.api import cad_bytes_digest
from fx.features.cad.infrastructure import CAD_MIME_TYPES, CAD_SUFFIX_SET
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.tabs import DwgPreviewTabProvider, build_default_special_tab_registry
from fx.ui.tabs.tab_registry import TabOpenContext

_REAL_DWG = Path(r"F:\ai20260401\cad-editor\artifacts\n63_roundtrip.dwg")


class _FakeNode:
    """只提供 Tab 与 Provider 需要的节点字段。"""

    def __init__(self, name: str, *, is_file: bool = True, mime_type: str = "") -> None:
        self.name = name
        self.is_file = is_file
        self.mime_type = mime_type


class _FakeHost:
    """最小宿主契约：只提供 status_message 信号与装饰刷新。"""

    def __init__(self) -> None:
        from types import SimpleNamespace

        from PySide6.QtCore import QObject, Signal

        class _Signals(QObject):
            status_message = Signal(str, int)

        self.signals = _Signals()
        self.decoration_refreshes: list[str] = []
        self.external_edits = SimpleNamespace()

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        self.decoration_refreshes.append(node_id)


def _context(vfs: VirtualFsService, node_id: str, name: str, *, mime: str = "") -> TabOpenContext:
    return TabOpenContext(
        node_id=node_id,
        node=_FakeNode(name, mime_type=mime),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------ Provider


def test_provider_matches_dwg_and_dxf_by_extension(vfs: VirtualFsService) -> None:
    provider = DwgPreviewTabProvider()

    assert provider.applies_to(_context(vfs, "n1", "图纸.dwg")) is True
    assert provider.applies_to(_context(vfs, "n2", "图纸.DXF")) is True
    assert provider.applies_to(_context(vfs, "n3", "图纸.pdf")) is False
    assert provider.applies_to(_context(vfs, "n4", "图纸.dwg", mime="image/vnd.dwg")) is True


def test_provider_rejects_folders(vfs: VirtualFsService) -> None:
    provider = DwgPreviewTabProvider()
    ctx = TabOpenContext(
        node_id="n1",
        node=_FakeNode("文件夹.dwg", is_file=False),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )
    assert provider.applies_to(ctx) is False


def test_provider_priority_sits_between_pdf_and_spreadsheet() -> None:
    """CAD 优先级应低于 PDF(100)、高于表格(85)，避免抢走已有类型的打开权。"""
    assert DwgPreviewTabProvider().priority == 88


def test_registry_contains_dwg_provider_when_cadcore_available() -> None:
    from fx.features.cad.infrastructure import is_available

    registry = build_default_special_tab_registry()
    names = [type(provider).__name__ for provider in registry._providers]  # noqa: SLF001

    if is_available():
        assert "DwgPreviewTabProvider" in names
    else:
        assert "DwgPreviewTabProvider" not in names


def test_declared_suffixes_and_mime_are_used() -> None:
    """Provider 必须使用服务层声明的后缀与 MIME，避免两处口径漂移。"""
    assert CAD_SUFFIX_SET == frozenset({".dwg", ".dxf"})
    assert "image/vnd.dxf" in CAD_MIME_TYPES


# ------------------------------------------------------------- Tab 生命周期


@pytest.fixture
def dwg_bytes() -> bytes:
    if not _REAL_DWG.is_file():
        pytest.skip("缺少真实 DWG 样例")
    return _REAL_DWG.read_bytes()


def test_tab_loads_document_and_cleans_up(
    qapp,
    vfs: VirtualFsService,
    workspace_root: Path,
    dwg_bytes: bytes,
) -> None:
    """加载后应有文档、无脏标记；cleanup 后临时文件被删除。"""
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_tab")
    node = vfs.create_file(folder.id, "图纸.dwg", dwg_bytes)
    host = _FakeHost()

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图纸.dwg", host)  # type: ignore[arg-type]
    try:
        assert tab.is_dirty is False
        assert tab._loader.cached_node_ids == (node.id,)  # noqa: SLF001
        temp_count_before = len(_temp_files(tab))
        assert temp_count_before >= 1
    finally:
        _close_tab(qapp, tab)

    assert tab._loader.cached_node_ids == ()  # noqa: SLF001
    assert _temp_files(tab) == []


def test_tab_marks_dirty_on_document_modified(
    qapp,
    vfs: VirtualFsService,
    workspace_root: Path,
    dwg_bytes: bytes,
) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_dirty")
    node = vfs.create_file(folder.id, "图.dwg", dwg_bytes)

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dwg", _FakeHost())  # type: ignore[arg-type]
    try:
        assert tab.is_dirty is False
        tab._on_document_modified()  # noqa: SLF001
        assert tab.is_dirty is True
    finally:
        _close_tab(qapp, tab)


def test_cad_save_refuses_overwrite_when_node_bytes_changed(
    qapp,
    vfs: VirtualFsService,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-cad-save：打开后节点被改写时拒绝覆盖；内容未变时保存成功并更新摘要。"""
    original = b"cad-open-bytes"
    updated = b"cad-updated-elsewhere"
    edited = b"cad-local-edits"
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_optimistic")
    node = vfs.create_file(folder.id, "图.dwg", original)
    host = _FakeHost()

    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Ok),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.No),
    )
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Ok),
    )

    from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab

    tab = DwgPreviewTab(node.id, vfs, host)  # type: ignore[arg-type]
    try:
        qapp.processEvents()
        _attach_open_document(tab, edited, original)

        vfs.write_file_bytes(node.id, updated)
        assert tab.save_to_vfs() is False
        assert vfs.read_file_bytes(node.id) == updated
        assert tab.is_dirty is True

        vfs.write_file_bytes(node.id, original)
        tab._source_digest = cad_bytes_digest(original)  # noqa: SLF001
        assert tab.save_to_vfs() is True
        assert tab.is_dirty is False
        assert vfs.read_file_bytes(node.id) == edited
        assert tab._source_digest == cad_bytes_digest(edited)  # noqa: SLF001
        assert host.decoration_refreshes == [node.id]
    finally:
        _close_tab(qapp, tab)


def test_tab_save_writes_back_to_vfs(
    qapp,
    vfs: VirtualFsService,
    workspace_root: Path,
    dwg_bytes: bytes,
) -> None:
    """写回后节点字节应等于画布保存的内容，且脏标记被清除。"""
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_save")
    node = vfs.create_file(folder.id, "图.dwg", dwg_bytes)
    host = _FakeHost()

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dwg", host)  # type: ignore[arg-type]
    try:
        tab._on_document_modified()  # noqa: SLF001
        assert tab.save_to_vfs() is True
        assert tab.is_dirty is False
        assert vfs.read_file_bytes(node.id)[:4] == dwg_bytes[:4]
        # 保存后应通知树刷新装饰（大小/图标）。
        assert host.decoration_refreshes == [node.id]
    finally:
        _close_tab(qapp, tab)


def test_tab_close_without_changes_needs_no_prompt(
    qapp,
    vfs: VirtualFsService,
    workspace_root: Path,
    dwg_bytes: bytes,
) -> None:
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_close")
    node = vfs.create_file(folder.id, "图.dwg", dwg_bytes)

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dwg", _FakeHost())  # type: ignore[arg-type]
    try:
        assert tab.request_close() is True
    finally:
        _close_tab(qapp, tab)


def test_tab_close_with_changes_can_be_cancelled(
    qapp,
    vfs: VirtualFsService,
    workspace_root: Path,
    dwg_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """用户选择取消时页签不关闭，避免误丢编辑成果。"""
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_cancel")
    node = vfs.create_file(folder.id, "图.dwg", dwg_bytes)

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dwg", _FakeHost())  # type: ignore[arg-type]
    try:
        tab._on_document_modified()  # noqa: SLF001
        monkeypatch.setattr(
            QMessageBox,
            "question",
            staticmethod(lambda *_a, **_k: QMessageBox.StandardButton.Cancel),
        )
        assert tab.request_close() is False
        assert tab.is_dirty is True
    finally:
        _close_tab(qapp, tab)


def test_provider_creates_tab_type(qapp, vfs: VirtualFsService, workspace_root: Path) -> None:
    """Provider 产出的控件类型应为 DwgPreviewTab（依赖不可用时跳过）。"""
    from fx.features.cad.infrastructure import is_available

    if not is_available():
        pytest.skip("cadcore 不可用")

    folder = vfs.create_folder(ROOT_NODE_ID, "cad_type")
    node = vfs.create_file(folder.id, "小.dwg", b"not-a-real-dwg")
    host = _FakeHost()
    ctx = TabOpenContext(
        node_id=node.id,
        node=_FakeNode("小.dwg"),  # type: ignore[arg-type]
        vfs=vfs,
        host=host,  # type: ignore[arg-type]
    )
    tab = DwgPreviewTabProvider().create_tab(ctx)
    try:
        from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab

        assert isinstance(tab, DwgPreviewTab)
    finally:
        _close_tab(qapp, tab)


# ------------------------------------------------------------------ 辅助


class _SavingDocument:
    """把给定字节写到 ``save`` 目标路径，模拟画布文档落盘。"""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def save(self, path: str) -> None:
        Path(path).write_bytes(self._payload)


def _attach_open_document(tab, payload: bytes, source_bytes: bytes) -> None:  # noqa: ANN001
    """
    在页签上挂一份已打开文档，并记下打开时的内容摘要。

    冲突检查只依赖节点字节与 ``_source_digest``，不依赖 ``cadcore`` 是否可用。
    """
    canvas = QWidget()
    canvas.document = _SavingDocument(payload)  # type: ignore[attr-defined]
    tab._canvas = canvas  # noqa: SLF001
    tab._source_digest = cad_bytes_digest(source_bytes)  # noqa: SLF001
    tab._dirty = True  # noqa: SLF001


def _build_tab_and_wait(
    qapp,
    vfs: VirtualFsService,
    node_id: str,
    name: str,
    host: _FakeHost,
):
    """
    构造页签并等待后台加载完成（真实图纸约 0.7s）。

    等待必须让出主线程：若用 ``time.sleep`` / ``msleep`` 阻塞事件循环，
    worker 的 ``finished_ok`` 信号永远投递不到，测试会一直卡住。
    这里用 ``QEventLoop`` 只跑事件、不阻塞线程。
    """
    from PySide6.QtCore import QElapsedTimer, QEventLoop

    from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab

    tab = DwgPreviewTab(node_id, vfs, host)  # type: ignore[arg-type]
    # 构造时已通过 QTimer.singleShot 排程加载；事件循环一跑就会启动，
    # 因此这里只等待，不再重复调用 _begin_load（否则会起两个 worker）。
    counter = {"ticks": 0}
    started = False
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 20000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        counter["ticks"] += 1
        if tab._worker is not None:  # noqa: SLF001
            started = True
        if started and tab._canvas is not None:  # noqa: SLF001
            break
        if started and tab._worker is None and tab._stack.currentWidget() is tab._placeholder:  # noqa: SLF001
            break
    return tab


def _temp_files(tab) -> list[Path]:
    """当前 loader 持有的临时文件路径。"""
    loader = tab._loader  # noqa: SLF001
    return [Path(p) for p in loader._temp_paths.values()]  # noqa: SLF001


def _close_tab(qapp, tab) -> None:
    """
    收尾页签并让 Qt 真正处理完删除队列。

    ``cleanup`` 只把画布与 worker 排进 ``deleteLater``，不跑事件循环它们不会销毁，
    多个用例叠加后会留下大量悬挂的 Qt 对象与线程。
    """
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.cleanup()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()
