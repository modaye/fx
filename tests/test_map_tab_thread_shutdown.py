"""页签销毁时必须停掉所有后台线程。

日志里出现过 ``QThread: Destroyed while thread '' is still running`` ——
导出线程随父对象一起被销毁，Qt 会报这个警告，严重时直接崩溃。

导出线程里还有同步网络请求（Overpass 最长 30 秒 × 端点个数、单张瓦片 20 秒），
因此这条路径必须专门测。
"""

from __future__ import annotations

from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, Signal

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.presentation.export_tab import OvitalMapExportTab
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
<name>线程测试</name>
<Placemark><name>线</name><LineString><coordinates>
105.8420,32.4350,0 105.8620,32.4370,0
</coordinates></LineString></Placemark>
</Document></kml>
""".encode()


class _FakeSignals(QObject):
    status_message = Signal(str, int)


class _FakeHost(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.signals = _FakeSignals(self)

    def on_tree_node_created(self, _parent_id: str, _file_id: str) -> None:
        """测试里不需要刷新树。"""


def _wait_loaded(qapp, tab: OvitalMapPreviewTab, timeout_ms: int = 15_000) -> bool:
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < timeout_ms:
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab.document is not None:
            return True
    return False


def _pump(qapp, ms: int = 60) -> None:
    """让排队的信号落地。线程退出与信号投递不是同一时刻。"""
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, ms)


def test_closing_tab_stops_export_worker(qapp, vfs: VirtualFsService) -> None:
    """
    关出图页要把导出线程停掉。

    不停的话线程随父对象销毁，Qt 打印
    ``QThread: Destroyed while thread is still running``，且线程里未释放的
    网络连接可能让进程在退出时卡住。
    """
    from fx.features.map.infrastructure.map_export import ExportOptions
    from fx.features.map.presentation.workers.map_export_worker import MapExportWorker

    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "线程.ovkml", _KML)
    tab = OvitalMapExportTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    try:
        # 起一个必然耗时的导出：不联网取周边，但要画一张大图。
        worker = MapExportWorker(
            vfs,
            node.id,
            node.name,
            ExportOptions(width=1400, height=1000, basemap=None),
            fetch_surroundings=False,
            parent=tab,
        )
        tab._export_worker = worker
        worker.start()
        _pump(qapp, 30)

        tab.prepare_destroy()
        # prepare_destroy 里必须等线程结束，返回后不该还在跑。
        assert worker.isRunning() is False, "关页签后导出线程仍在运行"
    finally:
        if not tab._prepare_destroy_done:
            tab.prepare_destroy()
        tab.close()
        _pump(qapp)


def test_prepare_destroy_is_idempotent(qapp, vfs: VirtualFsService) -> None:
    """重复调用 ``prepare_destroy`` 不能出错（Qt 可能多次触发析构）。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "重复.ovkml", _KML)
    tab = OvitalMapPreviewTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(800, 600)
    tab.show()
    try:
        _wait_loaded(qapp, tab)
        tab.prepare_destroy()
        tab.prepare_destroy()
        tab.prepare_destroy()
    finally:
        tab.close()
        _pump(qapp)


def test_destroyed_signals_are_disconnected(qapp, vfs: VirtualFsService) -> None:
    """
    停导出线程前要先断开信号。

    线程可能在等待结束后才真正返回，那时页签已经释放，
    回调打到已销毁的控件上会二次崩溃。
    """
    from fx.features.map.infrastructure.map_export import ExportOptions
    from fx.features.map.presentation.workers.map_export_worker import MapExportWorker

    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "信号.ovkml", _KML)
    tab = OvitalMapExportTab(node.id, vfs, _FakeHost())  # type: ignore[arg-type]
    tab.resize(900, 600)
    try:
        worker = MapExportWorker(
            vfs,
            node.id,
            node.name,
            ExportOptions(width=1200, height=900, basemap=None),
            fetch_surroundings=False,
            parent=tab,
        )
        tab._export_worker = worker
        worker.start()
        _pump(qapp, 30)
        tab.prepare_destroy()
        # 断开后再发信号不该有任何回调被触发。
        worker.failed.emit("这条消息不该被页签收到")
        _pump(qapp, 30)
    finally:
        if not tab._prepare_destroy_done:
            tab.prepare_destroy()
        tab.close()
        _pump(qapp)
