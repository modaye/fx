"""树内拖放控制器：宿主契约成员齐全，且 Qt 落点行号换算可脱离 QTreeView 验证。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QByteArray, QMimeData

from fx.ui.tree_drag_drop import (
    MIME_NODE_ID,
    MIME_NODE_IDS,
    TreeDragDropController,
    TreeDragDropHost,
    has_node_drag_formats,
)
from fx.ui.tree_model import VfsTreeModel


def test_tree_model_implements_every_drag_drop_host_member() -> None:
    missing = sorted(name for name in TreeDragDropHost.__protocol_attrs__ if not hasattr(VfsTreeModel, name))
    assert missing == []


def test_has_node_drag_formats() -> None:
    assert not has_node_drag_formats(None)
    assert not has_node_drag_formats(QMimeData())
    md = QMimeData()
    md.setData(MIME_NODE_ID, QByteArray(b"node-1"))
    assert has_node_drag_formats(md)


def test_parse_drag_source_ids_prefers_multi_format() -> None:
    md = QMimeData()
    md.setData(MIME_NODE_IDS, QByteArray("a\nb\nc".encode("utf-8")))
    md.setData(MIME_NODE_ID, QByteArray(b"a"))
    assert TreeDragDropController.parse_drag_source_ids(md) == ["a", "b", "c"]


def test_parse_drag_source_ids_falls_back_to_single_format() -> None:
    md = QMimeData()
    md.setData(MIME_NODE_ID, QByteArray(b"only"))
    assert TreeDragDropController.parse_drag_source_ids(md) == ["only"]
    assert TreeDragDropController.parse_drag_source_ids(QMimeData()) == []


@pytest.mark.parametrize(
    ("row", "old_idx", "expected"),
    [
        (0, 0, 0),  # 放在自己原位
        (1, 0, 0),  # 向上挪一行后，去掉自身的列表里仍是首位
        (2, 0, 1),
        (4, 0, 3),  # 拖到末尾
        (-1, 0, 3),  # Qt 给出无效行号时落到末尾
        (9, 0, 3),
    ],
)
def test_insert_pos_same_parent(row: int, old_idx: int, expected: int) -> None:
    dest_without_src = ["a", "b", "c"]
    assert TreeDragDropController.qt_drop_insert_pos_same_parent(row, old_idx, dest_without_src) == expected


@pytest.mark.parametrize(("row", "expected"), [(0, 0), (2, 2), (3, 2), (-1, 2)])
def test_insert_pos_cross_parent(row: int, expected: int) -> None:
    assert TreeDragDropController.qt_drop_insert_pos_cross_parent(row, ["a", "b"]) == expected


def test_insert_pos_same_parent_multi_moves_block_to_end() -> None:
    old_kids = ["a", "x", "b", "y", "c"]
    insert_at, dest_wo = TreeDragDropController.qt_drop_insert_pos_same_parent_multi(
        len(old_kids), old_kids, ["x", "y"]
    )
    assert dest_wo == ["a", "b", "c"]
    assert dest_wo[:insert_at] + ["x", "y"] + dest_wo[insert_at:] == ["a", "b", "c", "x", "y"]


def test_insert_pos_same_parent_multi_keeps_block_at_top() -> None:
    old_kids = ["a", "x", "b", "y", "c"]
    insert_at, dest_wo = TreeDragDropController.qt_drop_insert_pos_same_parent_multi(0, old_kids, ["x", "y"])
    assert dest_wo[:insert_at] + ["x", "y"] + dest_wo[insert_at:] == ["x", "y", "a", "b", "c"]
