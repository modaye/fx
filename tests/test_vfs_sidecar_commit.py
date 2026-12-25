"""Sidecar 与主节点同一变更协调。

旁路必须和主节点在同一次提交里改完：提交失败时两边一起回滚，
成功时改名、移动、回收站、复制都保持一致。
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument, PinAnnotation
from fx.features.map.infrastructure.map_annotations.sidecar import (
    is_annotation_sidecar,
    load_annotations_for_map,
    sidecar_file_name,
    write_sidecar_annotations,
)


def _ovobj_bytes() -> bytes:
    return b"OviO" + b"\x00" * 16


def _write_map_with_sidecar(
    vfs: VirtualFsService,
    parent_id: str,
    name: str,
    *,
    label: str = "项目部",
) -> tuple[object, object]:
    ovobj = vfs.create_file(parent_id, name, _ovobj_bytes())
    sidecar = write_sidecar_annotations(
        vfs,
        ovobj,
        AnnotationDocument(
            pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label=label)]
        ),
    )
    return ovobj, sidecar


def _fail_after_first_commit(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """让第一次提交成功，之后的提交失败，用来抓住主节点与旁路拆开提交。"""
    real_commit = session.commit
    calls = {"n": 0}

    def flaky() -> None:
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("second commit failed")
        real_commit()

    monkeypatch.setattr(session, "commit", flaky)


def _always_fail_commit(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(session, "commit", boom)


def _sidecar_in(vfs: VirtualFsService, parent_id: str) -> list:
    return [node for node in vfs.list_children(parent_id) if is_annotation_sidecar(node)]


def test_delete_keeps_map_and_sidecar_together_when_later_commit_fails(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """删除提交失败时，地图和旁路必须都还在，不能只丢掉标注。"""
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj")
    _fail_after_first_commit(session, monkeypatch)

    try:
        vfs.delete_subtree(ovobj.id)
    except RuntimeError:
        session.rollback()

    monkeypatch.undo()
    ovobj_alive = vfs.get(ovobj.id) is not None
    sidecar_alive = vfs.get(sidecar.id) is not None
    assert ovobj_alive == sidecar_alive
    if ovobj_alive:
        restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
        assert len(restored.pins) == 1


def test_delete_commit_failure_rolls_back_map_and_sidecar(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一次提交失败时，地图和旁路都回滚。"""
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj")
    _always_fail_commit(session, monkeypatch)

    with pytest.raises(RuntimeError, match="commit failed"):
        vfs.delete_subtree(ovobj.id)

    monkeypatch.undo()
    session.rollback()
    assert vfs.get(ovobj.id) is not None
    assert vfs.get(sidecar.id) is not None
    restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
    assert restored.pins[0].label == "项目部"


def test_delete_ovobj_also_removes_sidecar(vfs: VirtualFsService) -> None:
    """硬删除地图文件时，旁路一并消失。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj")
    vfs.delete_subtree(ovobj.id)
    assert vfs.get(ovobj.id) is None
    assert vfs.get(sidecar.id) is None


def test_rename_keeps_sidecar_name_in_sync(vfs: VirtualFsService) -> None:
    """改地图文件名后，旁路文件名跟着变。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "旧名.ovobj")
    vfs.rename(ovobj.id, "新名.ovobj")
    renamed = vfs.get(sidecar.id)
    assert renamed is not None
    assert renamed.name == sidecar_file_name("新名.ovobj")
    assert renamed.parent_id == folder.id


def test_rename_commit_failure_keeps_both_names(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """改名若出现第二次提交失败，主文件和旁路都不能只改一边。"""
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "旧名.ovobj")
    _fail_after_first_commit(session, monkeypatch)

    try:
        vfs.rename(ovobj.id, "新名.ovobj")
    except RuntimeError:
        session.rollback()

    monkeypatch.undo()
    current = vfs.get(ovobj.id)
    side = vfs.get(sidecar.id)
    assert current is not None and side is not None
    assert (current.name == "新名.ovobj") == (side.name == sidecar_file_name("新名.ovobj"))


def test_move_takes_sidecar_to_the_same_folder(vfs: VirtualFsService) -> None:
    """移动地图文件时，旁路进入同一目标目录。"""
    src = vfs.create_folder(ROOT_NODE_ID, "来源")
    dst = vfs.create_folder(ROOT_NODE_ID, "目标")
    ovobj, sidecar = _write_map_with_sidecar(vfs, src.id, "现场.ovobj")
    vfs.move(ovobj.id, dst.id)
    moved = vfs.get(sidecar.id)
    assert moved is not None
    assert moved.parent_id == dst.id
    assert vfs.get(ovobj.id).parent_id == dst.id  # type: ignore[union-attr]
    assert _sidecar_in(vfs, src.id) == []


