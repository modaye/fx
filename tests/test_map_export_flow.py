"""地图环境图导出的端到端流程。

覆盖用户实际会走的路径：

1. 右键菜单里出现「导出地图环境图」，且在非地图文件上不出现。
2. 后台 worker 能把一份 ``.ovkml`` 导出成 PNG 字节，且图片可读、尺寸正确。
3. 导出结果写回虚拟文件系统后能被读到。

这里**不联网**：底图留空、周边要素不抓取，只验证流程与产物。
真实底图与 Overpass 的验证走手工与 ``tests/test_map_export_live.py``。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Qt, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QMenu

from fx.features.map.infrastructure.map_export import ExportOptions, ImageFormat
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.ui.action_registry import ActionContext
from fx.features.map.presentation.actions.ovital_map_image import (
    ExportMapImageProvider,
    default_output_name,
)
from fx.features.map.presentation.workers.map_export_worker import MapExportWorker

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>导出样本</name>
  <Folder>
    <name>线路</name>
    <Placemark>
      <name>N1-N4 导线</name>
      <LineString><coordinates>
        105.8420,32.4350,0 105.8520,32.4390,0 105.8620,32.4370,0 105.8720,32.4420,0
      </coordinates></LineString>
    </Placemark>
  </Folder>
  <Folder>
    <name>塔位</name>
    <Placemark><name>N1</name><Point><coordinates>105.8420,32.4350,0</coordinates></Point></Placemark>
    <Placemark><name>N4</name><Point><coordinates>105.8720,32.4420,0</coordinates></Point></Placemark>
  </Folder>
</Document>
</kml>
""".encode()


class _FakeNode:
    """只提供动作匹配需要的节点字段。"""

    def __init__(self, name: str, *, is_file: bool = True) -> None:
        self.name = name
        self.is_file = is_file
        self.id = "n1"
        self.parent_id = None


class _FakeSignals(QObject):
    status_message = Signal(str, int)


class _FakeHost(QObject):
    """最小宿主：动作只往状态栏发消息。"""

    def __init__(self) -> None:
        super().__init__()
        self.signals = _FakeSignals(self)
        self.messages: list[str] = []
        self.signals.status_message.connect(lambda text, _timeout: self.messages.append(text))


def _context(vfs: VirtualFsService, name: str, *, is_file: bool = True) -> ActionContext:
    return ActionContext(
        vfs=vfs,
        host=_FakeHost(),  # type: ignore[arg-type]
        selected_nodes=(_FakeNode(name, is_file=is_file),),  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------ 菜单


def test_menu_offers_export_for_ovital_files(qapp, vfs: VirtualFsService) -> None:
    """奥维地图上右键要能看到「导出地图环境图」。"""
    ctx = _context(vfs, "工程.ovkml")
    provider = ExportMapImageProvider()
    menu = QMenu()
    provider.add_actions(menu, ctx)
    texts = [action.text() for action in menu.actions()]
    assert "导出地图环境图" in texts


def test_menu_is_absent_for_other_files(qapp, vfs: VirtualFsService) -> None:
    """PDF、DWG 这些不该出现这个菜单项，免得用户点了才发现不支持。"""
    provider = ExportMapImageProvider()
    assert provider.applies_to(_context(vfs, "说明.pdf")) is False
    assert provider.applies_to(_context(vfs, "图纸.dwg")) is False


def test_menu_is_absent_for_folders(qapp, vfs: VirtualFsService) -> None:
    provider = ExportMapImageProvider()
    assert provider.applies_to(_context(vfs, "地图", is_file=False)) is False


def test_default_output_name_uses_chinese_suffix() -> None:
    """默认文件名要能一眼看出这是环境图，且后缀跟格式一致。"""
    assert default_output_name("阿坝施工7标.ovkml") == "阿坝施工7标-环境图.png"
    assert default_output_name("阿坝施工7标.ovobj", ImageFormat.JPEG) == "阿坝施工7标-环境图.jpg"


def test_provider_priority_does_not_shadow_dxf() -> None:
    """比「转换为DXF」略低，避免两个转换项抢同一位置、顺序乱跳。"""
    from fx.features.map.presentation.actions.ovital_dxf import ExportOvitalDxfProvider

    assert ExportMapImageProvider().priority < ExportOvitalDxfProvider().priority


# ------------------------------------------------------------------ worker


def _run_worker(qapp, worker: MapExportWorker) -> tuple[object, bytes]:
    """启动 worker 并等它结束。用手动事件循环，阻塞 sleep 会饿死信号。"""
    captured: dict[str, object] = {}
    failures: list[str] = []
    worker.finished_ok.connect(lambda result, payload: captured.update(result=result, payload=payload))
    worker.failed.connect(failures.append)
    worker.start()

    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 30_000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
        if not worker.isRunning():
            break
    worker.wait(5000)
    # 线程退出与信号投递不是同一时刻。wait() 返回后必须再泵一轮事件，
    # 否则 captured / failures 可能还是空的，测试会偶发失败。
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    if failures:
        pytest.fail(f"导出失败: {failures}")
    assert "result" in captured and "payload" in captured
    return captured["result"], captured["payload"]  # type: ignore[return-value]


def test_worker_exports_png_bytes(qapp, vfs: VirtualFsService) -> None:
    """worker 必须产出能让 Qt 读回来的 PNG，尺寸与选项一致。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=800, height=600, basemap=None),
        fetch_surroundings=False,
    )
    result, payload = _run_worker(qapp, worker)

    assert payload[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG 字节"
    image = QImage.fromData(payload)
    assert not image.isNull()
    assert (image.width(), image.height()) == (800, 600)
    # 1 条导线 + 2 个塔位，各是一个 Placemark，共 3 个要素。
    assert result.feature_count == 3


def test_worker_exports_jpeg_bytes(qapp, vfs: VirtualFsService) -> None:
    """JPEG 走另一条编码分支，也要能读回来。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=640, height=480, basemap=None, image_format=ImageFormat.JPEG),
        fetch_surroundings=False,
    )
    _result, payload = _run_worker(qapp, worker)

    assert payload[:2] == b"\xff\xd8", "不是 JPEG 字节"
    image = QImage.fromData(payload)
    assert not image.isNull()
    assert (image.width(), image.height()) == (640, 480)


