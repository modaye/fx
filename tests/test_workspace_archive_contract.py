"""工作空间备份格式：.tplx / catalog 校验。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from fx.persistence.session import init_catalog_db, init_registry_db
from fx.core.workspace.template_library import TemplateLibraryService
from fx.core.workspace.registry import (
    WORKSPACE_ARCHIVE_EXTENSION,
    assert_importable_workspace_extract,
    export_workspace_to_zip,
    import_workspace_from_zip,
)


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


def _workspace_with_file(root: Path, payload: bytes = b"blob-bytes") -> str:
    """建一个带单个文件节点的工作区，返回该节点的 storage_key。"""
    from fx.core.vfs.service import ROOT_NODE_ID
    from fx.core.workspace.catalog import WorkspaceCatalog

    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    try:
        node = catalog.vfs().create_file(ROOT_NODE_ID, "keep.txt", payload)
        stored = catalog.vfs().get(node.id)
        assert stored is not None and stored.storage_key
        return stored.storage_key
    finally:
        catalog.close()


def _rezip_extracted(extracted: Path, archive: Path) -> None:
    with zipfile.ZipFile(archive, "w") as zipped:
        for path in extracted.rglob("*"):
            if path.is_file():
                zipped.write(path, arcname=path.relative_to(extracted).as_posix())


def _assert_import_left_no_workspace(app_data: Path) -> None:
    from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
    from fx.persistence.session import registry_engine

    workspaces = app_data / "workspaces"
    leftover = [path for path in workspaces.iterdir()] if workspaces.exists() else []
    assert leftover == []
    service = WorkspaceRegistryService(AppPaths(app_data))
    try:
        assert service.list_workspaces() == []
    finally:
        registry_engine(app_data).dispose()


def test_import_rejects_archive_over_member_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成员数量超过上限的备份必须拒绝，且不留下工作区。"""
    import fx.core.workspace.registry as registry_mod

    root = tmp_path / "ws_members"
    _workspace_with_file(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    monkeypatch.setattr(registry_mod, "MAX_ARCHIVE_MEMBERS", 1)

    app_data = tmp_path / "app-members"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="成员"):
        import_workspace_from_zip(
            app_data,
            archive,
            "超员导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_import_rejects_archive_over_total_size_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解压总大小超过上限的备份必须拒绝，且不留下工作区。"""
    import fx.core.workspace.registry as registry_mod

    root = tmp_path / "ws_size"
    _workspace_with_file(root, payload=b"x" * 64)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    monkeypatch.setattr(registry_mod, "MAX_ARCHIVE_TOTAL_BYTES", 16)

    app_data = tmp_path / "app-size"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="大小"):
        import_workspace_from_zip(
            app_data,
            archive,
            "超大导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_import_rejects_archive_over_member_size_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单个成员解压大小超过上限的备份必须拒绝。"""
    import fx.core.workspace.registry as registry_mod

    root = tmp_path / "ws_member_size"
    _workspace_with_file(root, payload=b"x" * 64)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    monkeypatch.setattr(registry_mod, "MAX_ARCHIVE_MEMBER_BYTES", 8)

    app_data = tmp_path / "app-member-size"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="大小"):
        import_workspace_from_zip(
            app_data,
            archive,
            "单文件过大",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_import_rejects_archive_over_compression_ratio(tmp_path: Path) -> None:
    """压缩率过高的成员必须拒绝，避免把高压缩炸弹解进工作区。"""
    root = tmp_path / "ws_ratio"
    _workspace_with_file(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr(f"{root.name}/bomb.bin", b"\x00" * 200_000)

    app_data = tmp_path / "app-ratio"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="压缩率"):
        import_workspace_from_zip(
            app_data,
            archive,
            "高压缩导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_import_rejects_corrupt_catalog(tmp_path: Path) -> None:
    """catalog.db 损坏的备份必须拒绝，且不留下工作区。"""
    root = tmp_path / "ws_corrupt"
    _workspace_with_file(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")

    extracted = tmp_path / "extracted-corrupt"
    extracted.mkdir()
    with zipfile.ZipFile(archive, "r") as zipped:
        zipped.extractall(extracted)
    catalog = extracted / root.name / "catalog.db"
    catalog.write_bytes(b"this is not a sqlite database")
    broken = tmp_path / "broken.tplx"
    _rezip_extracted(extracted, broken)

    app_data = tmp_path / "app-corrupt"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="catalog|完整|损坏"):
        import_workspace_from_zip(
            app_data,
            broken,
            "坏库导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_import_rejects_missing_referenced_blob(tmp_path: Path) -> None:
    """库中仍引用的 blob 缺失时必须拒绝导入，且不留下工作区。"""
    root = tmp_path / "ws_missing_blob"
    storage_key = _workspace_with_file(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")

    extracted = tmp_path / "extracted-missing"
    extracted.mkdir()
    with zipfile.ZipFile(archive, "r") as zipped:
        zipped.extractall(extracted)
    blob = extracted / root.name / storage_key
    assert blob.is_file()
    blob.unlink()
    broken = tmp_path / "missing-blob.tplx"
    _rezip_extracted(extracted, broken)

    app_data = tmp_path / "app-missing"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="blob|缺失"):
        import_workspace_from_zip(
            app_data,
            broken,
            "缺文件导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_export_replace_failure_keeps_previous_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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


def test_import_rejects_unmanaged_storage_key(tmp_path: Path) -> None:
    """catalog 把 storage_key 指到 catalog.db 时必须拒绝导入。"""
    import sqlite3

    root = tmp_path / "ws_bad_key"
    _workspace_with_file(root)
    archive = tmp_path / "backup.tplx"
    export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")

    extracted = tmp_path / "extracted-bad-key"
    extracted.mkdir()
    with zipfile.ZipFile(archive, "r") as zipped:
        zipped.extractall(extracted)
    catalog = extracted / root.name / "catalog.db"
    connection = sqlite3.connect(catalog)
    try:
        connection.execute("UPDATE vfs_node SET storage_key = 'catalog.db' WHERE storage_key IS NOT NULL")
        connection.commit()
    finally:
        connection.close()
    poisoned = tmp_path / "bad-key.tplx"
    _rezip_extracted(extracted, poisoned)

    app_data = tmp_path / "app-bad-key"
    init_registry_db(app_data)
    with pytest.raises(ValueError, match="blob|托管|storage_key"):
        import_workspace_from_zip(
            app_data,
            poisoned,
            "坏键导入",
            template_library_root=tmp_path / "imported-library",
        )
    _assert_import_left_no_workspace(app_data)


def test_export_rejects_unmanaged_storage_key(tmp_path: Path) -> None:
    """导出时 catalog 引用非托管键必须失败，避免把 catalog.db 当 blob 复制。"""
    import sqlite3

    from fx.persistence.session import catalog_db_path

    root = tmp_path / "ws_export_bad_key"
    _workspace_with_file(root)
    connection = sqlite3.connect(catalog_db_path(root))
    try:
        connection.execute("UPDATE vfs_node SET storage_key = 'catalog.db' WHERE storage_key IS NOT NULL")
        connection.commit()
    finally:
        connection.close()

    archive = tmp_path / "bad-export.tplx"
    with pytest.raises((ValueError, FileNotFoundError), match="blob|托管|storage_key"):
        export_workspace_to_zip(root, archive, template_library_root=tmp_path / "empty-library")
    assert not archive.exists()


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
