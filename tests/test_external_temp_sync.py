"""外部临时文件监听：同节点只保留一份可复用登记。"""

from __future__ import annotations

from pathlib import Path

from fx.core.external_edit.types import ExternalEditCommit
from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.presentation.adapters.qt_external_edit_watch import ExternalEditWatch
from fx.core.external_edit.types import SYNC_PENDING_TIMEOUT_MS, SYNC_SAVED_TIMEOUT_MS


def test_find_existing_path_for_node_reuses_same_temp(tmp_path: Path) -> None:
    watcher = ExternalEditWatch()
    try:
        temp = tmp_path / "fx_open_report.docx"
        temp.write_bytes(b"v1")
        watcher.register("node-a", temp)

        found = watcher.find_existing_path_for_node("node-a")
        assert found is not None
        assert found.resolve() == temp.resolve()

        other = tmp_path / "fx_open_report2.docx"
        other.write_bytes(b"v2")
        watcher.register("node-a", other)
        found2 = watcher.find_existing_path_for_node("node-a")
        assert found2 is not None
        assert found2.resolve() == other.resolve()
    finally:
        watcher.shutdown()


def test_find_existing_clears_missing_file(tmp_path: Path) -> None:
    watcher = ExternalEditWatch()
    try:
        temp = tmp_path / "fx_xlsx_open_book.xlsx"
        temp.write_bytes(b"x")
        watcher.register("node-b", temp)
        temp.unlink()
        assert watcher.find_existing_path_for_node("node-b") is None
        assert watcher.find_existing_path_for_node("node-b") is None
    finally:
        watcher.shutdown()


def test_unregister_clears_node_index(tmp_path: Path) -> None:
    watcher = ExternalEditWatch()
    try:
        temp = tmp_path / "fx_docx_doc.docx"
        temp.write_bytes(b"d")
        watcher.register("node-c", temp)
        watcher.unregister_path(temp)
        assert watcher.find_existing_path_for_node("node-c") is None
    finally:
        watcher.shutdown()


def test_unacknowledged_change_is_notified_again(tmp_path: Path) -> None:
    """读失败不能把这次保存记成已同步，否则界面再也不会刷新。"""
    watcher = ExternalEditWatch(start_polling=False)
    try:
        temp = tmp_path / "fx_xlsx_open_book.xlsx"
        temp.write_bytes(b"v1")
        watcher.register("node-a", temp)
        temp.write_bytes(b"v1-edited")
        events: list[tuple[object, ...]] = []
        watcher.sync_pending.connect(lambda *args: events.append(args))

        watcher._poll_once()
        watcher._poll_once()
        assert len(events) == 1
        assert events[0][1] == "node-a"

        watcher.retry_path(temp, int(events[0][2]))
        watcher._poll_once()
        assert len(events) == 2

        watcher.acknowledge(temp, int(events[1][2]))
        watcher._poll_once()
        assert len(events) == 2
    finally:
        watcher.shutdown()


def test_service_retries_then_commits(tmp_path: Path, qtbot) -> None:  # noqa: ARG001
    watch = ExternalEditWatch(start_polling=False)
    reads = {"n": 0}

    def read(path: Path) -> bytes:
        reads["n"] += 1
        if reads["n"] == 1:
            raise FileNotFoundError(path)
        return path.read_bytes()

    service = ExternalEditService(watch=watch, read_bytes=read)
    written: list[tuple[str, bytes]] = []
    service.bind_writer(lambda node_id, data: written.append((node_id, data)))
    try:
        temp = tmp_path / "fx_docx_note.docx"
        temp.write_bytes(b"old")
        service.register("node-z", temp)
        temp.write_bytes(b"saved")

        with qtbot.waitSignal(service.status_message, timeout=2000):
            watch._poll_once()
        assert written == []
        assert reads["n"] == 1

        with qtbot.waitSignal(service.committed, timeout=2000) as blocker:
            watch._poll_once()
        commit = blocker.args[0]
        assert isinstance(commit, ExternalEditCommit)
        assert commit.node_id == "node-z"
        assert commit.generation == 1
        assert commit.data == b"saved"
        assert written == [("node-z", b"saved")]
        assert service.is_current("node-z", 1)
    finally:
        service.shutdown()