def test_worker_reports_failure_for_broken_file(qapp, vfs: VirtualFsService) -> None:
    """坏文件要报错给用户，而不是默默产出一张空图。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "坏.ovkml", b"not xml at all")
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=400, height=300, basemap=None),
        fetch_surroundings=False,
    )
    failures: list[str] = []
    worker.failed.connect(failures.append)
    worker.start()
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 20_000:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
        if not worker.isRunning():
            break
    worker.wait(5000)
    # 线程结束后，排队的信号还没被处理。这里必须再泵一轮：
    # 少了这一步，测试会偶发失败（线程退出与信号投递不是同一时刻）。
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    assert failures, "坏文件没有报错"
    assert failures[0].strip()


def test_progressive_preview_with_preloaded_bytes_still_renders(qapp, vfs: VirtualFsService) -> None:
    """出图页会把文件字节直接交给 worker。这时渐进预览仍要画出第一张图。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=500, height=400, basemap=None),
        data=_KML,
        fetch_surroundings=False,
        progressive=True,
    )
    result, payload = _run_worker(qapp, worker)
    image = QImage.fromData(payload)
    assert not image.isNull()
    assert (image.width(), image.height()) == (500, 400)
    assert result.feature_count == 3


def test_progressive_preview_shows_local_sheet_before_surroundings(qapp, vfs: VirtualFsService, monkeypatch) -> None:
    """框选预览要先交出能看的图，不能等周边要素全部取完才第一次显示。"""
    import time

    from fx.features.map.domain.context import ContextBundle

    started = {"fetch": 0.0}

    def slow_fetch(*_args, **kwargs):
        if kwargs.get("allow_network", True):
            started["fetch"] = time.monotonic()
            time.sleep(1.2)
        return ContextBundle.empty("test")

    monkeypatch.setattr(
        "fx.features.map.presentation.workers.map_export_worker.fetch_context",
        slow_fetch,
    )
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=500, height=400, basemap=None),
        fetch_surroundings=True,
        allow_network=True,
        progressive=True,
    )
    partials: list[float] = []
    finished: list[float] = []
    failures: list[str] = []
    # 直接连接记的是发出时刻。排队到主线程时，慢查询可能已经开始了。
    worker.partial_ok.connect(
        lambda *_args: partials.append(time.monotonic()),
        Qt.ConnectionType.DirectConnection,
    )
    worker.finished_ok.connect(
        lambda *_args: finished.append(time.monotonic()),
        Qt.ConnectionType.DirectConnection,
    )
    worker.failed.connect(failures.append)
    worker.start()
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 20_000 and worker.isRunning():
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
    worker.wait(5000)
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    if failures:
        pytest.fail(failures[0])
    assert partials, "预览没有先给出可显示的图"
    assert finished, "预览没有完成"
    assert started["fetch"] > 0
    assert partials[0] < started["fetch"]
    assert partials[0] < finished[0]


def test_export_writes_back_to_vfs(qapp, vfs: VirtualFsService) -> None:
    """
    导出产物写回工作区后必须能读回、能被后续流程使用。

    这条锁住"导出的图不是只存在内存里"——用户要的是一张能打开、能发出去的文件。
    """
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=500, height=400, basemap=None),
        fetch_surroundings=False,
    )
    _result, payload = _run_worker(qapp, worker)
    out = vfs.create_file(folder.id, "工程-环境图.png", payload)

    read_back = vfs.read_file_bytes(out.id)
    assert read_back == payload
    image = QImage.fromData(read_back)
    assert (image.width(), image.height()) == (500, 400)
