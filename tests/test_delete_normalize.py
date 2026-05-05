"""normalize_delete_targets 与 py-tplx 祖先归并一致。"""

from __future__ import annotations

from fx.services.virtual_fs import VirtualFsService
from fx.ui.builtin_actions import normalize_delete_targets


def test_normalize_drops_child_when_parent_selected(vfs: VirtualFsService) -> None:
    parent = vfs.create_folder(vfs.root_id(), "a")
    child = vfs.create_folder(parent.id, "b")
    got = normalize_delete_targets(vfs, [child, parent])
    assert [n.id for n in got] == [parent.id]


def test_normalize_keeps_siblings_deepest_first(vfs: VirtualFsService) -> None:
    p = vfs.create_folder(vfs.root_id(), "p")
    c1 = vfs.create_folder(p.id, "c1")
    c2 = vfs.create_folder(p.id, "c2")
    got = normalize_delete_targets(vfs, [c1, c2])
    ids = {n.id for n in got}
    assert ids == {c1.id, c2.id}
    assert vfs.node_depth(got[0].id) >= vfs.node_depth(got[1].id)
