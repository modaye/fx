"""单元工作回滚与孤儿 blob 回收。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.domain.storage_spec import blob_rel_key_for
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.persistence.session import init_catalog_db
import hashlib


def _blob_files(root: Path) -> set[str]:
    blobs = root / "data" / "blobs"
    if not blobs.is_dir():
        return set()
    return {path.relative_to(root).as_posix() for path in blobs.rglob("*") if path.is_file()}


def test_unit_of_work_rollback_removes_new_blobs(vfs: VirtualFsService, workspace_root: Path) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "输出")
    with pytest.raises(RuntimeError):
        with vfs.unit_of_work():
            vfs.create_file(folder.id, "a.txt", b"orphan-bytes")
            raise RuntimeError("中途失败")

    assert [node.name for node in vfs.list_children(folder.id)] == []
    digest = hashlib.sha256(b"orphan-bytes").hexdigest()
    assert blob_rel_key_for(digest) not in _blob_files(workspace_root)


def test_unit_of_work_rollback_keeps_shared_blob(vfs: VirtualFsService, workspace_root: Path) -> None:
    folder = vfs.create_folder(ROOT_NODE_ID, "输出")
    kept = vfs.create_file(folder.id, "kept.txt", b"same-bytes")
    with pytest.raises(RuntimeError):
        with vfs.unit_of_work():
            vfs.create_file(folder.id, "dup.txt", b"same-bytes")
            raise RuntimeError("中途失败")

    assert vfs.read_file_bytes(kept.id) == b"same-bytes"
    digest = hashlib.sha256(b"same-bytes").hexdigest()
    assert blob_rel_key_for(digest) in _blob_files(workspace_root)


def test_reclaim_orphan_blobs_is_repeatable(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        vfs = catalog.vfs()
        node = vfs.create_file(ROOT_NODE_ID, "keep.txt", b"keep")
        orphan = root / "data" / "blobs" / "00" / ("0" * 64)
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b"orphan")

        assert vfs.reclaim_orphan_blobs() == 1
        assert not orphan.exists()
        assert vfs.read_file_bytes(node.id) == b"keep"
        assert vfs.reclaim_orphan_blobs() == 0
    finally:
        catalog.close()
