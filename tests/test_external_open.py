"""用系统默认程序打开节点：临时副本复用、参数覆盖与失败上报（真实外部编辑服务 + 桩工作区）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.presentation.adapters.qt_external_edit_watch import ExternalEditWatch
from fx.ui import external_open as external_open_module
from fx.ui.external_open import NodeSystemOpener, NodeSystemOpenerDeps


class _Vfs:
    def __init__(self, nodes: dict[str, object], payload: bytes = b"v1") -> None:
        self._nodes = nodes
        self.payload = payload
        self.read_calls: list[str] = []

    def get(self, node_id: str):
        return self._nodes.get(node_id)

    def read_file_bytes(self, node_id: str) -> bytes:
        self.read_calls.append(node_id)
        return self.payload


class _Workspace:
    def __init__(self, vfs: _Vfs, *, has_catalog: bool = True) -> None:
        self.catalog = SimpleNamespace() if has_catalog else None
        self._vfs = vfs

    def require_vfs(self) -> _Vfs:
        return self._vfs


class _StatusBar:
    def __init__(self) -> None:
        self.infos: list[tuple[str, int]] = []

    def show_info(self, message: str, timeout_ms: int = 0) -> None:
        self.infos.append((message, timeout_ms))


class _Rig:
    """一套真服务 + 假宿主：记录写副本与启动调用。"""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        nodes: dict[str, object] | None = None,
        payload: bytes = b"v1",
        has_catalog: bool = True,
    ) -> None:
        self.tmp = tmp_path
        self.written: list[tuple[str, bytes, str]] = []
        self.launched: list[Path] = []
        self.errors: list[tuple[str, Exception]] = []
        self.status_bar = _StatusBar()
        if nodes is None:
            nodes = {"n1": SimpleNamespace(name="报告.docx", is_file=True)}
        self.vfs = _Vfs(nodes, payload)
        self.watch = ExternalEditWatch()
        service = ExternalEditService(watch=self.watch)
        monkeypatch.setattr(external_open_module, "write_temp_copy", self._write)
        monkeypatch.setattr(external_open_module, "open_local_default", self._launch)
        self.opener = NodeSystemOpener(
            NodeSystemOpenerDeps(
                workspace=_Workspace(self.vfs, has_catalog=has_catalog),  # type: ignore[arg-type]
                external_edits=service,
                status_bar=self.status_bar,  # type: ignore[arg-type]
                report_error=lambda title, exc: self.errors.append((title, exc)),
            )
        )

    def _write(self, suggested_name: str, data: bytes, *, prefix: str = "fx_open_") -> Path:
        self.written.append((suggested_name, data, prefix))
        path = self.tmp / f"{prefix}copy{Path(suggested_name).suffix}"
        path.write_bytes(data)
        return path

    def _launch(self, path: str | Path) -> None:
        self.launched.append(Path(path))

    def close(self) -> None:
        self.watch.shutdown()


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    r = _Rig(tmp_path, monkeypatch)
    try:
        yield r
    finally:
        r.close()


class TestGuards:
    def test_without_catalog_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        r = _Rig(tmp_path, monkeypatch, has_catalog=False)
        try:
            assert r.opener.open_node("n1") is None
            assert r.written == [] and r.launched == []
        finally:
            r.close()

    def test_missing_node_returns_none(self, rig: _Rig) -> None:
        assert rig.opener.open_node("nope") is None
        assert rig.errors == []

    def test_folder_node_returns_none(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        r = _Rig(tmp_path, monkeypatch, nodes={"d1": SimpleNamespace(name="目录", is_file=False)})
        try:
            assert r.opener.open_node("d1") is None
            assert r.written == []
        finally:
            r.close()


class TestFreshOpen:
    def test_writes_copy_launches_and_reports_new(self, rig: _Rig) -> None:
        path = rig.opener.open_node("n1")
        assert path is not None
        assert rig.written == [("报告.docx", b"v1", "fx_open_")]
        assert rig.launched == [path]
        assert rig.status_bar.infos == [("已在系统默认应用中打开: 报告.docx", 2500)]
        assert rig.errors == []

    def test_data_override_skips_vfs_read(self, rig: _Rig) -> None:
        rig.opener.open_node("n1", data=b"inline")
        assert rig.vfs.read_calls == []
        assert rig.written[0][1] == b"inline"

    def test_filename_override_used_for_copy(self, rig: _Rig) -> None:
        rig.opener.open_node("n1", filename="另一份.docx")
        assert rig.written[0][0] == "另一份.docx"

    def test_prefix_is_passed_through(self, rig: _Rig) -> None:
        rig.opener.open_node("n1", prefix="fx_xlsx_open_")
        assert rig.written[0][2] == "fx_xlsx_open_"


class TestReusedOpen:
    def test_reuses_registered_path_and_focuses(self, rig: _Rig) -> None:
        existing = rig.tmp / "fx_open_existing.docx"
        existing.write_bytes(b"v1")
        rig.watch.register("n1", existing)

        path = rig.opener.open_node("n1")
        assert path is not None
        assert path.resolve() == existing.resolve()
        assert rig.written == []
        assert rig.launched == [path]
        assert rig.status_bar.infos == [("该文件已在外部打开，已尝试聚焦: 报告.docx", 3500)]


class TestWorkspaceRefresh:
    def test_reopen_replaces_stale_temp_with_workspace_bytes(self, rig: _Rig) -> None:
        existing = rig.tmp / "fx_open_existing.docx"
        existing.write_bytes(b"old")
        rig.watch.register("n1", existing)
        rig.vfs.payload = b"new"

        path = rig.opener.open_node("n1")

        assert path is not None
        assert path.resolve() == existing.resolve()
        assert existing.read_bytes() == b"new"
        assert rig.written == []
        assert rig.status_bar.infos == [("「报告.docx」已用工作区最新内容打开。", 8000)]

    def test_reopen_keeps_unsynced_external_edit(self, rig: _Rig) -> None:
        existing = rig.tmp / "fx_open_existing.docx"
        existing.write_bytes(b"v1")
        rig.watch.register("n1", existing)
        existing.write_bytes(b"user-saved")
        rig.vfs.payload = b"workspace"

        path = rig.opener.open_node("n1")

        assert path is not None
        assert existing.read_bytes() == b"user-saved"
        assert rig.status_bar.infos == [("该文件已在外部打开，已尝试聚焦: 报告.docx", 3500)]

    def test_locked_temp_stays_old_and_warns(self, rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        existing = rig.tmp / "fx_open_existing.docx"
        existing.write_bytes(b"old")
        rig.watch.register("n1", existing)
        rig.vfs.payload = b"new"

        def locked(self: Path, data: bytes) -> int:
            raise PermissionError(data)

        monkeypatch.setattr(Path, "write_bytes", locked)
        path = rig.opener.open_node("n1")

        assert path is not None
        assert existing.read_bytes() == b"old"
        assert rig.status_bar.infos == [
            ("「报告.docx」工作区已是新内容，外部窗口仍是上一份。请关闭后再打开。", 12_000)
        ]


class TestFailure:
    def test_launch_error_is_reported_and_returns_none(self, rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(path: str | Path) -> None:
            raise OSError(path)

        monkeypatch.setattr(external_open_module, "open_local_default", boom)
        assert rig.opener.open_node("n1") is None
        assert [t for t, _ in rig.errors] == ["打开失败"]
        assert rig.status_bar.infos == []

    def test_rejected_prefix_is_reported(self, rig: _Rig) -> None:
        assert rig.opener.open_node("n1", prefix="other_") is None
        assert [t for t, _ in rig.errors] == ["打开失败"]

    def test_vfs_read_error_is_reported(self, rig: _Rig) -> None:
        def unreadable(_node_id: str) -> bytes:
            raise RuntimeError("文件已损坏")

        rig.vfs.read_file_bytes = unreadable  # type: ignore[method-assign]
        assert rig.opener.open_node("n1") is None
        assert str(rig.errors[0][1]) == "文件已损坏"
