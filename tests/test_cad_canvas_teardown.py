"""CAD 画布销毁：浮动条事件过滤器不得在半销毁后抛错。"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from fx.features.cad.infrastructure import is_available, release_cad_canvas
from fx.features.cad.infrastructure.service import create_cad_canvas, harden_canvas_chrome


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_chrome_methods_ignore_missing_viewport(qapp: QApplication) -> None:
    """浮动条半销毁后，布局和命令同步不能再抛 AttributeError。"""
    from cad_editor.canvas_chrome import CanvasChrome

    harden_canvas_chrome()
    canvas = create_cad_canvas(with_palette=True)
    assert canvas is not None
    canvas.resize(640, 480)
    canvas.show()
    qapp.processEvents()

    chrome = canvas._chrome  # noqa: SLF001
    assert isinstance(chrome, CanvasChrome)
    saved = chrome.viewport
    del chrome.viewport
    chrome.layout()
    chrome._sync_active_command()  # noqa: SLF001
    chrome.viewport = saved

    release_cad_canvas(canvas)
    qapp.processEvents()


@pytest.mark.skipif(not is_available(), reason="cadcore 不可用")
def test_release_cad_canvas_allows_next_canvas(qapp: QApplication) -> None:
    """关掉一块画布后，下一块画布仍能正常显示。"""
    first = create_cad_canvas(with_palette=True)
    assert first is not None
    first.resize(400, 300)
    first.show()
    qapp.processEvents()
    release_cad_canvas(first)
    qapp.processEvents()

    second = create_cad_canvas(with_palette=False)
    assert second is not None
    second.resize(400, 300)
    second.show()
    qapp.processEvents()
    release_cad_canvas(second)
    qapp.processEvents()
