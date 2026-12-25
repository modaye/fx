"""
目录树与虚拟文件系统测试的共享 fixture。

注意：fixture 结束时必须关闭 Session 并 dispose Engine，避免 Windows 下 SQLite 文件仍被占用。
"""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

from fx.ui.qt_webview import initialize_qt_webview

initialize_qt_webview()

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx.features.map.sidecar_hooks import register_map_sidecar_hooks

register_map_sidecar_hooks()


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    """单个测试用隔离工作空间目录（含 catalog 与 data）。"""
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    return root


@pytest.fixture
def vfs_fixture(workspace_root: Path) -> Generator[tuple[VirtualFsService, Session, Path], None, None]:
    """
    提供 ``VirtualFsService``、底层 ``Session``、工作空间根路径。

    Yields:
        (vfs, session, workspace_root)
    """
    engine = catalog_engine(workspace_root)
    session = Session(engine)
    try:
        vfs = VirtualFsService(session, StoragePort(workspace_root))
        yield vfs, session, workspace_root
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def vfs(vfs_fixture: tuple[VirtualFsService, Session, Path]) -> VirtualFsService:
    return vfs_fixture[0]


@pytest.fixture
def root_id() -> str:
    return ROOT_NODE_ID


@pytest.fixture(autouse=True)
def stable_crossing_prefs(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    跨越封网的场景名固定为默认值。

    本机偏好里改过「封网施工」目录名时，测试建的目录就命中不了场景，
    面板挂不上，用例会以完全无关的方式失败。
    """
    from fx.features.crossing_net.domain.crossing_net import CrossingNetPrefs

    prefs = CrossingNetPrefs()
    monkeypatch.setattr("fx.features.cad.presentation.dwg_preview_tab.read_crossing_net_prefs", lambda: prefs)
    monkeypatch.setattr("fx.features.crossing_net.presentation.prefs.read_crossing_net_prefs", lambda: prefs)
    monkeypatch.setattr("fx.features.crossing_net.settings.read_crossing_net_prefs", lambda: prefs)
    monkeypatch.setattr("fx.features.crossing_net.application.api.read_crossing_net_prefs", lambda: prefs)


@pytest.fixture(autouse=True)
def isolate_map_runtime_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """
    地图预览会把图例覆盖写进应用数据，也会读本机记住的出图偏好。

    测试改走临时目录和临时配置，避免污染工作区 ``.fx``，也避免用例互相串味。
    """
    from fx.features.map.infrastructure.map_annotations.symbols import reset_default_symbol_library
    from fx.features.map.presentation.sheet_session import _SESSIONS, drop_session

    reset_default_symbol_library(tmp_path / "symbols")
    store = QSettings(str(tmp_path / "map_export_preview.ini"), QSettings.Format.IniFormat)
    from fx.presentation.adapters.qt_settings import QtSettingsStore

    monkeypatch.setattr("fx.features.map.presentation.export_prefs.user_settings", lambda: QtSettingsStore(store))
    try:
        yield
    finally:
        for node_id in list(_SESSIONS):
            drop_session(node_id)
        reset_default_symbol_library()


def _release_leftover_cad_widgets() -> None:
    """测试结束时关掉残留的 CAD 画布，避免浮动条过滤器污染后续用例。"""
    from fx.features.cad.presentation.canvas import harden_canvas_chrome, release_cad_canvas

    harden_canvas_chrome()
    app = QApplication.instance()
    if app is None:
        return
    for widget in list(app.allWidgets()):
        name = type(widget).__name__
        if name == "CadCanvas":
            release_cad_canvas(widget)
        elif name == "CrossingNetPickDialog":
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app.processEvents()


@pytest.fixture(autouse=True)
def isolate_cad_widgets() -> Generator[None, None, None]:
    """用例开始前加固 CAD 浮动条，结束后回收残留画布。"""
    try:
        from fx.features.cad.presentation.canvas import harden_canvas_chrome

        harden_canvas_chrome()
    except Exception:  # noqa: BLE001
        pass
    yield
    _release_leftover_cad_widgets()
