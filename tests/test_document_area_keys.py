"""内容区 Tab 键：文件夹/预览前缀与固定功能页常量。"""

from __future__ import annotations

from fx.ui.document_area_keys import (
    TAB_KEY_NAVIGATION,
    TAB_KEY_PROPERTY,
    TAB_KEY_TASK_CENTER,
    TAB_KEY_WORKSPACE_FILTER,
    folder_tab_key,
    node_id_for_tab_key,
    preview_tab_key,
)


def test_keys_are_distinct_and_stable() -> None:
    fixed = {TAB_KEY_NAVIGATION, TAB_KEY_WORKSPACE_FILTER, TAB_KEY_TASK_CENTER}
    assert len(fixed) == 3
    assert TAB_KEY_PROPERTY == "fx_tab_key"
    assert folder_tab_key("n1") == "folder:n1"
    assert preview_tab_key("n1") == "preview:n1"


def test_node_id_round_trips_from_tab_keys() -> None:
    assert node_id_for_tab_key(folder_tab_key("abc")) == "abc"
    assert node_id_for_tab_key(preview_tab_key("abc")) == "abc"


def test_node_id_is_none_for_fixed_tabs_and_non_strings() -> None:
    assert node_id_for_tab_key(TAB_KEY_NAVIGATION) is None
    assert node_id_for_tab_key(TAB_KEY_WORKSPACE_FILTER) is None
    assert node_id_for_tab_key(TAB_KEY_TASK_CENTER) is None
    assert node_id_for_tab_key(None) is None
    assert node_id_for_tab_key(42) is None
