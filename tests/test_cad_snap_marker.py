"""CAD 预览捕捉标记必须走当前 PySide6 的 ``drawPolygon`` 签名。"""

from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

_CAD_EDITOR_WHEEL = (
    Path(__file__).resolve().parents[1] / "thirdparty" / "cad_editor-0.1.0-py3-none-any.whl"
)


def _ensure_cadcore_module(monkeypatch: pytest.MonkeyPatch) -> None:
    """Linux 装不上 Windows 的 cadcore wheel；画捕捉标记并不需要真实图纸引擎。"""
    try:
        import cadcore  # noqa: F401
    except ImportError:
        stub = types.ModuleType("cadcore")
        stub.CadDocument = type("CadDocument", (), {})
        monkeypatch.setitem(sys.modules, "cadcore", stub)


def test_vendored_cad_editor_draws_midpoint_with_polygon() -> None:
    """仓库内的 cad_editor wheel 必须用多边形对象调用 ``drawPolygon``。"""
    with zipfile.ZipFile(_CAD_EDITOR_WHEEL) as wheel:
        source = wheel.read("cad_editor/command_viewport.py").decode("utf-8")
    assert "painter.drawPolygon(\n                QPolygonF(" in source
    assert "QPointF(sx, sy - size), QPointF(sx - size, sy + size)" not in source


def test_midpoint_snap_marker_paints_without_type_error(
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """中点捕捉画三角标记时，不能再因 ``drawPolygon`` 参数个数抛 TypeError。"""
    _ensure_cadcore_module(monkeypatch)
    pytest.importorskip("cad_editor")
    from cad_editor.command_viewport import CommandViewport
    from cad_editor.osnap import SnapResult

    viewport = CommandViewport()
    viewport.resize(200, 200)
    viewport._snap_marker = SnapResult(x=0.0, y=0.0, kind="midpoint", distance_px=0.0)
    image = QImage(200, 200, QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    try:
        viewport._draw_snap_marker(painter)
    finally:
        painter.end()
        viewport.close()
        qapp.processEvents()
