"""应用级模板库服务测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fx.core.workspace.template_library import TemplateLibraryError, TemplateLibraryService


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


def _write_snapshot(snapshot: Path, stored_filename: str, payload: bytes = b"evil") -> None:
    files = snapshot / "files"
    files.mkdir(parents=True)
    # 穿越名不能真的写到 files 外面，测试只把恶意名字写进清单。
    (snapshot / "templates.json").write_text(
        json.dumps(
            [
                {
                    "id": "abcd",
                    "name": "坏模板",
                    "original_filename": "payload.txt",
                    "stored_filename": stored_filename,
                    "created_at": "t",
                    "updated_at": "t",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    safe = files / "abcd.txt"
    safe.write_bytes(payload)


def test_merge_snapshot_rejects_path_traversal(tmp_path: Path) -> None:
    """备份里的 stored_filename 不得写出模板库 files/。"""
    root = tmp_path / "tpllib"
    svc = TemplateLibraryService(root)
    marker = tmp_path / "active_workspace.json"
    marker.write_text("keep", encoding="utf-8")
    payload = tmp_path / "payload.txt"
    payload.write_text("outside", encoding="utf-8")

    snapshot = tmp_path / "snap"
    _write_snapshot(snapshot, "../payload.txt")
    with pytest.raises(TemplateLibraryError):
        svc.merge_snapshot(snapshot)
    assert payload.read_text(encoding="utf-8") == "outside"
    assert not (root / "payload.txt").exists()

    snapshot2 = tmp_path / "snap2"
    _write_snapshot(snapshot2, "../../active_workspace.json")
    with pytest.raises(TemplateLibraryError):
        svc.merge_snapshot(snapshot2)
    assert marker.read_text(encoding="utf-8") == "keep"


def test_corrupt_manifest_does_not_wipe_templates(tmp_path: Path) -> None:
    """清单损坏时添加模板必须失败，不能把空列表写回去。"""
    root = tmp_path / "tpllib"
    src = tmp_path / "demo.txt"
    src.write_text("hello", encoding="utf-8")
    svc = TemplateLibraryService(root)
    item = svc.add_template(src, "演示")
    manifest = root / "templates.json"
    manifest.write_text("{not-json", encoding="utf-8")
    extra = tmp_path / "extra.txt"
    extra.write_text("more", encoding="utf-8")
    with pytest.raises(TemplateLibraryError):
        svc.add_template(extra, "新的")
    assert manifest.read_text(encoding="utf-8") == "{not-json"
    stored = root / "files" / item.stored_filename
    assert stored.is_file()
    assert stored.read_bytes() == b"hello"


def test_replace_keeps_old_file_when_copy_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """替换复制失败时，旧模板文件仍在。"""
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
