"""预览视图记忆：调过缩放或平移后，下次打开落在同一位置。

对应用户反馈：每次切到出图、重画一次，视图就跳回整图，
要反复手动拖到想看的位置。
"""

from __future__ import annotations

import json

from PySide6.QtGui import QImage

from fx.features.map.presentation.export_prefs import MapExportPreviewPrefs, _from_payload, _to_payload
from fx.features.map.presentation.widgets.sheet_preview_canvas import ExportPreviewCanvas


def _canvas(qapp) -> ExportPreviewCanvas:  # noqa: ARG001
    canvas = ExportPreviewCanvas()
    canvas.resize(800, 600)
    image = QImage(800, 600, QImage.Format.Format_ARGB32)
    image.fill(0xFFFFFFFF)
    canvas.set_sheet(image, "", None)
    canvas.show()
    qapp.processEvents()
    canvas._fit()
    return canvas


def test_view_state_none_before_user_adjusts(qapp) -> None:  # noqa: ARG001
    """没手动调过视图时不记，仍按整图显示。"""
    canvas = _canvas(qapp)
    try:
        assert canvas.view_state() is None
    finally:
        canvas.close()


def test_view_state_round_trips(qapp) -> None:  # noqa: ARG001
    """缩放和平移后能存下来，再恢复回同一比例和位置。"""
    canvas = _canvas(qapp)
    try:
        canvas.zoom_by(1.25)
        state = canvas.view_state()
        assert state is not None
        scale, origin_x, origin_y = state
        assert scale > 0
        assert isinstance(origin_x, float)
        assert isinstance(origin_y, float)

        canvas.fit_to_window()
        assert canvas.view_state() is None
        assert canvas.apply_view_state(state) is True
        assert abs(canvas._scale - scale) < 1e-6
    finally:
        canvas.close()


def test_apply_view_state_after_new_sheet(qapp) -> None:  # noqa: ARG001
    """换一张同尺寸的图后，记住的视图仍然生效，不会跳回整图。"""
    canvas = _canvas(qapp)
    try:
        canvas.zoom_by(1.25)
        state = canvas.view_state()
        assert state is not None
        canvas._remembered_view = state

        image = QImage(800, 600, QImage.Format.Format_ARGB32)
        image.fill(0xFFFFFF)
        canvas.set_sheet(image, "", None)
        qapp.processEvents()
        assert canvas._user_adjusted is True
        assert abs(canvas._scale - state[0]) < 1e-6
    finally:
        canvas.close()


def test_view_state_survives_prefs_round_trip() -> None:
    """视图状态能存进配置再读回来，坏的数值当作没存过。"""
    prefs = MapExportPreviewPrefs(preview_view=(1.5, -0.25, 0.4))
    payload = _to_payload(prefs)
    restored = _from_payload(json.loads(json.dumps(payload)))
    assert restored.preview_view is not None
    assert abs(restored.preview_view[0] - 1.5) < 1e-9
    assert abs(restored.preview_view[1] + 0.25) < 1e-9

    broken = dict(payload)
    broken["preview_view"] = ["x", 1, 2]
    assert _from_payload(broken).preview_view is None
    broken["preview_view"] = [1.0]
    assert _from_payload(broken).preview_view is None
