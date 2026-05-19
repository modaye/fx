"""本地导入工作线程辅助函数测试。"""

from __future__ import annotations

from pathlib import Path

from fx.ui.workers.local_import_worker import count_import_files


def test_count_import_files_single_file(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    assert count_import_files([f]) == 1


def test_count_import_files_recurses(tmp_path: Path) -> None:
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "a.txt").write_text("1", encoding="utf-8")
    (tmp_path / "s" / "sub").mkdir()
    (tmp_path / "s" / "sub" / "b.txt").write_text("2", encoding="utf-8")
    assert count_import_files([tmp_path / "s"]) == 2


def test_count_import_files_ignores_office_lock(tmp_path: Path) -> None:
    """``~$`` 前缀的 Office 锁文件不计入待导入总数。"""
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "keep.txt").write_text("1", encoding="utf-8")
    (tmp_path / "s" / "~$lock.docx").write_text("x", encoding="utf-8")
    assert count_import_files([tmp_path / "s"]) == 1


def test_count_import_files_missing_returns_zero() -> None:
    assert count_import_files([Path("/nonexistent/path/xyz")]) == 0
