"""地图页和出图页共用的设施名称开关。

名称树只发出勾选。真正写回图钉 ``show_label``、以及重新打开被关掉的上级名称，
都走这里，避免两页各写一套。
"""

from __future__ import annotations

from fx.features.map.presentation.drawing import (
    KEY_MASTER,
    KEY_PINS,
    pin_key,
)
from fx.features.map.presentation.sheet_session import MapSheetSession
from fx.features.map.presentation.widgets.annotation_controller import AnnotationController

__all__ = ["set_pin_group_names_visible", "set_pin_name_visible"]


def set_pin_name_visible(
    session: MapSheetSession,
    annotations: AnnotationController,
    pin_id: str,
    visible: bool,
) -> None:
    """
    打开或关掉一枚设施的名称。

    打开时同时揭开设施组和总开关，否则上级仍关着，名字不会出现。
    关闭只改这一枚图钉，保存时写进 KML。
    """
    if visible:
        visibility = session.name_visibility().reveal((KEY_PINS, pin_key(pin_id), KEY_MASTER))
        session.set_hidden_name_keys(visibility.keys())
    annotations.set_pin_show_label(pin_id, visible)


def set_pin_group_names_visible(annotations: AnnotationController, visible: bool) -> None:
    """整组打开或关掉设施名称。组开关本身由名称树写进会话。"""
    annotations.set_all_pin_labels_visible(visible)
