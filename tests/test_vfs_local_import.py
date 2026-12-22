"""本地导入：读盘失败回调的「重试/跳过」分支、锁文件过滤与目录递归（宿主为内存记录桩）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.services.virtual_fs import VirtualFsService
from fx.services.vfs.local_import import ImportHost, LocalImporter
from fx.services.vfs.spec import ImportCancelled, VirtualFsError

_MOMENT = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


def _dto(node_id: str, name: str, *, folder: bool) -> NodeDTO:
    return NodeDTO(
        id=node_id,
        parent_id="root",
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


class _Host:
    """记录新建目录与写入请求；冲突消解本身由 :mod:`fx.services.vfs.conflicts` 负责，此处只模拟 ``skip``。"""

    def __init__(self) -> None:
        self.names: dict[str, set[str]] = {"root": set()}
        self.folders: list[tuple[str, str]] = []
        self.written: list[tuple[str, str, bytes]] = []
        self._seq = 0

    def take(self, parent_id: str, name: str) -> None:
        self.names.setdefault(parent_id, set()).add(name.casefold())

    def get(self, node_id: str) -> NodeDTO | None:
        if node_id == "root":
            return _dto(node_id, "工作空间", folder=True)
        return None if node_id not in self.names else _dto(node_id, node_id, folder=True)

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        return name.casefold() in self.names.get(parent_id or "", set())

    def create_folder(self, parent_id: str, name: str) -> NodeDTO:
        self._seq += 1
        node_id = f"folder{self._seq}"
        self.folders.append((parent_id, name))
        self.names[node_id] = set()
        self.take(parent_id, name)
        return _dto(node_id, name, folder=True)

    def create_folder_resolving_name_conflict(
        self,
        parent_id: str,
        name: str,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        if conflict == "skip" and self.child_name_exists(parent_id, name):
            return None
        if self.child_name_exists(parent_id, name):
            name = f"{name}_2"
        return self.create_folder(parent_id, name)

    def write_file_resolving_name_conflict(
        self,
        parent_id: str,
        desired_name: str,
        data: bytes,
        *,
        extra: dict[str, Any] | None = None,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        if conflict == "skip" and self.child_name_exists(parent_id, desired_name):
            return None
        self._seq += 1
        self.written.append((parent_id, desired_name, data))
        return _dto(f"file{self._seq}", desired_name, folder=False)


def test_virtual_fs_service_implements_every_import_host_member() -> None:
    missing = sorted(name for name in ImportHost.__protocol_attrs__ if not hasattr(VirtualFsService, name))
    assert missing == []


class TestGuards:
    def test_missing_path_raises(self, tmp_path: Path) -> None:
        with pytest.raises(VirtualFsError, match="本地路径不存在"):
            LocalImporter(_Host()).import_path(tmp_path / "nope.txt", "root")

    def test_invalid_target_parent(self, tmp_path: Path) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")
        with pytest.raises(VirtualFsError, match="目标父节点无效"):
            LocalImporter(_Host()).import_path(src, "ghost")

    def test_cancelled_before_reading(self, tmp_path: Path) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")
        with pytest.raises(ImportCancelled):
            LocalImporter(_Host()).import_path(src, "root", cancel_check=lambda: True)

    def test_office_lock_file_is_skipped_without_reading(self, tmp_path: Path) -> None:
        host = _Host()
        lock = tmp_path / "~$doc.docx"
        lock.write_text("locked", encoding="utf-8")
        seen: list[str] = []
        out = LocalImporter(host).import_path(lock, "root", on_file_imported=seen.append)
        assert out is None
        assert seen == []
        assert host.written == []

    def test_unsupported_path_type(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(Path, "exists", lambda self: True)
        monkeypatch.setattr(Path, "is_file", lambda self: False)
        monkeypatch.setattr(Path, "is_dir", lambda self: False)
        with pytest.raises(VirtualFsError, match="不支持的路径类型"):
            LocalImporter(_Host()).import_path(tmp_path / "weird", "root")


class TestReadErrors:
    def test_raises_when_no_callback(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")

        def boom(self: Path) -> bytes:
            raise OSError("device is busy")

        monkeypatch.setattr(Path, "read_bytes", boom)
        with pytest.raises(OSError, match="device is busy"):
            LocalImporter(_Host()).import_path(src, "root")

    def test_skip_decision_reports_name(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")

        def boom(self: Path) -> bytes:
            raise OSError("locked")

        monkeypatch.setattr(Path, "read_bytes", boom)
        host = _Host()
        seen: list[str] = []
        out = LocalImporter(host).import_path(
            src,
            "root",
            on_file_imported=seen.append,
            on_file_read_error=lambda path, err: "skip",
        )
        assert out is None
        assert seen == ["a.txt"]
        assert host.written == []

    def test_retry_then_success(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "a.txt"
        src.write_bytes(b"payload")
        attempts: list[str] = []

        def flaky(self: Path) -> bytes:
            attempts.append(self.name)
            if len(attempts) == 1:
                raise OSError("locked")
            return b"payload"

        monkeypatch.setattr(Path, "read_bytes", flaky)
        host = _Host()
        decisions: list[Exception] = []
        out = LocalImporter(host).import_path(
            src,
            "root",
            on_file_read_error=lambda path, err: decisions.append(err) or "retry",
        )
        assert out.name == "a.txt"
        assert host.written == [("root", "a.txt", b"payload")]
        assert len(decisions) == 1

    def test_retry_then_cancel(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")

        def boom(self: Path) -> bytes:
            raise OSError("locked")

        monkeypatch.setattr(Path, "read_bytes", boom)
        cancel = [False]

        def on_error(path: Path, err: Exception) -> str:  # noqa: ARG001
            cancel[0] = True
            return "retry"

        with pytest.raises(ImportCancelled):
            LocalImporter(_Host()).import_path(src, "root", on_file_read_error=on_error, cancel_check=lambda: cancel[0])

    def test_other_decision_cancels(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        src = tmp_path / "a.txt"
        src.write_text("x", encoding="utf-8")

        def boom(self: Path) -> bytes:
            raise OSError("locked")

        monkeypatch.setattr(Path, "read_bytes", boom)
        with pytest.raises(ImportCancelled):
            LocalImporter(_Host()).import_path(src, "root", on_file_read_error=lambda path, err: "abort")


class TestDirectoryTree:
    def _tree(self, tmp_path: Path) -> Path:
        tree = tmp_path / "tree"
        (tree / "sub").mkdir(parents=True)
        (tree / "b.txt").write_bytes(b"b")
        (tree / "A.txt").write_bytes(b"a")
        (tree / "sub" / "c.txt").write_bytes(b"c")
        (tree / "sub" / "~$lock.docx").write_bytes(b"")
        return tree

    def test_imports_files_then_subfolders_in_lowercase_order(self, tmp_path: Path) -> None:
        tree = self._tree(tmp_path)
        host = _Host()
        seen: list[str] = []
        out = LocalImporter(host).import_path(tree, "root", on_file_imported=seen.append)
        assert out.name == "tree"
        assert [w[1] for w in host.written] == ["A.txt", "b.txt", "c.txt"]
        assert seen == ["A.txt", "b.txt", "c.txt"]
        assert host.folders[0] == ("root", "tree")

    def test_uniqueifies_folder_name_when_taken(self, tmp_path: Path) -> None:
        tree = self._tree(tmp_path)
        host = _Host()
        host.take("root", "tree")
        out = LocalImporter(host).import_path(tree, "root")
        assert out.name != "tree"
        assert out.name.startswith("tree_")

    def test_cancel_stops_mid_recursion(self, tmp_path: Path) -> None:
        tree = self._tree(tmp_path)
        host = _Host()
        calls = [0]

        def cancel() -> bool:
            calls[0] += 1
            return calls[0] > 2

        with pytest.raises(ImportCancelled):
            LocalImporter(host).import_path(tree, "root", cancel_check=cancel)
        assert host.folders == [("root", "tree")]
        assert host.written == []

    def test_conflict_skip_returns_no_write(self, tmp_path: Path) -> None:
        src = tmp_path / "a.txt"
        src.write_bytes(b"x")
        host = _Host()
        host.take("root", "a.txt")
        out = LocalImporter(host).import_path(src, "root", conflict="skip")
        assert out is None
        assert host.written == []
