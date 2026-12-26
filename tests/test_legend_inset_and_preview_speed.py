"""图例贴边时收回内边距，以及框选预览不再先扫完整份周边缓存。"""

from __future__ import annotations

import json
import time

from PySide6.QtCore import QElapsedTimer, QEventLoop, Qt

from fx.features.map.drawing.map_renderer import NOTE_SIDE_GAP, fit_legend_inside_sheet
from fx.features.map.infrastructure.map_context import overpass as overpass_module
from fx.features.map.infrastructure.map_context.overpass import fetch_context
from fx.features.map.infrastructure.map_export import ExportOptions
from fx.features.map.presentation.workers.map_export_worker import MapExportWorker
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService


def test_legend_snaps_to_sheet_inset_when_near_border() -> None:
    """图例拖到边框附近时，要像说明框一样吸回同一条内边距。"""
    width, height = 1600, 1200
    gap = NOTE_SIDE_GAP
    box_w, box_h = 320.0, 240.0
    x, y = fit_legend_inside_sheet(
        legend_x=width - box_w - 6,
        legend_y=height - box_h - 4,
        legend_width=box_w,
        legend_height=box_h,
        sheet_width=width,
        sheet_height=height,
        gap=gap,
        snap=True,
    )
    assert x == width - box_w - gap
    assert y == height - box_h - gap

    inside_x, inside_y = fit_legend_inside_sheet(
        legend_x=900,
        legend_y=400,
        legend_width=box_w,
        legend_height=box_h,
        sheet_width=width,
        sheet_height=height,
        gap=gap,
        snap=True,
    )
    assert inside_x == 900
    assert inside_y == 400


def test_covering_cache_index_avoids_reparsing_every_file(monkeypatch, tmp_path) -> None:
    """覆盖缓存先看索引。第二次查找不应再把每份大缓存整文件读一遍。"""
    cache_dir = tmp_path / "map-context"
    cache_dir.mkdir()
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 11,
                "tags": {"highway": "motorway", "name": "兰海高速"},
                "geometry": [
                    {"lon": 105.80, "lat": 32.40},
                    {"lon": 105.95, "lat": 32.50},
                ],
            }
        ],
        "fx_bounds": [105.80, 32.40, 105.95, 32.50],
        "fx_route_relations": True,
    }
    monkeypatch.setattr(overpass_module, "get_app_data_dir", lambda: tmp_path)
    wide = (105.80, 32.40, 105.95, 32.50)
    cache_file = overpass_module._cache_path(wide)
    cache_file.write_text(json.dumps(payload), encoding="utf-8")

    inner = (105.84, 32.43, 105.86, 32.44)
    first = fetch_context(inner, allow_network=False)
    assert any(feature.name == "兰海高速" for feature in first.features)
    index_path = cache_dir / "index.json"
    assert index_path.is_file()

    reads = {"count": 0}
    original = overpass_module._read_cache_payload

    def counted(path):
        reads["count"] += 1
        return original(path)

    monkeypatch.setattr(overpass_module, "_read_cache_payload", counted)
    second = fetch_context(inner, allow_network=False)
    assert any(feature.name == "兰海高速" for feature in second.features)
    # 精确文件未命中时仍会探一次目标路径，但不应再把目录里每份缓存都整文件读出来。
    assert reads["count"] <= 2


_KML = (
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>t</name>'
    b"<Placemark><name>L</name><LineString><coordinates>"
    b"105.84,32.43,0 105.85,32.44,0"
    b"</coordinates></LineString></Placemark>"
    b"</Document></kml>"
)


def test_progressive_preview_paints_before_covering_cache(qapp, vfs: VirtualFsService, monkeypatch) -> None:
    """框选预览的第一张图要先出来，不能等覆盖缓存扫完。"""
    started = {"cache": 0.0}

    def slow_context(*_args, **_kwargs):
        started["cache"] = time.monotonic()
        time.sleep(0.8)
        from fx.features.map.domain.context import ContextBundle

        return ContextBundle.empty("test")

    monkeypatch.setattr(
        "fx.features.map.presentation.workers.map_export_worker.fetch_context",
        slow_context,
    )
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    node = vfs.create_file(folder.id, "工程.ovkml", _KML)
    worker = MapExportWorker(
        vfs,
        node.id,
        node.name,
        ExportOptions(width=500, height=400, basemap=None),
        data=_KML,
        fetch_surroundings=True,
        allow_network=False,
        progressive=True,
    )
    partials: list[float] = []
    worker.partial_ok.connect(
        lambda *_args: partials.append(time.monotonic()),
        Qt.ConnectionType.DirectConnection,
    )
    worker.start()
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < 15_000 and worker.isRunning():
        qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
    worker.wait(3000)
    qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
    assert partials, "预览没有先给出可显示的图"
    assert started["cache"] > 0
    assert partials[0] < started["cache"]
