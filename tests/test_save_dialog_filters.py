"""save_dialog_filters 单元测试（无 Qt）。"""

from __future__ import annotations

from fx.ui.save_dialog_filters import build_qfile_save_filters


def test_build_filters_docx_first() -> None:
    f = build_qfile_save_filters("报告.docx")
    assert f.startswith("Word 文档 (*.docx)")
    assert f.endswith("所有文件 (*.*)")
    assert ";;" in f


def test_build_filters_unknown_ext() -> None:
    f = build_qfile_save_filters("data.xyz")
    assert "XYZ 文件 (*.xyz)" in f
    assert "所有文件 (*.*)" in f


def test_build_filters_no_ext() -> None:
    f = build_qfile_save_filters("README")
    assert f == "所有文件 (*.*)"
