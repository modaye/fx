"""生成功能演示截图：真实窗口里的符号面板 + 画布标注。

运行后输出到 ``docs/img/``：

* ``annotation_ui.png`` —— 页签整体（左侧符号面板、右侧画布、工具栏按钮）
* ``annotation_export.png`` —— 带标注的导出图

用法::

    uv run python scripts/demo_map_annotations.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEventLoop, QObject, QPointF, Signal
from PySide6.QtWidgets import QApplication

from fx.persistence.session import Session, catalog_engine, init_catalog_db
from fx.features.map.infrastructure.map_annotations import (
    AnchorCorner,
    TextBoxAnnotation,
    new_annotation_id,
)
from fx.features.map.infrastructure.map_export import ExportOptions, render_map_image
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx.features.map.presentation.preview_tab import OvitalMapPreviewTab
from fx.features.map.drawing.tile_sources import ESRI_WORLD_IMAGERY

_KML = """<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
<Document>
  <name>广元 500kV 线路施工平面布置</name>
  <Folder>
    <name>500kV 线路</name>
    <Placemark>
      <name>N1-N8 导线</name>
      <LineString><coordinates>
        105.8300,32.4300,0 105.8380,32.4340,0 105.8460,32.4330,0 105.8530,32.4375,0
        105.8600,32.4360,0 105.8670,32.4405,0 105.8740,32.4390,0 105.8810,32.4435,0
      </coordinates></LineString>
    </Placemark>
  </Folder>
</Document>
</kml>
""".encode()

_OUT_DIR = Path("docs/img")
_TAB_SIZE = (1500, 950)
_EXPORT_SIZE = (1600, 1100)


class _FakeSignals(QObject):
    """页签只往状态栏发消息。"""

    status_message = Signal(str, int)


class _FakeHost(QObject):
    """最小宿主，避免拉起整个主窗口。"""

    def __init__(self) -> None:
        super().__init__()
        self.signals = _FakeSignals(self)

    def on_tree_node_created(self, _parent_id: str, _file_id: str) -> None:
        """演示脚本里不需要刷新树。"""


def _build_vfs(workdir: Path) -> tuple[VirtualFsService, Session, str]:
    """建一个隔离的工作空间，放入演示用 KML。"""
    root = workdir / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    vfs = VirtualFsService(session, StoragePort(root))
    folder = vfs.create_folder(ROOT_NODE_ID, "广元标段")
    node = vfs.create_file(folder.id, "广元施工平面布置.ovkml", _KML)
    return vfs, session, node.id


def _wait_loaded(app: QApplication, tab: OvitalMapPreviewTab, timeout_ms: int = 20_000) -> bool:
    timer = QElapsedTimer()
    timer.start()
    while timer.elapsed() < timeout_ms:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 20)
        if tab.document is not None:
            return True
    return False


def _populate(tab: OvitalMapPreviewTab) -> None:
    """在画布上摆一批图钉，并加一块工程说明。"""
    controller = tab._annotations
    if controller is None:
        return
    placements = (
        ("office", 0.34, 0.42, "项目部"),
        ("material", 0.52, 0.55, "中心材料站"),
        ("team", 0.28, 0.62, "一班组"),
        ("team", 0.58, 0.38, "二班组"),
        ("team", 0.70, 0.66, "三班组"),
        ("key-point", 0.80, 0.30, "终点塔"),
    )
    canvas = tab._canvas
    for symbol_key, fx, fy, label in placements:
        screen = QPointF(canvas.width() * fx, canvas.height() * fy)
        pin = controller.add_pin(symbol_key, screen=screen)
        if pin is not None:
            controller.select(pin.id)
            controller.rename_selected(label)

    controller.document.texts.append(
        TextBoxAnnotation(
            id=new_annotation_id(),
            title="工程简要说明",
            body=(
                "攀西特高压交流工程线路工程施工 7 标段，位于凉山州美姑县境内。\n"
                "新建架空线路 50.639km，同塔双回架设，导线 4×JL/G1A-630/45。\n"
                "本图为施工平面布置，标注项目部、中心材料站及各施工班组位置。"
            ),
            corner=AnchorCorner.BOTTOM_LEFT,
            width_px=440,
        )
    )
    controller.changed.emit()


def main() -> int:
    """生成演示截图。"""
    if QApplication.instance() is None:
        QApplication(sys.argv)
    app = QApplication.instance()
    assert app is not None

    _OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 每次运行用全新的工作空间：残留的同名节点会让 create_folder 直接报错。
    workdir = Path(tempfile.mkdtemp(prefix="fx_demo_annotations_"))
    vfs, session, node_id = _build_vfs(workdir)
    try:
        tab = OvitalMapPreviewTab(node_id, vfs, _FakeHost())  # type: ignore[arg-type]
        tab.resize(*_TAB_SIZE)
        tab.show()
        if not _wait_loaded(app, tab):
            print("地图没有加载完成，无法生成截图", file=sys.stderr)
            return 1

        _populate(tab)
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 300)

        shot = tab.grab()
        shot.save(str(_OUT_DIR / "annotation_ui.png"), "PNG")
        print(f"已保存 {_OUT_DIR / 'annotation_ui.png'} ({shot.width()}×{shot.height()})")

        # 导出图：用画布上摆好的那份标注。
        controller = tab._annotations
        document = tab.document
        if controller is not None and document is not None:
            result = render_map_image(
                document,
                None,
                ExportOptions(
                    width=_EXPORT_SIZE[0],
                    height=_EXPORT_SIZE[1],
                    basemap=ESRI_WORLD_IMAGERY,
                    max_zoom=14,
                    title="**** 施工现场平面布置图",
                    annotations=controller.document,
                    show_legend=True,
                    show_scale_bar=True,
                ),
            )
            result.image.save(str(_OUT_DIR / "annotation_export.png"), "PNG")
            print(f"已保存 {_OUT_DIR / 'annotation_export.png'}：{result.summary()}")

        tab.prepare_destroy()
        tab.close()
    finally:
        session.close()
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