def test_open_registered_copy_reuses_and_registers(tmp_path: Path) -> None:
    service = ExternalEditService(watch=ExternalEditWatch(start_polling=False))
    launched: list[Path] = []

    def write_copy(_name: str, data: bytes, *, prefix: str) -> Path:
        path = tmp_path / f"{prefix}book.xlsx"
        path.write_bytes(data)
        return path

    try:
        first = service.open_registered_copy(
            "node-a",
            filename="book.xlsx",
            data=b"v1",
            prefix="fx_xlsx_open_",
            write_copy=write_copy,
            launch=launched.append,
        )
        second = service.open_registered_copy(
            "node-a",
            filename="book.xlsx",
            data=b"v2",
            prefix="fx_xlsx_open_",
            write_copy=write_copy,
            launch=launched.append,
        )
        assert first.outcome == "created"
        assert second.outcome == "refreshed"
        assert first.path == second.path
        assert first.path.read_bytes() == b"v2"
        assert launched == [first.path, first.path]
        assert service.find_existing_path_for_node("node-a") == first.path
    finally:
        service.shutdown()


def test_reopen_keeps_unsynced_bytes(tmp_path: Path) -> None:
    """外部刚保存、尚未同步时，再次打开不能用工作区旧字节盖掉临时文件。"""
    service = ExternalEditService(watch=ExternalEditWatch(start_polling=False))

    def write_copy(_name: str, data: bytes, *, prefix: str) -> Path:
        path = tmp_path / f"{prefix}book.docx"
        path.write_bytes(data)
        return path

    try:
        opened = service.open_registered_copy(
            "node-a",
            filename="结果.docx",
            data=b"v1",
            prefix="fx_open_",
            write_copy=write_copy,
            launch=lambda _path: None,
        )
        opened.path.write_bytes(b"user-saved")
        again = service.open_registered_copy(
            "node-a",
            filename="结果.docx",
            data=b"workspace-old",
            prefix="fx_open_",
            write_copy=write_copy,
            launch=lambda _path: None,
        )
        assert again.outcome == "focused"
        assert again.path.read_bytes() == b"user-saved"
        assert service.refresh_registered_copy("node-a", b"generated") == "pending"
        assert again.path.read_bytes() == b"user-saved"
    finally:
        service.shutdown()


def test_refresh_after_overwrite_is_not_a_user_save(tmp_path: Path) -> None:
    """程序写回临时副本后，监听不能把这次写入当成用户保存。"""
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(watch=watch, read_bytes=lambda path: path.read_bytes())
    written: list[bytes] = []
    service.bind_writer(lambda _node_id, data: written.append(data))

    def write_copy(_name: str, data: bytes, *, prefix: str) -> Path:
        path = tmp_path / f"{prefix}out.docx"
        path.write_bytes(data)
        return path

    try:
        service.open_registered_copy(
            "node-a",
            filename="结果.docx",
            data=b"first",
            prefix="fx_open_",
            write_copy=write_copy,
            launch=lambda _path: None,
        )
        assert service.refresh_registered_copy("node-a", b"second") == "refreshed"
        watch._poll_once()
        assert written == []
    finally:
        service.shutdown()


def test_external_copy_notice_names_locked_and_pending_files() -> None:
    from fx.core.external_edit.types import format_external_copy_notice

    text = format_external_copy_notice(["结果.docx"], ["附录.docx"])
    assert "「结果.docx」工作区已是新内容" in text
    assert "「附录.docx」外部还有未同步的修改" in text
    assert format_external_copy_notice([], []) == ""


def test_content_client_applies_only_its_commit(qtbot) -> None:  # noqa: ARG001
    from PySide6.QtCore import QObject

    from fx.ui.external_edit_client import ExternalEditClient

    service = ExternalEditService(watch=ExternalEditWatch(start_polling=False))
    seen: list[str] = []
    owner = QObject()
    ExternalEditClient(service, "node-a", lambda commit: seen.append(commit.node_id), owner)
    try:
        service.committed.emit(ExternalEditCommit("node-b", 1, b"b"))
        service.committed.emit(ExternalEditCommit("node-a", 2, b"a"))
        assert seen == ["node-a"]
    finally:
        service.shutdown()


def test_content_client_reloads_vfs_only_for_its_node(qtbot) -> None:  # noqa: ARG001
    from PySide6.QtCore import QObject

    from fx.ui.external_edit_client import ExternalEditClient
    from fx.ui.signals import AppSignals

    signals = AppSignals()
    seen: list[str] = []
    owner = QObject()
    service = ExternalEditService(watch=ExternalEditWatch(start_polling=False))
    ExternalEditClient(
        service,
        "node-a",
        lambda _commit: None,
        owner,
        signals=signals,
        reload_from_vfs=lambda: seen.append("a"),
    )
    try:
        signals.external_content_changed.emit("node-b")
        signals.external_content_changed.emit("node-a")
        assert seen == ["a"]
    finally:
        service.shutdown()


