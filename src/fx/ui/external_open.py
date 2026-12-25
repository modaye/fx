"""用系统默认程序打开虚拟节点。

「同一节点重复打开时复用已登记的临时副本」是 :class:`~fx.presentation.adapters.qt_external_edit.ExternalEditService`
的职责，而读字节、状态栏提示与失败弹窗属于界面装配，因此这里把两者串起来：错误通过回调交回
调用方展示，本模块不依赖任何对话框类型。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.core.external_edit.types import RegisteredCopyOutcome
from fx.core.workspace.session import WorkspaceSession
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.system_open import open_local_default, write_temp_copy

__all__ = ["NodeSystemOpener", "NodeSystemOpenerDeps"]


@dataclass(frozen=True, slots=True)
class NodeSystemOpenerDeps:
    """打开节点需要的宿主能力。"""

    workspace: WorkspaceSession
    external_edits: ExternalEditService
    status_bar: AppStatusBar
    report_error: Callable[[str, Exception], None]


class NodeSystemOpener:
    """把 VFS 节点交给系统默认应用，并复用外部编辑登记。"""

    def __init__(self, deps: NodeSystemOpenerDeps) -> None:
        self._workspace = deps.workspace
        self._external_edits = deps.external_edits
        self._status_bar = deps.status_bar
        self._report_error = deps.report_error

    def open_node(
        self,
        node_id: str,
        *,
        data: bytes | None = None,
        filename: str | None = None,
        prefix: str = "fx_open_",
    ) -> Path | None:
        """
        用系统默认程序打开 VFS 节点。

        若该 ``node_id`` 已登记且临时文件仍存在，则复用同一路径。登记基线未变但工作区字节已更新时，
        先写回再打开；外部还有未同步修改或文件被锁住时不覆盖。没有登记时从 VFS（或传入的 ``data``）
        写出新临时文件、打开并登记监听。

        Args:
            node_id: 虚拟文件节点 id。
            data: 可选；新建临时文件时写入的字节，默认从 VFS 读取。
            filename: 可选；新建临时文件时的建议文件名。
            prefix: ``write_temp_copy`` 前缀（须属于监听器允许的前缀）。

        Returns:
            成功时返回打开的临时路径；失败时已通过 ``report_error`` 提示并返回 ``None``。
        """
        if self._workspace.catalog is None:
            return None
        vfs = self._workspace.require_vfs()
        node = vfs.get(node_id)
        if node is None or not node.is_file:
            return None
        try:
            name = filename or node.name
            payload = data if data is not None else vfs.read_file_bytes(node_id)
            opened = self._external_edits.open_registered_copy(
                node_id,
                filename=name,
                data=payload,
                prefix=prefix,
                write_copy=write_temp_copy,
                launch=open_local_default,
            )
        except Exception as exc:  # noqa: BLE001
            self._report_error("打开失败", exc)
            return None
        self._status_bar.show_info(*_open_status(name, opened.outcome))
        return opened.path


def _open_status(name: str, outcome: RegisteredCopyOutcome) -> tuple[str, int]:
    """按打开结果选择状态栏文案和停留时间。"""
    if outcome == "created":
        return f"已在系统默认应用中打开: {name}", 2500
    if outcome == "refreshed":
        return f"「{name}」已用工作区最新内容打开。", 8000
    if outcome == "stale_locked":
        return f"「{name}」工作区已是新内容，外部窗口仍是上一份。请关闭后再打开。", 12_000
    return f"该文件已在外部打开，已尝试聚焦: {name}", 3500
