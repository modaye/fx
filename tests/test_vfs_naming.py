"""节点命名规则：可落盘校验、同名比较、冲突名与副本名生成（不依赖数据库）。"""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import pytest

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.persistence.repository import NodeRepository
from fx.core.vfs.service import VirtualFsService
from fx.core.vfs.naming import (
    NameIndex,
    accept_node_name,
    copy_name,
    find_child_by_name,
    same_fs_name,
    unique_name,
)
from fx.core.vfs.spec import VirtualFsError

_MOMENT = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


def _node(node_id: str, name: str, *, folder: bool = False) -> NodeDTO:
    return NodeDTO(
        id=node_id,
        parent_id="p",
        name=name,
        kind=NodeKind.FOLDER if folder else NodeKind.FILE,
        order_index=0,
        storage_key=None if folder else f"blobs/{node_id}",
        mime_type="inode/directory" if folder else "text/plain",
        size_bytes=None if folder else 1,
        extra={},
        created_at=_MOMENT,
        updated_at=_MOMENT,
    )


class _Index:
    """按「已占用名称集合」回答同名查询。"""

    def __init__(self, taken: set[str] | None = None, *, always_taken: bool = False) -> None:
        self._taken = {t.casefold() for t in (taken or set())}
        self._always = always_taken

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        return True if self._always else name.casefold() in self._taken


def test_virtual_fs_service_and_repository_satisfy_name_index() -> None:
    expected = sorted(NameIndex.__protocol_attrs__)
    assert expected == ["child_name_exists"]
    for cls in (VirtualFsService, NodeRepository):
        missing = sorted(name for name in NameIndex.__protocol_attrs__ if not hasattr(cls, name))
        assert missing == []


class TestSameFsName:
    def test_case_folding_matches_platform(self) -> None:
        from fx.core.vfs.naming import fs_names_are_case_insensitive

        assert same_fs_name("Readme.TXT", "readme.txt") is fs_names_are_case_insensitive()

    def test_equal_names_always_match(self) -> None:
        assert same_fs_name("报告.docx", "报告.docx")


class TestAcceptNodeName:
    def test_strips_surrounding_space(self) -> None:
        assert accept_node_name("  说明.docx  ") == "说明.docx"

    def test_rejects_illegal_characters(self) -> None:
        with pytest.raises(VirtualFsError, match="不能包含这些字符"):
            accept_node_name("a<b.txt")

    def test_rejects_empty(self) -> None:
        with pytest.raises(VirtualFsError, match="请填写文件名"):
            accept_node_name("   ")

    def test_rejects_reserved_device_name(self) -> None:
        with pytest.raises(VirtualFsError, match="保留名称"):
            accept_node_name("CON.txt")


class TestFindChildByName:
    def test_requires_matching_kind(self) -> None:
        kids = [_node("f", "a.txt"), _node("d", "docs", folder=True)]
        assert find_child_by_name(kids, "a.txt", folder=False).id == "f"
        assert find_child_by_name(kids, "a.txt", folder=True) is None
        assert find_child_by_name(kids, "docs", folder=True).id == "d"

    @pytest.mark.skipif(sys.platform != "win32", reason="非 Windows 区分大小写")
    def test_matches_case_insensitively_on_windows(self) -> None:
        kids = [_node("d", "docs", folder=True)]
        assert find_child_by_name(kids, "DOCS", folder=True).id == "d"

    def test_blank_name_never_matches(self) -> None:
        kids = [_node("f", "")]
        assert find_child_by_name(kids, "  ", folder=False) is None


class TestUniqueName:
    def test_free_name_returned_as_is(self) -> None:
        assert unique_name(_Index(), "p", "notes.md") == "notes.md"

    def test_suffix_inserted_before_extension(self) -> None:
        got = unique_name(_Index({"notes.md"}), "p", "notes.md")
        assert got.startswith("notes_")
        assert got.endswith(".md")
        assert len(got) == len("notes_") + 8 + len(".md")

    def test_dotfile_keeps_whole_name_as_base(self) -> None:
        got = unique_name(_Index({".gitignore"}), "p", ".gitignore")
        assert got.startswith(".gitignore_")

    def test_raises_when_exhausted(self) -> None:
        with pytest.raises(VirtualFsError, match="无法生成唯一文件名"):
            unique_name(_Index(always_taken=True), "p", "a.txt")


class TestCopyName:
    def test_plain_copy_first(self) -> None:
        assert copy_name(_Index(), "p", "a.txt") == "a copy.txt"

    def test_numbered_copy_after_conflict(self) -> None:
        assert copy_name(_Index({"a copy.txt"}), "p", "a.txt") == "a copy(1).txt"

    def test_extensionless_name(self) -> None:
        assert copy_name(_Index(), "p", "notes") == "notes copy"

    def test_raises_when_exhausted(self) -> None:
        with pytest.raises(VirtualFsError, match="无法生成副本名称"):
            copy_name(_Index(always_taken=True), "p", "a.txt")


def test_windows_case_insensitive_child_names(vfs: VirtualFsService, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows 语义下仅大小写不同的同级名称视为冲突；Linux 语义下可以并存。"""
    from fx.core.vfs.spec import ROOT_NODE_ID

    vfs.create_file(ROOT_NODE_ID, "Report.xlsx", b"a")
    monkeypatch.setattr("fx.core.vfs.naming.fs_names_are_case_insensitive", lambda: True)
    monkeypatch.setattr("fx.persistence.repository.fs_names_are_case_insensitive", lambda: True)
    with pytest.raises(VirtualFsError, match="同名"):
        vfs.create_file(ROOT_NODE_ID, "report.xlsx", b"b")
    assert vfs.suggest_unique_file_name(ROOT_NODE_ID, "report.xlsx") != "report.xlsx"

    monkeypatch.setattr("fx.core.vfs.naming.fs_names_are_case_insensitive", lambda: False)
    monkeypatch.setattr("fx.persistence.repository.fs_names_are_case_insensitive", lambda: False)
    other = vfs.create_file(ROOT_NODE_ID, "report.xlsx", b"b")
    assert other.name == "report.xlsx"
