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
