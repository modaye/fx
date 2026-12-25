"""应用级模板库服务测试。"""

from __future__ import annotations

from pathlib import Path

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