def test_unknown_prefix_is_rejected(tmp_path: Path) -> None:
    service = ExternalEditService(watch=ExternalEditWatch(start_polling=False))
    try:
        try:
            service.open_registered_copy(
                "node-a",
                filename="note.txt",
                data=b"x",
                prefix="not_allowed_",
                write_copy=lambda *_args, **_kwargs: tmp_path / "note.txt",
                launch=lambda _path: None,
            )
        except ValueError as exc:
            assert "not_allowed_" in str(exc)
        else:
            raise AssertionError("未知前缀应当拒绝打开")
    finally:
        service.shutdown()


def test_commit_generation_is_monotonic_per_node(tmp_path: Path, qtbot) -> None:
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(watch=watch, read_bytes=lambda path: path.read_bytes())
    service.bind_writer(lambda _node_id, _data: None)
    generations: list[int] = []
    service.committed.connect(lambda commit: generations.append(commit.generation))
    try:
        temp = tmp_path / "fx_xlsx_open_book.xlsx"
        temp.write_bytes(b"a")
        service.register("node-a", temp)
        temp.write_bytes(b"bb")
        with qtbot.waitSignal(service.committed, timeout=2000):
            watch._poll_once()
        temp.write_bytes(b"ccc")
        with qtbot.waitSignal(service.committed, timeout=2000):
            watch._poll_once()
        assert generations == [1, 2]
        assert service.is_current("node-a", 2)
        assert not service.is_current("node-a", 1)
    finally:
        service.shutdown()


def test_status_names_the_opened_file_and_stays_visible(tmp_path: Path, qtbot) -> None:
    """保存成功的提示要带上用户看到的文件名，并留够回到生成按钮的时间。"""
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(
        watch=watch,
        read_bytes=lambda path: path.read_bytes(),
    )
    service.bind_writer(lambda _node_id, _data: None)
    messages: list[tuple[str, int]] = []
    service.status_message.connect(lambda text, timeout: messages.append((text, timeout)))

    def write_copy(_name: str, data: bytes, *, prefix: str) -> Path:
        path = tmp_path / f"{prefix}tpl.docx"
        path.write_bytes(data)
        return path

    try:
        opened = service.open_registered_copy(
            "node-tpl",
            filename="合同模板.docx",
            data=b"old",
            prefix="fx_docx_",
            write_copy=write_copy,
            launch=lambda _path: None,
        )
        opened.path.write_bytes(b"saved")
        with qtbot.waitSignal(service.committed, timeout=2000):
            watch._poll_once()
    finally:
        service.shutdown()

    assert messages[-1] == (
        "「合同模板.docx」已保存到工作区。现在生成会使用这份内容。",
        SYNC_SAVED_TIMEOUT_MS,
    )
    assert SYNC_SAVED_TIMEOUT_MS >= 20_000
    assert SYNC_PENDING_TIMEOUT_MS >= 12_000


def test_copy_without_identity_is_not_treated_as_current_workspace(tmp_path: Path) -> None:
    """只登记了监听器、没有工作区身份时，不得当成当前打开的副本。"""
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(watch=watch, read_bytes=lambda path: path.read_bytes())
    try:
        service.bind_workspace("ws-a", 1)
        temp = tmp_path / "fx_open_legacy.docx"
        temp.write_bytes(b"legacy")
        watch.register("node-legacy", temp)
        assert service.copy_belongs_to_current_workspace("node-legacy") is False
    finally:
        service.shutdown()


def test_stale_external_copy_is_not_written_after_workspace_switch(tmp_path: Path, qtbot) -> None:  # noqa: ARG001
    """切库后，旧工作区登记的外部保存不得写入新工作区。"""
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(watch=watch, read_bytes=lambda path: path.read_bytes())
    written: list[tuple[str, bytes]] = []
    service.bind_writer(lambda node_id, data: written.append((node_id, data)))
    try:
        service.bind_workspace("ws-a", 1)
        temp = tmp_path / "fx_xlsx_open_book.xlsx"
        temp.write_bytes(b"from-a")
        service.register("node-a", temp)
        service.bind_workspace("ws-b", 2)
        temp.write_bytes(b"saved-after-switch")
        watch._poll_once()
        qtbot.wait(200)
        assert written == []
        assert service.find_existing_path_for_node("node-a") is None
    finally:
        service.shutdown()
