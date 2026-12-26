"""应用级模板库服务测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fx.core.workspace.template_library import TemplateLibraryService


def test_template_library_crud(tmp_path: Path) -> None:
    root = tmp_path / "tpllib"
    src = tmp_path / "demo.txt"
    src.write_text("hello", encoding="utf-8")
    svc = TemplateLibraryService(root)

    item = svc.add_template(src, "演示")
    assert item.name == "演示"
    assert svc.read_template_bytes(item.id) == b"hello"

    svc.rename_template(item.id, "演示2")
    assert svc.list_templates()[0].name == "演示2"

    repl = tmp_path / "other.md"
    repl.write_text("world", encoding="utf-8")
    svc.replace_template_file(item.id, repl)
    assert svc.read_template_bytes(item.id) == b"world"
    assert svc.list_templates()[0].original_filename == "other.md"

    svc.delete_template(item.id)
    assert svc.list_templates() == []


def _write_snapshot(snapshot: Path, stored_filename: str, payload: bytes, template_id: str = "incoming") -> None:
    """写出一份只含一条记录的模板库快照，``stored_filename`` 由调用方指定。"""
    files_dir = snapshot / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    source = files_dir / stored_filename
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(payload)
    (snapshot / "templates.json").write_text(
        json.dumps(
            [
                {
                    "id": template_id,
                    "name": "外来",
                    "original_filename": "payload.txt",
                    "stored_filename": stored_filename,
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_merge_snapshot_rejects_stored_filename_outside_files(tmp_path: Path) -> None:
    """T-tpl-path：恶意 stored_filename 不得改写库外文件，合并必须失败。"""
    app_data = tmp_path / "app"
    app_data.mkdir()
    library = app_data / "template_library"
    marker = app_data / "active_workspace.json"
    marker.write_text('{"id":"safe"}', encoding="utf-8")
    outside_payload = library / "payload.txt"

    svc = TemplateLibraryService(library)
    kept = tmp_path / "keep.txt"
    kept.write_text("keep", encoding="utf-8")
    item = svc.add_template(kept, "保留")

    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, "../payload.txt", b"pwned-payload")
    with pytest.raises(ValueError, match="模板文件名非法"):
        svc.merge_snapshot(snapshot)
    assert not outside_payload.exists()
    assert marker.read_text(encoding="utf-8") == '{"id":"safe"}'
    assert svc.read_template_bytes(item.id) == b"keep"
    assert [entry.name for entry in svc.list_templates()] == ["保留"]

    evil_marker_source = tmp_path / "active_workspace.json"
    _write_snapshot(snapshot, "../../active_workspace.json", b'{"id":"pwned"}')
    with pytest.raises(ValueError, match="模板文件名非法"):
        svc.merge_snapshot(snapshot)
    assert marker.read_text(encoding="utf-8") == '{"id":"safe"}'
    assert evil_marker_source.read_text(encoding="utf-8") == '{"id":"pwned"}'
    assert svc.read_template_bytes(item.id) == b"keep"


def test_merge_snapshot_copies_legal_stored_filename(tmp_path: Path) -> None:
    """合法单层文件名仍可合并进模板库。"""
    library = tmp_path / "library"
    svc = TemplateLibraryService(library)
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, "incoming.txt", b"from-backup")

    assert svc.merge_snapshot(snapshot) == 1
    items = svc.list_templates()
    assert [entry.name for entry in items] == ["外来"]
    assert svc.read_template_bytes(items[0].id) == b"from-backup"
    assert (library / "files" / "incoming.txt").read_bytes() == b"from-backup"


def test_merge_snapshot_rolls_back_copied_files_when_manifest_write_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """合并写清单失败时，已经复制进库的文件要撤回。"""
    library = tmp_path / "library"
    svc = TemplateLibraryService(library)
    kept = tmp_path / "keep.txt"
    kept.write_text("keep", encoding="utf-8")
    item = svc.add_template(kept, "保留")
    snapshot = tmp_path / "snapshot"
    _write_snapshot(snapshot, "incoming.txt", b"from-backup")

    def _boom(_rows: list[dict[str, object]]) -> None:
        raise OSError("manifest write failed")

    monkeypatch.setattr(svc, "_write_rows", _boom)
    with pytest.raises(OSError, match="manifest write failed"):
        svc.merge_snapshot(snapshot)

    assert not (library / "files" / "incoming.txt").exists()
    assert svc.read_template_bytes(item.id) == b"keep"
    assert [entry.name for entry in svc.list_templates()] == ["保留"]


def test_corrupt_manifest_is_not_rewritten_as_empty(tmp_path: Path) -> None:
    """T-tpl-corrupt：清单损坏后添加模板必须失败，原清单与原文件都还在。"""
    root = tmp_path / "tpllib"
    src = tmp_path / "demo.txt"
    src.write_text("hello", encoding="utf-8")
    svc = TemplateLibraryService(root)
    item = svc.add_template(src, "演示")
    stored = root / "files" / item.stored_filename
    manifest = root / "templates.json"
    corrupt = "{not-json"
    manifest.write_text(corrupt, encoding="utf-8")

    extra = tmp_path / "extra.txt"
    extra.write_text("extra", encoding="utf-8")
    with pytest.raises(ValueError, match="模板库清单损坏"):
        svc.add_template(extra, "新模板")

    assert manifest.read_text(encoding="utf-8") == corrupt
    assert stored.read_bytes() == b"hello"
    assert stored.is_file()


def test_replace_keeps_old_file_when_copy_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-tpl-replace：替换时 copy2 失败，旧模板文件仍在且可读。"""
    root = tmp_path / "tpllib"
    src = tmp_path / "demo.txt"
    src.write_text("hello", encoding="utf-8")
    svc = TemplateLibraryService(root)
    item = svc.add_template(src, "演示")

    repl = tmp_path / "other.md"
    repl.write_text("world", encoding="utf-8")

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("copy failed")

    monkeypatch.setattr("fx.core.workspace.template_library.shutil.copy2", _boom)
    with pytest.raises(OSError, match="copy failed"):
        svc.replace_template_file(item.id, repl)

    assert svc.read_template_bytes(item.id) == b"hello"
    assert (root / "files" / item.stored_filename).read_bytes() == b"hello"
    assert svc.list_templates()[0].original_filename == "demo.txt"