def test_move_commit_failure_keeps_sidecar_with_map(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """移动提交失败时，地图和旁路停在同一侧。"""
    vfs, session, _root = vfs_fixture
    src = vfs.create_folder(ROOT_NODE_ID, "来源")
    dst = vfs.create_folder(ROOT_NODE_ID, "目标")
    ovobj, sidecar = _write_map_with_sidecar(vfs, src.id, "现场.ovobj")
    _fail_after_first_commit(session, monkeypatch)

    try:
        vfs.move(ovobj.id, dst.id)
    except RuntimeError:
        session.rollback()

    monkeypatch.undo()
    current = vfs.get(ovobj.id)
    side = vfs.get(sidecar.id)
    assert current is not None and side is not None
    assert current.parent_id == side.parent_id


def test_trash_and_restore_keep_sidecar_with_map(vfs: VirtualFsService) -> None:
    """进回收站和还原时，旁路跟着主文件走。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj")
    trashed = vfs.move_node_to_recycle_bin(ovobj.id)
    bin_folder = vfs.find_recycle_bin_folder()
    assert bin_folder is not None
    side = vfs.get(sidecar.id)
    assert side is not None
    assert side.parent_id == bin_folder.id
    assert trashed.parent_id == bin_folder.id

    restored = vfs.restore_node_from_recycle_bin(ovobj.id)
    side = vfs.get(sidecar.id)
    assert restored.parent_id == folder.id
    assert side is not None
    assert side.parent_id == folder.id
    assert side.name == sidecar_file_name(restored.name)


def test_clone_ovobj_copies_sidecar_in_one_change(vfs: VirtualFsService) -> None:
    """复制带旁路的地图时，副本拥有独立旁路，原文件旁路不变。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    source, source_sidecar = _write_map_with_sidecar(vfs, folder.id, "原图.ovobj", label="一班")
    cloned = vfs.clone_node_to_parent(source.id, folder.id, new_name="副本.ovobj")
    cloned_doc = load_annotations_for_map(vfs, vfs.get(cloned.id), b"")  # type: ignore[arg-type]
    source_doc = load_annotations_for_map(vfs, vfs.get(source.id), b"")  # type: ignore[arg-type]
    assert len(cloned_doc.pins) == 1
    assert cloned_doc.pins[0].label == "一班"
    assert source_doc.pins[0].label == "一班"
    cloned_sides = [
        node
        for node in _sidecar_in(vfs, folder.id)
        if node.id != source_sidecar.id
    ]
    assert len(cloned_sides) == 1
    assert cloned_sides[0].name == sidecar_file_name("副本.ovobj")


def test_clone_commit_failure_creates_neither_copy(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复制提交失败时，不能留下只有主文件或只有旁路的半成品。"""
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    source, _sidecar = _write_map_with_sidecar(vfs, folder.id, "原图.ovobj")
    before = {node.id for node in vfs.list_children(folder.id)}
    _always_fail_commit(session, monkeypatch)

    with pytest.raises(RuntimeError, match="commit failed"):
        vfs.clone_node_to_parent(source.id, folder.id, new_name="副本.ovobj")

    monkeypatch.undo()
    session.rollback()
    after = {node.id for node in vfs.list_children(folder.id)}
    assert after == before


def test_deleting_sidecar_does_not_delete_owner(vfs: VirtualFsService) -> None:
    """直接删旁路节点时，不能反过来删地图，也不能再次规划旁路。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj")
    vfs.delete_subtree(sidecar.id)
    assert vfs.get(sidecar.id) is None
    assert vfs.get(ovobj.id) is not None


def _owner_sidecar_id(vfs: VirtualFsService, ovobj_id: str) -> str | None:
    node = vfs.get(ovobj_id)
    if node is None or not isinstance(node.extra, dict):
        return None
    value = node.extra.get("fx_annotation_sidecar_id")
    return value if isinstance(value, str) else None


def _blob_files(root: object) -> set[str]:
    blobs = getattr(root, "joinpath")("data", "blobs")
    if not blobs.is_dir():
        return set()
    return {str(path) for path in blobs.rglob("*") if path.is_file()}


def test_new_sidecar_rolls_back_when_owner_link_fails(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """新建旁路后主节点关联失败时，不能留下无法关联的旁路或孤儿 blob。"""
    vfs, session, root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj = vfs.create_file(folder.id, "现场.ovobj", _ovobj_bytes())
    before_blobs = _blob_files(root)
    real_merge = vfs.merge_node_extra

    def _fail_owner(node_id: str, patch: dict) -> object:
        if node_id == ovobj.id and "fx_annotation_sidecar_id" in patch:
            raise RuntimeError("owner link failed")
        return real_merge(node_id, patch)

    monkeypatch.setattr(vfs, "merge_node_extra", _fail_owner)
    with pytest.raises(RuntimeError, match="owner link failed"):
        write_sidecar_annotations(
            vfs,
            ovobj,
            AnnotationDocument(
                pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label="项目部")]
            ),
        )

    monkeypatch.undo()
    session.rollback()
    assert _sidecar_in(vfs, folder.id) == []
    assert _owner_sidecar_id(vfs, ovobj.id) is None
    assert vfs.get(ovobj.id) is not None
    assert _blob_files(root) == before_blobs


def test_sidecar_update_rolls_back_when_owner_refresh_fails(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """更新旁路内容后 Owner 刷新失败时，内容和关联 ID 必须一起回到旧状态。"""
    vfs, session, root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj", label="旧标注")
    before_bytes = vfs.read_file_bytes(sidecar.id)
    before_owner = _owner_sidecar_id(vfs, ovobj.id)
    before_blobs = _blob_files(root)
    real_merge = vfs.merge_node_extra
    calls = {"n": 0}

    def _fail_second_owner(node_id: str, patch: dict) -> object:
        if node_id == ovobj.id and "fx_annotation_sidecar_id" in patch:
            calls["n"] += 1
            raise RuntimeError("owner refresh failed")
        return real_merge(node_id, patch)

    monkeypatch.setattr(vfs, "merge_node_extra", _fail_second_owner)
    with pytest.raises(RuntimeError, match="owner refresh failed"):
        write_sidecar_annotations(
            vfs,
            vfs.get(ovobj.id),  # type: ignore[arg-type]
            AnnotationDocument(
                pins=[PinAnnotation(id="p2", symbol_key="office", lon=105.84, lat=32.43, label="新标注")]
            ),
        )

    monkeypatch.undo()
    session.rollback()
    assert calls["n"] == 1
    assert vfs.read_file_bytes(sidecar.id) == before_bytes
    assert _owner_sidecar_id(vfs, ovobj.id) == before_owner
    restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
    assert restored.pins[0].label == "旧标注"
    assert _blob_files(root) == before_blobs


def test_sidecar_update_rolls_back_when_owner_metadata_fails(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """更新旁路内容后 Owner 元数据写入失败时，内容和关联必须一起回到旧状态。"""
    vfs, session, root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj, sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj", label="旧标注")
    before_bytes = vfs.read_file_bytes(sidecar.id)
    before_owner = _owner_sidecar_id(vfs, ovobj.id)
    before_blobs = _blob_files(root)
    real_merge = vfs.merge_node_extra

    def _fail_sidecar_owner(node_id: str, patch: dict) -> object:
        if node_id == sidecar.id and "fx_annotation_owner" in patch:
            raise RuntimeError("sidecar owner failed")
        return real_merge(node_id, patch)

    monkeypatch.setattr(vfs, "merge_node_extra", _fail_sidecar_owner)
    with pytest.raises(RuntimeError, match="sidecar owner failed"):
        write_sidecar_annotations(
            vfs,
            vfs.get(ovobj.id),  # type: ignore[arg-type]
            AnnotationDocument(
                pins=[PinAnnotation(id="p2", symbol_key="office", lon=105.84, lat=32.43, label="新标注")]
            ),
        )

    monkeypatch.undo()
    session.rollback()
    assert vfs.read_file_bytes(sidecar.id) == before_bytes
    assert _owner_sidecar_id(vfs, ovobj.id) == before_owner
    restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
    assert restored.pins[0].label == "旧标注"
    assert _blob_files(root) == before_blobs


def test_new_sidecar_rolls_back_when_unit_of_work_commit_fails(
    vfs_fixture: tuple[VirtualFsService, Session, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旁路已写入但整次提交失败时，主节点、旁路、关联 ID 和 blob 都回到保存前。"""
    vfs, session, root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj = vfs.create_file(folder.id, "现场.ovobj", _ovobj_bytes())
    before_blobs = _blob_files(root)
    _always_fail_commit(session, monkeypatch)

    with pytest.raises(RuntimeError, match="commit failed"):
        write_sidecar_annotations(
            vfs,
            ovobj,
            AnnotationDocument(
                pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label="项目部")]
            ),
        )

    monkeypatch.undo()
    session.rollback()
    assert _sidecar_in(vfs, folder.id) == []
    assert _owner_sidecar_id(vfs, ovobj.id) is None
    assert vfs.get(ovobj.id) is not None
    assert _blob_files(root) == before_blobs


def test_folder_clone_relinks_sidecar_to_cloned_map(vfs: VirtualFsService) -> None:
    """复制含地图的文件夹后，副本旁路挂到新地图上。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "总平面")
    source, _sidecar = _write_map_with_sidecar(vfs, folder.id, "现场.ovobj", label="料场")
    cloned_folder = vfs.clone_node_to_parent(folder.id, ROOT_NODE_ID, new_name="总平面副本")
    cloned_maps = [
        node
        for node in vfs.list_children(cloned_folder.id)
        if node.name.endswith(".ovobj")
    ]
    assert len(cloned_maps) == 1
    cloned_doc = load_annotations_for_map(vfs, cloned_maps[0], b"")
    source_doc = load_annotations_for_map(vfs, vfs.get(source.id), b"")  # type: ignore[arg-type]
    assert cloned_doc.pins[0].label == "料场"
    assert source_doc.pins[0].label == "料场"
    assert cloned_maps[0].id != source.id
