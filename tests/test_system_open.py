"""本机落盘路径工具：``unique_disk_path`` 的避让与命名规范。

导出、合并与本机批量转换三处都依赖它选出不覆盖已有文件的目标路径。
"""

from __future__ import annotations

from pathlib import Path

from fx.ui.system_open import unique_disk_path


def test_returns_requested_name_when_slot_is_free(tmp_path: Path) -> None:
    target = unique_disk_path(tmp_path, "报告.docx")
    assert target == tmp_path / "报告.docx"
    assert not target.exists()


def test_appends_counter_instead_of_overwriting(tmp_path: Path) -> None:
    (tmp_path / "报告.pdf").write_bytes(b"first")

    second = unique_disk_path(tmp_path, "报告.pdf")
    assert second == tmp_path / "报告 (2).pdf"
    second.write_bytes(b"second")

    assert unique_disk_path(tmp_path, "报告.pdf") == tmp_path / "报告 (3).pdf"
    assert (tmp_path / "报告.pdf").read_bytes() == b"first"


def test_sanitizes_windows_illegal_characters_before_naming(tmp_path: Path) -> None:
    target = unique_disk_path(tmp_path, "*说明?甲.docx")
    assert target.name == "_说明_甲.docx"


def test_empty_filename_falls_back_to_placeholder(tmp_path: Path) -> None:
    assert unique_disk_path(tmp_path, "  ").name == "未命名"


__all__: list[str] = []
