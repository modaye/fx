"""文件夹浏览路径解析：面包屑链、Tab 标题与可见的上一级。"""

from __future__ import annotations

from types import SimpleNamespace

from fx.services.virtual_fs import ROOT_NODE_ID
from fx.ui.tabs.folder_browse_nav import folder_tab_title, path_segments, visible_parent_id


class _FakeVfs:
    def __init__(self, nodes: dict[str, SimpleNamespace]) -> None:
        self._nodes = nodes

    def get(self, node_id: str):  # noqa: ANN201
        return self._nodes.get(node_id)


def _node(node_id: str, name: str, parent_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(id=node_id, name=name, parent_id=parent_id)


def _chain() -> _FakeVfs:
    return _FakeVfs(
        {
            ROOT_NODE_ID: _node(ROOT_NODE_ID, "root", None),
            "a": _node("a", "线路", ROOT_NODE_ID),
            "b": _node("b", "模板", "a"),
        }
    )


class _FakeVisibility:
    def __init__(
        self,
        *,
        show_all: bool = False,
        hidden: tuple[str, ...] = (),
        nearest: str | None = None,
    ) -> None:
        self.show_all = show_all
        self.hidden = set(hidden)
        self.nearest = nearest

    def is_obscured(self, node_id: str, vfs) -> bool:  # noqa: ANN001
        return node_id in self.hidden

    def nearest_visible_ancestor_id(self, node_id: str, vfs) -> str:  # noqa: ANN001
        return self.nearest if self.nearest is not None else node_id


def test_folder_tab_title_uses_root_label_and_node_names() -> None:
    vfs = _chain()

    assert folder_tab_title(ROOT_NODE_ID, vfs) == "工作空间"
    assert folder_tab_title("a", vfs) == "线路"
    assert folder_tab_title("missing", vfs) == "missing"


def test_path_segments_go_from_root_to_folder() -> None:
    vfs = _chain()

    assert path_segments("b", vfs, None) == [
        ("工作空间", ROOT_NODE_ID),
        ("线路", "a"),
        ("模板", "b"),
    ]


def test_path_segments_drop_obscured_segments() -> None:
    vfs = _chain()
    visibility = _FakeVisibility(hidden=("a",))

    assert path_segments("b", vfs, visibility) == [
        ("工作空间", ROOT_NODE_ID),
        ("模板", "b"),
    ]


def test_path_segments_keep_all_when_show_all() -> None:
    vfs = _chain()
    visibility = _FakeVisibility(show_all=True, hidden=("a",))

    assert [nid for _, nid in path_segments("b", vfs, visibility)] == [ROOT_NODE_ID, "a", "b"]


def test_path_segments_stop_at_missing_node() -> None:
    vfs = _chain()

    assert path_segments("missing", vfs, None) == []


def test_visible_parent_prefers_real_parent_when_showing_all() -> None:
    vfs = _chain()

    assert visible_parent_id("b", vfs, None) == "a"
    assert visible_parent_id("b", vfs, _FakeVisibility(show_all=True)) == "a"


def test_visible_parent_skips_hidden_ancestors() -> None:
    vfs = _chain()
    visibility = _FakeVisibility(hidden=("a",), nearest=ROOT_NODE_ID)

    assert visible_parent_id("b", vfs, visibility) == ROOT_NODE_ID


def test_visible_parent_is_none_at_root_or_missing() -> None:
    vfs = _chain()

    assert visible_parent_id(ROOT_NODE_ID, vfs, None) is None
    assert visible_parent_id("missing", vfs, None) is None
