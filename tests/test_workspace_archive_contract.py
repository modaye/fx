"""工作空间备份格式：.tplx / catalog 校验。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from fx.persistence.session import init_catalog_db, init_registry_db
from fx.core.workspace.template_library import TemplateLibraryService
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx.core.workspace.registry import (
    WORKSPACE_ARCHIVE_EXTENSION,
    assert_importable_workspace_extract,
    export_workspace_to_zip,
    import_workspace_from_zip,
)
from fx.persistence.session import catalog_engine
from sqlmodel import Session


def test_workspace_archive_extension_is_tplx() -> None:
    assert WORKSPACE_ARCHIVE_EXTENSION == ".tplx"


def test_assert_importable_requires_catalog_db(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    with pytest.raises(ValueError, match="catalog"):
        assert_importable_workspace_extract(root)


def test_assert_importable_passes_with_catalog(tmp_path: Path) -> None:
    root = tmp_path / "ws2"
    root.mkdir()
    init_catalog_db(root)
    assert_importable_workspace_extract(root) is None


def test_export_workspace_zip_excludes_dot_fx_cache(tmp_path: Path) -> None:
    """备份 ZIP 不包含工作空间根下 ``.fx-cache``（批量 Word 缓存等）。"""
    root = tmp_path / "ws_export"
    root.mkdir()
    init_catalog_db(root)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "keep.bin").write_bytes(b"ok")
    junk = root / ".fx-cache" / "batch-docx" / "fx-out-deadbeef.docx"
    junk.parent.mkdir(parents=True, exist_ok=True)
    junk.write_bytes(b"junk")

    out = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, out, template_library_root=tmp_path / "empty-library")

    with zipfile.ZipFile(out, "r") as zf:
        names = set(zf.namelist())
    base = root.name
    assert f"{base}/catalog.db" in names
    assert f"{base}/data/keep.bin" in names
    assert not any(n.startswith(f"{base}/.fx-cache/") for n in names)
    assert not any(".fx-template-library/" in n for n in names)


def test_workspace_archive_roundtrips_template_library(tmp_path: Path) -> None:
    """导出再导入后，模板库条目和文件都还在，并且不留在工作空间目录里。"""
    root = tmp_path / "ws_tpl"
    root.mkdir()
    init_catalog_db(root)
    library = tmp_path / "library"
    source = tmp_path / "合同.docx"
    source.write_bytes(b"template-bytes")
    item = TemplateLibraryService(library).add_template(source, "合同")

    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=library)
    with zipfile.ZipFile(archive, "r") as zf:
        names = zf.namelist()
    assert any(name.endswith(".fx-template-library/templates.json") for name in names)

    restored = tmp_path / "restored-library"
    app_data = tmp_path / "app"
    init_registry_db(app_data)
    summary = import_workspace_from_zip(
        app_data,
        archive,
        "导入后的空间",
        template_library_root=restored,
    )
    service = TemplateLibraryService(restored)
    items = service.list_templates()
    assert [entry.name for entry in items] == ["合同"]
    assert items[0].id == item.id
    assert service.read_template_bytes(items[0].id) == b"template-bytes"
    assert not (Path(summary.root_path) / ".fx-template-library").exists()


def test_workspace_import_keeps_templates_that_exist_only_locally(tmp_path: Path) -> None:
    """导入备份时合并模板库，不删掉这台机器上备份里没有的模板。"""
    root = tmp_path / "ws_keep"
    root.mkdir()
    init_catalog_db(root)
    exported = tmp_path / "exported"
    local_only = tmp_path / "local-only.txt"
    local_only.write_text("stay", encoding="utf-8")
    brought = tmp_path / "brought.txt"
    brought.write_text("come", encoding="utf-8")
    TemplateLibraryService(exported).add_template(brought, "带来的")

    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=exported)

    destination = tmp_path / "destination"
    TemplateLibraryService(destination).add_template(local_only, "本地的")
    app_data = tmp_path / "app2"
    init_registry_db(app_data)
    import_workspace_from_zip(
        app_data,
        archive,
        "合并",
        template_library_root=destination,
    )
    names = {item.name for item in TemplateLibraryService(destination).list_templates()}
    assert names == {"带来的", "本地的"}


def test_export_fails_when_snapshot_blob_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """catalog 快照之后若引用的 blob 消失，导出必须失败，不能产出缺文件的备份。"""
    root = tmp_path / "ws_missing_blob"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    try:
        vfs = VirtualFsService(session, StoragePort(root))
        node = vfs.create_file(ROOT_NODE_ID, "gone.txt", b"payload")
        key = vfs.get(node.id)
        assert key is not None and key.storage_key
        blob = root / key.storage_key
    finally:
        session.close()
        engine.dispose()

    original = __import__("fx.core.workspace.registry", fromlist=["_snapshot_catalog_db"])._snapshot_catalog_db

    def _snapshot_then_delete(source_db: Path, dest_db: Path) -> None:
        original(source_db, dest_db)
        blob.unlink()

    monkeypatch.setattr("fx.core.workspace.registry._snapshot_catalog_db", _snapshot_then_delete)
    archive = tmp_path / "missing.tplx"
    with pytest.raises(FileNotFoundError, match="blob"):
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    assert not archive.exists()


def test_export_replace_failure_keeps_previous_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """覆盖已有备份时若最终替换失败，上一份备份仍在。"""
    root = tmp_path / "ws_replace"
    root.mkdir()
    init_catalog_db(root)
    archive = tmp_path / "keep.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    previous = archive.read_bytes()

    def _boom(src: object, dst: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("fx.core.workspace.registry.os.replace", _boom)
    with pytest.raises(OSError, match="replace failed"):
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    assert archive.read_bytes() == previous


def test_import_rejects_too_many_members(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """成员数量超过上限的备份必须拒绝。"""
    root = tmp_path / "ws_many"
    root.mkdir()
    (root / "data").mkdir()
    (root / "data" / "keep.bin").write_bytes(b"ok")
    init_catalog_db(root)
    archive = tmp_path / "many.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    monkeypatch.setattr("fx.core.workspace.registry.MAX_ZIP_MEMBERS", 1)
    app_data = tmp_path / "app-many"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="成员数量"):
        import_workspace_from_zip(app_data, archive, "过多", template_library_root=tmp_path / "lib-many")


def test_import_rejects_corrupt_catalog_or_missing_blob(tmp_path: Path) -> None:
    """损坏的 catalog 或缺少被引用 blob 的备份必须拒绝，且不留下工作区。"""
    root = tmp_path / "ws_bad"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    try:
        vfs = VirtualFsService(session, StoragePort(root))
        node = vfs.create_file(ROOT_NODE_ID, "need.txt", b"need-bytes")
        key = vfs.get(node.id)
        assert key is not None and key.storage_key
        blob_key = key.storage_key
    finally:
        session.close()
        engine.dispose()

    archive = tmp_path / "good.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")

    broken = tmp_path / "broken.tplx"
    with zipfile.ZipFile(archive, "r") as src, zipfile.ZipFile(broken, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.endswith("catalog.db"):
                data = b"not-a-database"
            dst.writestr(info, data)
    app_data = tmp_path / "app-broken"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="catalog"):
        import_workspace_from_zip(app_data, broken, "坏库", template_library_root=tmp_path / "lib-broken")

    missing = tmp_path / "missing-blob.tplx"
    with zipfile.ZipFile(archive, "r") as src, zipfile.ZipFile(missing, "w") as dst:
        for info in src.infolist():
            if info.filename.endswith(blob_key):
                continue
            dst.writestr(info, src.read(info.filename))
    app_data2 = tmp_path / "app-missing"
    init_registry_db(app_data2)
    with pytest.raises(ValueError, match="缺少"):
        import_workspace_from_zip(app_data2, missing, "缺文件", template_library_root=tmp_path / "lib-missing")
    workspaces = app_data2 / "workspaces"
    leftover = list(workspaces.iterdir()) if workspaces.exists() else []
    assert leftover == []


def test_import_rejects_malicious_template_filename(tmp_path: Path) -> None:
    """备份模板库里的穿越文件名不得改写库外文件。"""
    import json

    root = tmp_path / "ws_tpl_bad"
    root.mkdir()
    init_catalog_db(root)
    archive = tmp_path / "tpl-bad.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    poisoned = tmp_path / "poisoned.tplx"
    marker = tmp_path / "active_workspace.json"
    marker.write_text("keep", encoding="utf-8")
    with zipfile.ZipFile(archive, "r") as src, zipfile.ZipFile(poisoned, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info.filename))
        base = root.name
        dst.writestr(
            f"{base}/.fx-template-library/templates.json",
            json.dumps(
                [
                    {
                        "id": "abcd",
                        "name": "坏",
                        "original_filename": "x.txt",
                        "stored_filename": "../../active_workspace.json",
                        "created_at": "t",
                        "updated_at": "t",
                    }
                ]
            ),
        )
        dst.writestr(f"{base}/.fx-template-library/files/abcd.txt", b"x")
    app_data = tmp_path / "app-poison"
    init_registry_db(app_data)
    library = tmp_path / "lib-poison"
    with pytest.raises(ValueError):
        import_workspace_from_zip(app_data, poisoned, "毒模板", template_library_root=library)
    assert marker.read_text(encoding="utf-8") == "keep"
