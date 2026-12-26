"""Tab、ActionProvider 与 Feature Presentation 眼里的宿主契约。

此前各处用 ``getattr(host, "某方法", None)`` + ``callable()`` 试探窗口能力：方法改名或
主窗口瘦身时，功能会在运行期静默失效，类型检查也看不出来。这里按职责把宿主能力声明成
Protocol，由壳层注入；MainWindow 无需继承，由 ``tests/test_host_shell_protocol.py``
校验它确实实现了全部成员。

Feature Presentation 只依赖本 Port，不导入 ``fx.ui`` 宿主实现。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QWidget

if TYPE_CHECKING:
    from fx.domain.dtos import NodeDTO
    from fx.features.document_ops.application.api import DocxIntegrityTaskResult
    from fx.presentation.adapters.qt_external_edit import ExternalEditService
    from fx.core.workspace.catalog import WorkspaceCatalog
    from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
    from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter

    SpreadsheetTab = Any
    VfsTreeModel = Any


class HostSignal(Protocol):
    """Qt Signal 的最小契约。Feature Presentation 只调用 ``emit``。"""

    def emit(self, *args: object) -> None:
        """投递一次信号。"""


class HostSignals(Protocol):
    """宿主信号总线。页签通过注入的 Host 取用，不导入壳层 ``AppSignals``。"""

    status_message: HostSignal
    external_content_changed: HostSignal
    generation_task_started: HostSignal
    generation_task_progress: HostSignal
    generation_task_finished: HostSignal
    generation_task_failed: HostSignal


class HostStatusBar(Protocol):
    """状态栏任务进度。实现仍由壳层提供。"""

    def show_info(self, msg: str, timeout: int = 5000) -> None:
        """临时提示。"""

    def start_task(
        self,
        task_id: str,
        title: str,
        total: int = 0,
        current: int = 0,
        status_text: str = "",
    ) -> None:
        """登记进行中任务。"""

    def update_task(
        self,
        task_id: str,
        *,
        current: int | None = None,
        total: int | None = None,
        status_text: str | None = None,
        state: str | None = None,
    ) -> None:
        """增量更新任务进度。"""

    def finish_task(
        self,
        task_id: str,
        status_text: str = "已完成",
        current: int | None = None,
        total: int | None = None,
    ) -> None:
        """标记任务完成。"""

    def fail_task(self, task_id: str, status_text: str) -> None:
        """标记任务失败。"""


class HostTaskCenter(Protocol):
    """任务中心记录查询。"""

    def get_record(self, task_id: str) -> object | None:
        """按任务 id 取记录；不存在时为 ``None``。"""


__all__ = [
    "DocxIntegrityHost",
    "ExternalEditHost",
    "HostShell",
    "HostSignal",
    "HostSignals",
    "HostStatusBar",
    "HostTaskCenter",
    "ImportHost",
    "StatusHost",
    "TabAreaHost",
    "TreeHost",
    "WorkspaceHost",
]


class StatusHost(Protocol):
    """状态提示与对话框父窗口。"""

    def widget(self) -> QWidget:
        """消息框、进度框的父窗口。"""

    @property
    def signals(self) -> HostSignals:
        """应用级信号总线。"""

    @property
    def status_bar(self) -> HostStatusBar:
        """状态栏。"""

    def task_status_bar(self) -> object:
        """需要 start/update/finish/fail 任务进度的调用方使用。"""


class WorkspaceHost(Protocol):
    """工作区与后台服务句柄。"""

    def workspace_catalog(self) -> WorkspaceCatalog | None:
        """当前工作区目录；未打开时为 None。"""

    @property
    def workspace_events(self) -> QtWorkspaceEventAdapter:
        """工作区变更总线。页签用它订阅文件内容变化，不要再各自连专用信号。"""

    @property
    def external_edits(self) -> ExternalEditService:
        """外部编辑器（系统默认应用）临时文件服务。"""

    @property
    def background_tasks(self) -> BackgroundTaskBoard:
        """互斥后台任务板。"""

    @property
    def generation_task_center(self) -> HostTaskCenter:
        """批量生成/校验任务记录聚合器。"""

class TreeHost(Protocol):
    """左侧目录树的增量更新与导航。"""

    def vfs_tree_model(self) -> VfsTreeModel | None:
        """树模型；未绑定工作区时为 None。"""

    def selected_tree_rows(self) -> list[QModelIndex]:
        """树中当前选中的行。"""

    def is_tree_node_expanded(self, node_id: str) -> bool:
        """某节点当前是否展开。"""

    def expand_tree_node_recursively(self, node_id: str) -> None:
        """展开该文件夹及其子层级。"""

    def collapse_tree_node_recursively(self, node_id: str) -> None:
        """折叠该文件夹及其子层级。"""

    def refresh_tree(self) -> None:
        """整树重建（仅在无法增量对齐时使用）。"""

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        """节点 ``extra`` 变更后刷新图标与文件夹浏览列表。"""

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        """VFS 新建子节点后的增量更新。"""

    def on_tree_import_finished(self, parent_id: str, result: NodeDTO | None) -> None:
        """本机文件/目录导入完成后的增量更新。"""

    def on_tree_node_deleted(
        self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]
    ) -> None:
        """VFS 删除子树后的增量更新（row/subtree 须在删除前算好）。"""

    def on_tree_node_moved(
        self,
        old_parent_id: str,
        new_parent_id: str,
        child_id: str,
        old_row: int,
        new_row: int,
        snapshot_old_parent_kids: list[str],
        snapshot_new_parent_kids_before: list[str],
    ) -> None:
        """跨目录移动后的增量更新。"""

    def on_tree_node_renamed(self, node_id: str) -> None:
        """VFS 重命名后刷新树项与已打开 Tab 标题。"""

    def apply_batch_created_nodes(self, node_ids: list[str]) -> None:
        """批量生成的新文件按父节点增量插入树。"""

    def resync_tree_folders_for_ids(self, folder_ids: Iterable[str]) -> None:
        """把若干父节点的子行列表与 VFS 对齐（不整树重建）。"""

    def open_tree_node(self, node_id: str) -> None:
        """在内容区打开节点（等价于双击树行）。"""

    def open_node_in_other_pane(self, node_id: str) -> None:
        """在内容区另一栏打开节点。同一节点已打开时移到另一栏，不复制视图。"""

    def reveal_tree_node(self, node_id: str, *, open_node: bool = True) -> None:
        """在树中定位节点，可选同时打开。"""


class ImportHost(Protocol):
    """本机文件导入入口。"""

    def folder_id_for_tree_external_drop(self, index: QModelIndex) -> str:
        """系统拖入时的目标文件夹 id。"""

    def run_external_paths_import(self, paths: Sequence[Path], target_parent_id: str) -> None:
        """把本机路径队列化导入。"""

    def run_local_import_jobs(
        self, jobs: list[tuple[Path, list[str] | None]], target_parent_id: str
    ) -> None:
        """带工作表选择的导入任务。"""

    def run_data_import(self) -> None:
        """打开「导入数据」对话框（csv/xlsx 数据文件专用流程）。"""


class ExternalEditHost(Protocol):
    """临时副本落盘与外部编辑登记。"""

    def open_node_with_system_default(
        self,
        node_id: str,
        *,
        data: bytes | None = None,
        filename: str | None = None,
        prefix: str = "fx_open_",
    ) -> Path | None:
        """用系统默认程序打开节点；失败时已提示用户并返回 None。"""

    def register_external_temp_open(self, node_id: str, path: Path) -> None:
        """登记「节点 -> 临时文件」，供外部保存回写复用。"""

    def unregister_external_temp_path(self, path: Path) -> None:
        """Tab 销毁时注销临时文件。"""

    def find_external_temp_path_for_node(self, node_id: str) -> Path | None:
        """查询节点当前的临时文件路径。"""

    def push_bytes_to_external_temp(self, node_id: str, data: bytes) -> bool:
        """把工作区最新字节推到仍打开的临时副本，避免外部程序看到旧内容。"""

    def refresh_external_temp(self, node_id: str, data: bytes) -> str:
        """
        工作区更新后刷新已登记副本。

        返回 ``absent`` / ``unchanged`` / ``refreshed`` / ``pending`` / ``locked``。
        ``pending`` 时保留外部未同步的修改，``locked`` 时外部窗口仍是旧内容。
        """

    def touch_external_temp_registration(self, node_id: str, path: Path) -> None:
        """外部副本被其他程序（如 Excel 求解）改写后，重新登记基线。"""


class DocxIntegrityHost(Protocol):
    """Word 校验任务在状态栏与任务中心的登记。"""

    def start_docx_integrity_task(self, *, folder_label: str, total: int) -> str:
        """登记任务，返回 task_id。"""

    def report_docx_integrity_progress(
        self, task_id: str, current: int, total: int, message: str
    ) -> None:
        """推进度。"""

    def complete_docx_integrity_task(self, task_id: str, result: DocxIntegrityTaskResult) -> None:
        """结束任务并写入逐文件结果。"""


class TabAreaHost(Protocol):
    """内容区 Tab 的跨页操作。"""

    def replace_spreadsheet_preview_sheet(
        self, old: SpreadsheetTab, sheet_name: str
    ) -> None:
        """用新 Tab 实例替换当前预览页并切到指定工作表。"""


class HostShell(
    StatusHost,
    WorkspaceHost,
    TreeHost,
    ImportHost,
    ExternalEditHost,
    DocxIntegrityHost,
    TabAreaHost,
    Protocol,
):
    """Tab / ActionProvider 眼里的「主窗口」。"""
