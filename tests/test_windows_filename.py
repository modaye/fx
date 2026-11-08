"""Windows 文件名：拒绝写入工作区，另存与转 PDF 时替换成可落盘的名称。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.domain.windows_filename import (
    sanitize_windows_filename,
    sanitize_windows_relative_path,
    windows_filename_problem,
)
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsError, VirtualFsService
from fx.ui.system_open import write_temp_copy


def test_problem_names_illegal_characters_and_reserved_device() -> None:
    star = windows_filename_problem("*说明.docx")
    assert star is not None
    assert "*" in star
    assert windows_filename_problem("报告.docx") is None
    assert windows_filename_problem("CON.docx") is not None
    assert windows_filename_problem("报告.") is not None


def test_sanitize_keeps_extension_and_can_be_written(tmp_path: Path) -> None:
    name = sanitize_windows_filename("*说明.docx")
    assert name == "_说明.docx"
    assert sanitize_windows_filename("报告?.pdf") == "报告_.pdf"
    assert sanitize_windows_filename("CON.docx") == "CON_.docx"
    assert sanitize_windows_filename("a:b") == "a_b"
    path = tmp_path / name
    path.write_bytes(b"pdf")
    assert path.read_bytes() == b"pdf"


def test_sanitize_relative_path_replaces_each_segment() -> None:
    safe = sanitize_windows_relative_path(Path("*目录") / "说明?.docx")
    assert safe == Path("_目录") / "说明_.docx"


def test_temp_copy_ignores_illegal_characters_in_stem() -> None:
    path = write_temp_copy("*说明.docx", b"abc")
    try:
        assert path.suffix == ".docx"
        assert "*" not in path.name
        assert path.read_bytes() == b"abc"
    finally:
        path.unlink(missing_ok=True)


def test_vfs_rejects_illegal_create_and_rename(vfs: VirtualFsService) -> None:
    with pytest.raises(VirtualFsError, match=r"\*"):
        vfs.create_file(ROOT_NODE_ID, "*说明.docx", b"x")
    with pytest.raises(VirtualFsError, match=r"\?"):
        vfs.create_folder(ROOT_NODE_ID, "目录?")
    node = vfs.create_file(ROOT_NODE_ID, "说明.docx", b"x")
    with pytest.raises(VirtualFsError, match=r"\*"):
        vfs.rename(node.id, "*说明.docx")
    assert vfs.get(node.id) is not None
    assert vfs.get(node.id).name == "说明.docx"  # type: ignore[union-attr]
