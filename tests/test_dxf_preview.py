"""DXF 预览与编辑：由 ``cadcore`` 现场生成样本，不依赖仓库外的文件。

DWG 用例依赖 ``cad-editor`` 的产物目录，CI 上常常缺席。DXF 不同——``cadcore``
自己就能新建并保存一份合法 DXF，因此这里所有样本都在测试内生成，覆盖
「打开 → 编辑 → 写回 VFS → 重新打开」的完整链路。

**关键接口细节**（与直觉不同，改动前请先看这里）：

- ``CadDocument.begin_edit(coalesce: bool)`` 必须传布尔值，传字符串会抛
  ``TypeError``。撤销粒度合并与否由它决定。
- ``CadDocument.save(path)`` 的文档注释写着「无修改写回，用于验证保真度」，
  但实测保存**已修改**的文档是正常的，写回的 DXF 能重新打开并保留新增实体。
- ``text_content(handle)`` 对 DXF 的 ``TEXT`` 实体返回 ``None``；文字要从
  ``build_render_data().texts`` 取，画布走的就是这条路径。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from fx.features.cad.infrastructure import is_available
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.tabs import DwgPreviewTabProvider, build_default_special_tab_registry

#: 整个模块依赖 Rust 扩展；缺失时跳过而不是让 CI 变红。
pytestmark = pytest.mark.skipif(not is_available(), reason="cadcore 不可用")

#: 后台加载的等待上限。DXF 样本很小，正常几百毫秒即可完成。
_LOAD_TIMEOUT_MS = 15_000


class _FakeNode:
    """只提供 Provider 匹配需要的节点字段。"""

    def __init__(self, name: str, *, is_file: bool = True, mime_type: str = "") -> None:
        self.name = name
        self.is_file = is_file
        self.mime_type = mime_type


class _FakeHost:
    """最小宿主契约：状态栏信号与树装饰刷新。"""

    def __init__(self) -> None:
        from PySide6.QtCore import QObject, Signal

        class _Signals(QObject):
            status_message = Signal(str, int)

        self.signals = _Signals()
        self.decoration_refreshes: list[str] = []

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        """页签保存成功后通知树刷新图标与大小。"""
        self.decoration_refreshes.append(node_id)


def _make_dxf(*, lines: int = 1, circles: int = 0, texts: int = 0) -> bytes:
    """用 ``cadcore`` 现造一份 DXF，返回文件字节。"""
    import cadcore

    document = cadcore.CadDocument.new()
    for index in range(lines):
        offset = index * 20.0
        document.add_line(offset, 0.0, offset + 100.0, 50.0)
    for index in range(circles):
        document.add_circle(50.0 + index * 30.0, 50.0, 20.0)
    for index in range(texts):
        document.add_text(10.0, 80.0 + index * 10.0, 5.0, f"标注{index}")

    with tempfile.TemporaryDirectory(prefix="fx_dxf_src_") as folder:
        target = Path(folder) / "sample.dxf"
        document.save(str(target))
        return target.read_bytes()


def _open_with_cadcore(data: bytes) -> object:
    """把字节写到临时文件后用 ``cadcore`` 打开，用于校验写回结果。"""
    import cadcore

    with tempfile.TemporaryDirectory(prefix="fx_dxf_check_") as folder:
        path = Path(folder) / "check.dxf"
        path.write_bytes(data)
        return cadcore.CadDocument.open(str(path))


# ------------------------------------------------------------------ Provider


def test_provider_matches_dxf_extension(vfs: VirtualFsService) -> None:
    from fx.ui.tabs.tab_registry import TabOpenContext

    provider = DwgPreviewTabProvider()
    ctx = TabOpenContext(
        node_id="n1",
        node=_FakeNode("平面图.dxf"),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )
    assert provider.applies_to(ctx) is True


def test_registry_resolves_dxf_to_cad_provider(vfs: VirtualFsService) -> None:
    from fx.ui.tabs.tab_registry import TabOpenContext

    ctx = TabOpenContext(
        node_id="n1",
        node=_FakeNode("平面图.dxf"),  # type: ignore[arg-type]
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
    )
    assert type(build_default_special_tab_registry().resolve(ctx)).__name__ == "DwgPreviewTabProvider"


# -------------------------------------------------------- cadcore 读写能力


def test_dxf_opens_and_reads_entities() -> None:
    """打开 DXF 后能读到线、圆与文字实体。"""
    document = _open_with_cadcore(_make_dxf(lines=2, circles=1, texts=1))
    counts = document.entity_type_counts()

    assert counts.get("Line") == 2
    assert counts.get("Circle") == 1
    assert counts.get("Text") == 1
    assert document.extents()[2] > 0


def test_dxf_edit_then_save_keeps_new_entities() -> None:
    """新增实体后保存，重新打开应同时看到旧实体与新实体。"""
    document = _open_with_cadcore(_make_dxf(lines=1))
    assert document.entity_type_counts().get("Line") == 1

    document.begin_edit(True)
    document.add_line(0.0, 200.0, 100.0, 200.0)
    document.add_circle(300.0, 300.0, 15.0)
    document.end_edit()
    assert document.is_modified() is True

    with tempfile.TemporaryDirectory(prefix="fx_dxf_rt_") as folder:
        target = Path(folder) / "edited.dxf"
        document.save(str(target))
        saved = target.read_bytes()

    reopened = _open_with_cadcore(saved)
    counts = reopened.entity_type_counts()
    assert counts.get("Line") == 2
    assert counts.get("Circle") == 1


def test_dxf_undo_redo_restores_entity_count() -> None:
    """撤销后应回到编辑前的实体数，重做后恢复。"""
    document = _open_with_cadcore(_make_dxf(lines=1))
    baseline = document.entity_type_counts().get("Line", 0)

    document.begin_edit(True)
    document.add_line(0.0, 400.0, 100.0, 400.0)
    document.end_edit()
    assert document.entity_type_counts().get("Line") == baseline + 1

    document.undo()
    assert document.entity_type_counts().get("Line") == baseline

    document.redo()
    assert document.entity_type_counts().get("Line") == baseline + 1


# ------------------------------------------------------------- 页签与写回


def test_tab_opens_dxf_and_reports_entities(qapp, vfs: VirtualFsService) -> None:
    """页签内打开 DXF：画布拿到文档，状态栏给出提示。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "dxf_open")
    node = vfs.create_file(folder.id, "平面图.dxf", _make_dxf(lines=2, circles=1))
    host = _FakeHost()

    tab = _build_tab_and_wait(qapp, vfs, node.id, "平面图.dxf", host)
    try:
        assert tab._canvas is not None, _failure_hint(tab)  # noqa: SLF001
        document = tab._canvas.document  # noqa: SLF001
        assert document is not None
        assert document.entity_type_counts().get("Line") == 2
    finally:
        _close_tab(qapp, tab)


