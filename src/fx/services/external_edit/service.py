"""外部编辑服务：登记、打开、监听、读取、写入、确认、通知。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from PySide6.QtCore import QObject, Qt, Signal

from fx.services.external_edit.watch import ExternalEditWatch, is_allowed_temp_prefix, watch_key
from fx.services.office_live_copy import (
    is_open_in_external_app as _is_open_in_external_app,
    load_external_edit_bytes,
    snapshot_running_office_path_keys as _snapshot_running_office_path_keys,
)

# 成功提示要留到用户回到数据表点生成时还能看见；进行中的提示短一些，成功后会被盖掉。
SYNC_SAVED_TIMEOUT_MS = 20_000
SYNC_PENDING_TIMEOUT_MS = 12_000

RegisteredCopyOutcome = Literal["created", "focused", "refreshed", "stale_locked"]
"""打开临时副本的结果：新建、聚焦原文件、已换成工作区字节、文件被锁仍是旧内容。"""

RegisteredRefreshOutcome = Literal["absent", "unchanged", "refreshed", "pending", "locked"]
"""把工作区字节写回已登记副本的结果。``pending`` 表示外部修改还没同步，不能覆盖。"""

__all__ = [
    "ExternalEditCommit",
    "ExternalEditService",
    "RegisteredCopyOpen",
    "RegisteredCopyOutcome",
    "RegisteredRefreshOutcome",
    "SYNC_PENDING_TIMEOUT_MS",
    "SYNC_SAVED_TIMEOUT_MS",
    "format_external_copy_notice",
]


@dataclass(frozen=True, slots=True)
class RegisteredCopyOpen:
    """一次外部打开：临时路径，以及这次是新建、聚焦、刷新还是因锁定未能刷新。"""

    path: Path
    outcome: RegisteredCopyOutcome


def format_external_copy_notice(locked: list[str], pending: list[str]) -> str:
    """生成结束后，外部窗口没换成新内容时给用户的说明。没有这种情况则返回空串。"""
    parts: list[str] = []
    if locked:
        names = "、".join(f"「{name}」" for name in locked)
        parts.append(f"{names}工作区已是新内容，外部窗口仍是上一份。请关闭后再打开。")
    if pending:
        names = "、".join(f"「{name}」" for name in pending)
        parts.append(f"{names}外部还有未同步的修改，没有用生成结果覆盖外部窗口。")
    return "\n".join(parts)


@dataclass(frozen=True)
class ExternalEditCommit:
    """一次已经写入工作区的外部保存。

    ``generation`` 按节点单调递增。界面只采用当前这一代，旧的加载结果必须丢掉。
    ``data`` 就是写入工作区的字节，预览不必再读一遍文件。
    """

    node_id: str
    generation: int
    data: bytes


class ExternalEditService(QObject):
    """
    外部程序保存后的同步闭环。

    发现变更、读取、重试、写入、确认都在这里完成。界面只订阅 :attr:`committed`。
    读取失败不会把这次保存记成已处理。
    """

    committed = Signal(object)
    """:class:`ExternalEditCommit`。字节已经写入工作区。"""

    status_message = Signal(str, int)
    """``message, timeout_ms``。供状态栏显示，不参与同步是否成功的判断。"""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        watch: ExternalEditWatch | None = None,
        read_bytes: Callable[[Path], bytes | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._watch = watch if watch is not None else ExternalEditWatch(self)
        self._read_bytes = read_bytes or load_external_edit_bytes
        self._write_file_bytes: Callable[[str, bytes], None] | None = None
        self._commit_generation: dict[str, int] = {}
        self._display_names: dict[str, str] = {}
        self._watch.sync_pending.connect(self._on_sync_pending, Qt.ConnectionType.QueuedConnection)

    def bind_writer(self, writer: Callable[[str, bytes], None]) -> None:
        """注入工作区写入。切换工作区后重新绑定。"""
        self._write_file_bytes = writer

    def current_generation(self, node_id: str) -> int:
        """该节点已经提交过的最新代次。还没有外部保存时为 0。"""
        return self._commit_generation.get(node_id, 0)

    def is_current(self, node_id: str, generation: int) -> bool:
        """界面加载完成时用来判断这一代是不是仍然有效。"""
        return generation > 0 and self._commit_generation.get(node_id) == generation

    def find_existing_path_for_node(self, node_id: str) -> Path | None:
        return self._watch.find_existing_path_for_node(node_id)

    def register(self, node_id: str, path: Path | str) -> None:
        """登记已有临时文件，并把它当前的修改时间当作程序自己的写入。"""
        self._watch.register(node_id, path)

    def unregister_path(self, path: Path | str) -> None:
        self._watch.unregister_path(path)

    def open_registered_copy(
        self,
        node_id: str,
        *,
        filename: str,
        data: bytes,
        prefix: str,
        write_copy: Callable[..., Path],
        launch: Callable[[Path], None],
    ) -> RegisteredCopyOpen:
        """
        用系统默认程序打开节点，并保证临时文件已被监听。

        已有临时文件时仍用同一路径。登记基线未变、内容却和 ``data`` 不同时，先写回再打开。
        外部修改还没同步，或文件被锁住时，不覆盖磁盘上的那一份。
        """
        if not is_allowed_temp_prefix(prefix):
            msg = f"临时文件前缀不在监听范围内: {prefix}"
            raise ValueError(msg)
        self._remember_display_name(node_id, filename)
        existing = self.find_existing_path_for_node(node_id)
        if existing is None:
            return self._create_registered_copy(node_id, filename, data, prefix, write_copy, launch)
        outcome = self.refresh_registered_copy(node_id, data)
        if outcome == "absent":
            return self._create_registered_copy(node_id, filename, data, prefix, write_copy, launch)
        path = self.find_existing_path_for_node(node_id) or existing
        launch(path)
        return RegisteredCopyOpen(path, _open_outcome(outcome))

    def refresh_registered_copy(self, node_id: str, data: bytes) -> RegisteredRefreshOutcome:
        """
        工作区字节新于已登记副本时写回，并刷新监听基线。

        副本不存在返回 ``absent``。外部修改尚未同步时返回 ``pending``，不覆盖用户刚保存的内容。
        文件被占用时返回 ``locked``。内容已经一致时返回 ``unchanged``。
        """
        path = self.find_existing_path_for_node(node_id)
        if path is None:
            return "absent"
        if self._watch.has_unsynced_change(path):
            if not path.is_file():
                return "absent"
            return "pending"
        try:
            current = path.read_bytes()
        except OSError:
            current = None
        if current == data:
            return "unchanged"
        if self._watch.has_unsynced_change(path):
            return "pending"
        if not self.replace_registered_bytes(node_id, data):
            return "locked"
        return "refreshed"

    def _create_registered_copy(
        self,
        node_id: str,
        filename: str,
        data: bytes,
        prefix: str,
        write_copy: Callable[..., Path],
        launch: Callable[[Path], None],
    ) -> RegisteredCopyOpen:
        """写出新的临时文件、启动外部程序并登记。启动失败时删掉刚写出的文件。"""
        path = write_copy(filename, data, prefix=prefix)
        try:
            launch(path)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self.register(node_id, path)
        return RegisteredCopyOpen(path, "created")

    def replace_registered_bytes(self, node_id: str, data: bytes) -> bool:
        """
        把程序自己产生的字节写回已打开的临时文件，并刷新监听基线。

        文件被外部程序锁住时返回 ``False``。成功后不会被当成用户的一次保存。
        """
        path = self.find_existing_path_for_node(node_id)
        if path is None:
            return False
        try:
            path.write_bytes(data)
        except OSError:
            return False
        self.register(node_id, path)
        return True

    def shutdown(self) -> None:
        self._watch.shutdown()

    def open_copies_in_use(self) -> list[str]:
        """
        退出前检查：仍在外部程序中打开、或有未同步修改的副本显示名列表。

        判定依据：
        - 临时文件仍存在且被占用（Word/Excel 打开时会持有文件锁）→ 外部窗口未关闭；
        - 或该文件存在尚未写入工作区的修改 → 现在退出会丢失这次编辑。

        Office 是否打开按具体文件路径判断。同一个 Excel 里开着另一个工作簿，
        不会把其余已经关掉的副本算进去。

        外部窗口已关但还有未入库改动时，先尝试同步一次，避免「已经关掉 Word
        却仍被未同步标记拦住」的误报（例如打开时改了时间戳、关闭后才轮到写入）。

        返回去重后的显示名（用户看到的文件名），空列表表示可以安全退出。
        """
        running_keys = _snapshot_running_office_path_keys()
        self._flush_closed_unsynced(running_keys)
        labels: list[str] = []
        for node_id, path in self._watch.registered_entries():
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            still_open = _is_open_in_external_app(
                path,
                settle_retries=2,
                running_keys=running_keys,
            )
            pending = self._watch.has_unsynced_change(path)
            if not still_open and not pending:
                continue
            label = self._display_names.get(node_id) or path.name
            if label not in labels:
                labels.append(label)
        return labels

    def _flush_closed_unsynced(self, running_keys: set[str] | None = None) -> None:
        """对已关闭但仍标为未同步的副本做一次即时入库。"""
        for node_id, path in self._watch.registered_entries():
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            if _is_open_in_external_app(path, settle_retries=1, running_keys=running_keys):
                continue
            if not self._watch.has_unsynced_change(path):
                continue
            self._sync_closed_copy_now(node_id, path)

    def _sync_closed_copy_now(self, node_id: str, path: Path) -> None:
        """外部已关时同步读入并写入工作区，成功则确认监听基线。"""
        writer = self._write_file_bytes
        if writer is None:
            return
        try:
            before = path.stat()
        except OSError:
            return
        signature = (before.st_mtime_ns, before.st_size)
        try:
            data = self._read_bytes(path)
        except OSError:
            return
        if data is None:
            return
        try:
            after = path.stat()
        except OSError:
            return
        if (after.st_mtime_ns, after.st_size) != signature:
            return
        generation = self._watch.mark_inflight(path, signature)
        if generation is None:
            return
        try:
            writer(node_id, data)
        except Exception:  # noqa: BLE001
            self._watch.retry_path(path, generation)
            return
        if not self._watch.acknowledge(path, generation):
            return
        commit_generation = self._commit_generation.get(node_id, 0) + 1
        self._commit_generation[node_id] = commit_generation
        self.committed.emit(ExternalEditCommit(node_id, commit_generation, data))

    @staticmethod
    def _watch_key_of(path: Path) -> str:
        """与监听器一致的路径键，用于比对未同步集合。"""
        try:
            return watch_key(path)
        except Exception:  # noqa: BLE001
            return str(path)

    def _on_sync_pending(self, path_str: str, node_id: str, generation: int) -> None:
        path = Path(path_str)
        try:
            before = path.stat()
        except OSError:
            self._retry(path, generation, self._pending_message(node_id, path))
            return
        signature = (before.st_mtime_ns, before.st_size)
        try:
            data = self._read_bytes(path)
        except OSError:
            self._retry(path, generation, self._pending_message(node_id, path))
            return
        if data is None:
            self._retry(path, generation, self._pending_message(node_id, path))
            return
        try:
            after = path.stat()
        except OSError:
            self._retry(path, generation, self._pending_message(node_id, path))
            return
        if (after.st_mtime_ns, after.st_size) != signature:
            self._retry(path, generation, self._pending_message(node_id, path))
            return
        writer = self._write_file_bytes
        if writer is None:
            label = self._file_label(node_id, path)
            self._retry(path, generation, f"「{label}」已在外部保存，工作区未打开，稍后再同步。")
            return
        try:
            writer(node_id, data)
        except Exception:  # noqa: BLE001
            label = self._file_label(node_id, path)
            self._retry(path, generation, f"「{label}」同步到工作区失败，将继续重试。")
            return
        if not self._watch.acknowledge(path, generation):
            return
        commit_generation = self._commit_generation.get(node_id, 0) + 1
        self._commit_generation[node_id] = commit_generation
        self.committed.emit(ExternalEditCommit(node_id, commit_generation, data))
        label = self._file_label(node_id, path)
        self.status_message.emit(
            f"「{label}」已保存到工作区。现在生成会使用这份内容。",
            SYNC_SAVED_TIMEOUT_MS,
        )

    def _remember_display_name(self, node_id: str, filename: str) -> None:
        """记下用户看到的文件名。临时路径只有随机前缀，不能拿来做提示。"""
        name = Path(filename).name.strip()
        if name:
            self._display_names[node_id] = name

    def _file_label(self, node_id: str, path: Path) -> str:
        """状态栏用的文件名：优先打开时的显示名，否则退回临时文件名。"""
        return self._display_names.get(node_id) or path.name

    def _pending_message(self, node_id: str, path: Path) -> str:
        """保存已发生、字节还没进工作区时的说明。"""
        label = self._file_label(node_id, path)
        return f"正在同步「{label}」。完成前生成仍会使用上一份。"

    def _retry(self, path: Path, generation: int, message: str) -> None:
        self._watch.retry_path(path, generation)
        self.status_message.emit(message, SYNC_PENDING_TIMEOUT_MS)


def _open_outcome(refresh: RegisteredRefreshOutcome) -> RegisteredCopyOutcome:
    """把写回结果收成打开结果。未能写回且不是锁定时，仍然聚焦现有文件。"""
    if refresh == "refreshed":
        return "refreshed"
    if refresh == "locked":
        return "stale_locked"
    return "focused"