def test_tab_save_writes_dxf_edits_back_to_vfs(qapp, vfs: VirtualFsService) -> None:
    """在画布里新增实体后保存，VFS 里的字节应包含新实体。"""
    original = _make_dxf(lines=1)
    folder = vfs.create_folder(ROOT_NODE_ID, "dxf_save")
    node = vfs.create_file(folder.id, "图.dxf", original)
    host = _FakeHost()

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dxf", host)
    try:
        canvas = tab._canvas  # noqa: SLF001
        assert canvas is not None, _failure_hint(tab)
        document = canvas.document
        document.begin_edit(True)
        document.add_line(0.0, 200.0, 100.0, 200.0)
        document.end_edit()
        tab._on_document_modified()  # noqa: SLF001
        assert tab.is_dirty is True

        assert tab.save_to_vfs() is True
        assert tab.is_dirty is False
        assert host.decoration_refreshes == [node.id]

        written = vfs.read_file_bytes(node.id)
        assert written != original, "写回后字节应变化"
        reopened = _open_with_cadcore(written)
        assert reopened.entity_type_counts().get("Line") == 2
    finally:
        _close_tab(qapp, tab)


def test_tab_releases_temp_files_and_document(qapp, vfs: VirtualFsService) -> None:
    """关闭页签后临时文件删掉，画布与文档都释放。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "dxf_cleanup")
    node = vfs.create_file(folder.id, "图.dxf", _make_dxf(lines=1))

    tab = _build_tab_and_wait(qapp, vfs, node.id, "图.dxf", _FakeHost())
    loader = tab._loader  # noqa: SLF001
    temp_paths = [Path(p) for p in loader._temp_paths.values()]  # noqa: SLF001
    assert temp_paths, "加载后应持有临时副本"

    _close_tab(qapp, tab)

    assert loader.cached_node_ids == ()
    assert not any(path.exists() for path in temp_paths)


# ------------------------------------------------------------------ 辅助


def _build_tab_and_wait(qapp, vfs: VirtualFsService, node_id: str, name: str, host):  # noqa: ANN001, ANN202
    """
    构造页签并等待后台加载结束。

    等待必须让出事件循环：用 ``sleep`` 阻塞主线程会让 worker 的
    ``finished_ok`` 永远投递不到，测试会一直卡住。
    """
    from PySide6.QtCore import QElapsedTimer, QEventLoop

    from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab

    tab = DwgPreviewTab(node_id, vfs, host)  # type: ignore[arg-type]
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < _LOAD_TIMEOUT_MS:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab._canvas is not None:  # noqa: SLF001
            break
        if tab._worker is None and tab._stack.currentWidget() is tab._placeholder:  # noqa: SLF001
            break
    return tab


def _failure_hint(tab) -> str:  # noqa: ANN001
    """加载失败时把页签状态带进断言信息，避免只看到 assert None。"""
    return f"页签没有拿到画布（stack={type(tab._stack.currentWidget()).__name__}）"  # noqa: SLF001


def _close_tab(qapp, tab) -> None:  # noqa: ANN001
    """收尾页签并让 Qt 处理完删除队列。"""
    from PySide6.QtCore import QCoreApplication, QEvent

    tab.cleanup()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    qapp.processEvents()
