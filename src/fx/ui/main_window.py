"""主窗口装配层：菜单、工具栏、工作空间与左右两个区域控制器的组装。

左侧树交互在 :mod:`fx.ui.tree_area`，右侧多 Tab 文档区在 :mod:`fx.ui.document_area`，
设置对话框在 :mod:`fx.ui.settings_actions`；本文件保留 :class:`HostShell` 契约所需的面貌。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QLibraryInfo,
    QModelIndex,
    Qt,
    QTranslator,
)
from PySide6.QtGui import QCloseEvent
from loguru import logger
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QWidget,
)

from fx.constants import DEFAULT_WORKSPACE_DISPLAY_NAME
from fx.domain.dtos import NodeDTO
from fx.license_gate import EXPIRY_WARNING_DAYS, license_summary
from fx.paths import get_app_data_dir
from fx.presentation.adapters.qt_settings import user_settings
from fx.ui.signals import AppSignals
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.core.events.workspace_types import (
    NodeMetaChanged,
    Origin,
    Topic,
    origin,
)
from fx.presentation.adapters.qt_workspace_events import QtWorkspaceEventAdapter
from fx.core.workspace.context import WorkspaceState
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession
from fx.ui.actions.registry import build_default_action_registry
from fx.features.certificates.presentation.info_extract_ui import (
    CertInfoExtractController,
    run_cert_info_extract_for_local_folder,
)
from fx.features.certificates.presentation.scan_ui import CertScanController, run_cert_scan_for_local_folder
from fx.core.external_edit.types import ExternalEditCommit
from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
from fx.ui.dialogs.cert_profile_settings_dialog import load_cert_extract_rules
from fx.ui.dialogs.cert_rule_settings_dialog import load_cert_rules
from fx.ui.dialogs.local_document_ops_dialog import show_local_document_ops_dialog
from fx.ui.dialogs.license_activation_dialog import ensure_license_for_startup
from fx.ui.document_actions.common import install_document_export_tasks
from fx.ui.document_area import DocumentAreaController
from fx.ui.document_area_deps import DocumentAreaDeps
from fx.ui.local_import_controller import LocalImportController
from fx.ui.main_window_chrome import ChromeDeps, MainWindowChrome
from fx.ui.docx_integrity_ui import run_word_integrity_for_folder
from fx.ui.components.status_bar import AppStatusBar
from fx.features.document_ops.application.api import DocxIntegrityTaskResult
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.workers.local_document_ops_worker import LocalDocumentOpKind
from fx.ui.file_icon_registry import FileIconRegistry, build_default_file_icon_registry
from fx.ui.settings_actions import SettingsActions
from fx.ui.docx_integrity_progress import DocxIntegrityProgress
from fx.ui.external_open import NodeSystemOpener, NodeSystemOpenerDeps
from fx.ui.tabs import SpecialTabRegistry, SpreadsheetTab, build_default_special_tab_registry
from fx.ui.theme import apply_light_stylesheet, suppress_selection_accent
from fx.ui.tree_area import TreeAreaController, TreeAreaDeps
from fx.ui.tree_model import VfsTreeModel
from fx.ui.user_preferences import (
    format_main_window_title,
    read_navigation_subtitle,
    read_system_title,
)
from fx.ui.workspace_actions import WorkspaceActions


class MainWindow(QMainWindow):
    """应用壳：左树右文档，工作空间与注册表协调。"""

    def bring_to_front(self) -> None:
        """将主窗口恢复并置于前台（供单实例次进程激活请求调用）。"""
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        app = QApplication.instance()
        if app is not None:
            app.alert(self, 0)

    def __init__(self, app_paths: AppPaths, initial_workspace_id: str) -> None:
        super().__init__()
        self.resize(1200, 700)
        registry = WorkspaceRegistryService(app_paths)
        self._workspace = WorkspaceSession(registry)
        self._workspace_events = QtWorkspaceEventAdapter(self)
        """工作区变更总线。页签订阅它，而不是各自连专用信号。"""
        self._action_registry = build_default_action_registry()
        self._file_icons = build_default_file_icon_registry()
        self._special_tabs: SpecialTabRegistry = build_default_special_tab_registry()
        self._workspace_actions = WorkspaceActions(
            parent=self,
            app_paths=app_paths,
            registry=registry,
            session=self._workspace,
            open_workspace=self._open_workspace,
            notify=self._on_app_status_message,
            on_settings_restored=self._refresh_after_imported_settings,
            task_board=None,
        )

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.setCentralWidget(self._splitter)

        self._status_bar = AppStatusBar(self)
        self.setStatusBar(self._status_bar)
        self._signals = AppSignals(self)
        self._generation_task_center = GenerationTaskCenter(self, vfs_provider=self._workspace.vfs)
        self._docx_progress = DocxIntegrityProgress(
            status_bar=self._status_bar,
            signals=self._signals,
            task_center=self._generation_task_center,
        )
        self.background_tasks = BackgroundTaskBoard()
        self.background_tasks.bind_workspace_context(lambda: self._workspace.context)
        self.background_tasks.bind_workspace_session(self._workspace)
        self._workspace_actions.bind_task_board(self.background_tasks)
        self._cert_scan = CertScanController(
            status_bar=self._status_bar,
            signals=self._signals,
            task_center=self._generation_task_center,
            run_rules_provider=load_cert_rules,
            refresh_host=self,
            task_board=self.background_tasks,
        )
        self._cert_info_extract = CertInfoExtractController(
            status_bar=self._status_bar,
            signals=self._signals,
            task_center=self._generation_task_center,
            run_rules_provider=load_cert_extract_rules,
            refresh_host=self,
            task_board=self.background_tasks,
        )
        install_document_export_tasks(self.background_tasks)
        self._imports = LocalImportController(self, self.background_tasks)
        self._connect_app_signals()

        self._external_edits = ExternalEditService(self)
        self.external_edits = self._external_edits
        self._external_edits.bind_writer(self._write_external_edit)
        self._external_edits.committed.connect(self._on_external_edit_committed)
        self._external_edits.status_message.connect(self._status_bar.show_info)
        self._node_opener = NodeSystemOpener(
            NodeSystemOpenerDeps(
                workspace=self._workspace,
                external_edits=self._external_edits,
                status_bar=self._status_bar,
                report_error=lambda title, exc: QMessageBox.warning(self, title, str(exc)),
            )
        )

        self._docs = DocumentAreaController(
            DocumentAreaDeps(
                host=self,
                workspace=self._workspace,
                status_bar=self._status_bar,
                signals=self._signals,
                file_icons=self._file_icons,
                action_registry=self._action_registry,
                special_tabs=self._special_tabs,
                task_center=self._generation_task_center,
            )
        )

        # 先建左树：父控件是分割条，故它固定位于内容区 Tab 之左。
        self._tree_area = TreeAreaController(
            TreeAreaDeps(
                host=self,
                workspace=self._workspace,
                status_bar=self._status_bar,
                file_icons=self._file_icons,
                action_registry=self._action_registry,
                document_area=self._docs,
            ),
            self._splitter,
        )
        self._splitter.addWidget(self._docs.content_widget)

        self._settings = SettingsActions(self)
        self._chrome = MainWindowChrome(
            ChromeDeps(
                window=self,
                imports=self._imports,
                workspace_actions=self._workspace_actions,
                settings=self._settings,
                document_area=self._docs,
                refresh_tree=self.refresh_tree,
                show_about=self._on_about,
                open_navigation_tab=self._open_navigation_panel_tab,
            )
        )

        self._chrome.build_menus()
        self._chrome.build_toolbar()
        self._open_workspace(initial_workspace_id)
        self._restore_layout_state()

    @property
    def file_icon_registry(self) -> FileIconRegistry:
        """可在运行期继续 ``register_extension`` / ``register_mime`` 扩展树图标。"""
        return self._file_icons

    @property
    def workspace(self) -> WorkspaceSession:
        """当前工作空间会话：``catalog`` / ``vfs`` / ``workspace_id`` 的唯一入口。"""
        return self._workspace

    @property
    def status_bar(self) -> AppStatusBar:
        """状态栏：``show_info``、任务进度 API、工作空间路径展示。"""
        return self._status_bar

    @property
    def special_tab_registry(self) -> SpecialTabRegistry:
        """运行期可 ``register`` 更多 :class:`~fx.ui.tabs.SpecialTabProvider`。"""
        return self._special_tabs

    @property
    def document_area(self) -> DocumentAreaController:
        """右侧内容区：全部文档 Tab 的打开、聚焦与关闭都由它管理。"""
        return self._docs

    @property
    def tree_area(self) -> TreeAreaController:
        """左侧目录树：视图、模型、单击防抖与右键菜单都由它管理。"""
        return self._tree_area

    @property
    def signals(self) -> AppSignals:
        """应用级信号总线（导航面板、上下文菜单等与主窗口解耦）。"""
        return self._signals

    @property
    def generation_task_center(self) -> GenerationTaskCenter:
        """批量生成 / Word 校验任务记录聚合器。"""
        return self._generation_task_center

    def _connect_app_signals(self) -> None:
        self._signals.status_message.connect(self._on_app_status_message)
        self._signals.refresh_tree_requested.connect(self.refresh_tree)
        self._signals.import_files_requested.connect(self._imports.import_files)
        self._signals.import_folder_requested.connect(self._imports.import_folder)
        self._signals.import_data_requested.connect(self._imports.import_data_files)
        self._signals.import_workspace_backup_requested.connect(self._workspace_actions.import_backup)
        self._signals.export_workspace_backup_requested.connect(self._workspace_actions.export_backup)
        self._signals.word_integrity_requested.connect(self._on_word_integrity_from_navigation)
        self._signals.word_to_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.WORD_TO_PDF)
        )
        self._signals.word_to_double_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.WORD_TO_DOUBLE_PDF)
        )
        # 旧导航项「Excel 转双层 PDF」并入同一对话框
        self._signals.excel_to_double_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.WORD_TO_DOUBLE_PDF)
        )
        self._signals.merge_docx_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.MERGE_DOCX)
        )
        self._signals.merge_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.MERGE_PDF)
        )
        self._signals.cert_scan_local_requested.connect(
            lambda: run_cert_scan_for_local_folder(self)
        )
        self._signals.cert_info_local_requested.connect(
            lambda: run_cert_info_extract_for_local_folder(self)
        )
        c = self._generation_task_center
        self._signals.generation_task_started.connect(c.on_task_started)
        self._signals.generation_task_progress.connect(c.on_task_progress)
        self._signals.generation_task_finished.connect(c.on_task_finished)
        self._signals.generation_task_failed.connect(c.on_task_failed)
        self._signals.generation_task_finished.connect(self._on_generation_task_finished_navigate)
        self._signals.generation_task_failed.connect(self._on_generation_task_failed_navigate)
        self._status_bar.task_cancel_requested.connect(self._on_task_cancel_requested)
        # 旧信号仍被个别页签直接连接，保留它，但统一转成总线事件。
        # 订阅方按 (节点, 代次) 去重，因此不会与 VFS 发布的那一次重复刷新。
        self._signals.external_content_changed.connect(self._on_legacy_content_changed)

    def _on_legacy_content_changed(self, node_id: str) -> None:
        """
        把旧的 ``external_content_changed`` 桥接进总线。

        正常路径下 VFS 已经推进过代次，这里沿用当前代次，订阅方按代次去重后不会重复刷新。
        若代次仍是 0，说明这次改动来自没有接总线的写入方（例如工作线程的临时 catalog），
        此时补推进一代，否则订阅方会把它当成“没有变化”丢掉。
        """
        versions = self._workspace.versions
        if versions is None:
            self._workspace_events.publish_content(node_id, 1, Origin.USER)
            return
        generation = versions.current(node_id)
        if generation == 0:
            generation = versions.bump(node_id)
        self._workspace_events.publish_content(node_id, generation, Origin.USER)

    def _on_task_cancel_requested(self, task_id: str) -> None:
        """状态栏「取消」。已登记的任务自己停止；其余交给批量生成等订阅方。"""
        if self.background_tasks.cancel(task_id):
            return
        self._signals.cancel_generation_task.emit(task_id)

    def widget(self) -> QWidget:
        """导入对话框的父窗口。"""
        return self

    def workspace_catalog(self) -> WorkspaceCatalog | None:
        """当前打开的工作区目录。未打开时为 None。"""
        return self._workspace.catalog

    @property
    def workspace_events(self) -> QtWorkspaceEventAdapter:
        """工作区变更总线。订阅文件内容变化统一走它。"""
        return self._workspace_events

    def workspace_root(self) -> Path | None:
        """当前工作区的磁盘根目录；未打开时为 ``None``（供后台线程重建会话）。"""
        catalog = self._workspace.catalog
        return catalog.workspace_root if catalog is not None else None

    @property
    def cert_scan_controller(self) -> CertScanController:
        """证件有效期扫描控制器（右键菜单等入口使用）。"""
        return self._cert_scan

    @property
    def cert_info_extract_controller(self) -> CertInfoExtractController:
        """证件信息提取控制器（右键菜单等入口使用）。"""
        return self._cert_info_extract

    def vfs_tree_model(self) -> VfsTreeModel | None:
        return self._tree_area.model

    def selected_tree_rows(self) -> list[QModelIndex]:
        return self._tree_area.selected_rows()

    def task_status_bar(self) -> AppStatusBar:
        return self._status_bar

    def _on_app_status_message(self, message: str, timeout_ms: int) -> None:
        if timeout_ms <= 0:
            self._status_bar.showMessage(message)
        else:
            self._status_bar.show_info(message, timeout_ms)

    def folder_id_for_tree_external_drop(self, index: QModelIndex) -> str:
        """供 :class:`~fx.ui.vfs_drop_tree_view.VfsDropTreeView` 解析系统拖入时的目标文件夹 id。"""
        return self._tree_area.folder_id_for_external_drop(index)

    def run_external_paths_import(self, paths: Sequence[Path], target_parent_id: str) -> None:
        """将本机路径列表（文件与/或目录）按与菜单「导入文件」相同规则加入后台导入队列。"""
        self._imports.import_external_paths(paths, target_parent_id)

    def run_local_import_jobs(
        self,
        jobs: list[tuple[Path, list[str] | None]],
        target_parent_id: str,
    ) -> None:
        """后台导入。右键菜单仍调用窗口上的这个入口，具体队列在导入控制器里。"""
        self._imports.run_jobs(jobs, target_parent_id)

    def run_data_import(self) -> None:
        """右键「导入数据…」：打开数据导入对话框。"""
        self._imports.import_data_files()

    def _on_word_integrity_from_navigation(self) -> None:
        """导航面板：对当前导入目标文件夹（或根）子树执行 Word 校验。"""
        if self._workspace.catalog is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        folder_id = self._imports.target_folder_id()
        run_word_integrity_for_folder(self, self._workspace.require_vfs(), folder_id)

    def _open_local_document_ops_dialog(self, kind: LocalDocumentOpKind) -> None:
        """导航面板：打开本机 Word / PDF 转换或合并对话框（不依赖工作空间）。"""
        show_local_document_ops_dialog(kind, parent=self)

    # -- workspace --
    def _workspace_display_name(self) -> str:
        """注册表中的工作空间显示名（用于默认导出文件名等）。"""
        summary = self._workspace.summary()
        if summary is not None and summary.name.strip():
            return summary.name.strip()
        return "工作空间"

    def _workspace_switch_blocked(self) -> bool:
        """仍有任务在写当前工作区时，不能切库或删库。"""
        self.background_tasks.snapshot()
        context = self._workspace.context
        running = self.background_tasks.shutdown.blocking_tasks(context)
        if not running:
            return False
        names = "、".join(task.name for task in running)
        QMessageBox.information(
            self,
            "请稍候",
            f"以下任务尚未结束，请等待完成或取消后再切换工作空间：{names}",
        )
        return True

    def _open_workspace(self, workspace_id: str) -> None:
        if self._workspace.workspace_id == workspace_id and self._workspace.catalog is not None:
            return
        if self._workspace_switch_blocked():
            return
        if not self._confirm_external_copies_closed():
            return
        self._workspace.begin_quiesce()
        if not self._docs.reset():
            self._workspace.abort_quiesce()
            return
        if self._workspace.state is not WorkspaceState.CLOSED:
            self._workspace.close()
        catalog = self._workspace.open(workspace_id)
        catalog.events = self._workspace_events
        self._external_edits.bind_workspace(workspace_id, self._workspace.generation)
        self._external_edits.drop_stale_registrations()
        self._workspace_events.clear()
        self._tree_area.bind_workspace(catalog.vfs())
        self._bind_task_history(catalog)
        display = self._workspace_display_name()
        self.apply_main_window_title(workspace_display=display)
        self._tree_area.set_header_caption(display)
        self._status_bar.set_workspace_path(str(catalog.workspace_root.resolve()))
        self._status_bar.show_info(f"已加载工作空间「{display}」", 4000)

    def _bind_task_history(self, catalog: WorkspaceCatalog) -> None:
        """把任务中心切到该工作空间的历史记录库（随工作区走，跨会话保留）。"""
        try:
            repository = catalog.task_record_repository()
        except Exception:  # noqa: BLE001
            logger.warning("任务历史仓库初始化失败，本次仅在会话内保留任务记录", exc_info=True)
            self._generation_task_center.attach_repository(None)
            return
        self._generation_task_center.attach_repository(repository)

    def start_docx_integrity_task(self, *, folder_label: str, total: int) -> str:
        """登记 Word 文件校验任务（状态栏 + 任务中心）。"""
        return self._docx_progress.start(folder_label=folder_label, total=total)

    def report_docx_integrity_progress(
        self,
        task_id: str,
        current: int,
        total: int,
        message: str,
    ) -> None:
        """更新校验进度（当前文件路径显示在状态栏与任务记录中）。"""
        self._docx_progress.report(task_id, current, total, message)

    def complete_docx_integrity_task(self, task_id: str, result: DocxIntegrityTaskResult) -> None:
        """校验结束：写入任务中心逐文件结果并触发打开任务中心 Tab。"""
        self._docx_progress.complete(task_id, result)

    # -- 左侧树：以下仅为 TreeHost 契约的委托，交互实现见 :mod:`fx.ui.tree_area` --

    def refresh_tree(self) -> None:
        """显式全量重建树（F5 / 菜单「刷新树」）；日常增删改请用 ``on_tree_node_*`` / ``resync_tree_*``。"""
        self._tree_area.refresh()

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        """节点 ``extra`` 等影响图标的数据变更后，刷新目录树与已打开的文件夹浏览 Tab。"""
        self._tree_area.notify_file_decoration_refresh(node_id)
        self._workspace_events.publish(NodeMetaChanged(node_id, frozenset(), Origin.USER))

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        """VFS 已新建子节点后的增量更新。"""
        self._tree_area.on_node_created(parent_id, child_id)

    def on_tree_import_finished(self, parent_id: str, result: NodeDTO | None) -> None:
        """导入本地文件/目录完成后更新树（单个文件因「跳过」策略未写入时 ``result`` 为 ``None``）。"""
        catalog = self._workspace.catalog
        if catalog is not None:
            catalog.expire_cached_nodes()
        self._tree_area.on_import_finished(parent_id, result)

    def apply_batch_created_nodes(self, node_ids: list[str]) -> None:
        """批量生成的新文件按各自父节点增量插入树，避免整树重建。"""
        catalog = self._workspace.catalog
        if catalog is not None:
            catalog.expire_cached_nodes()
        self._tree_area.apply_batch_created_nodes(node_ids)

    def resync_tree_folders_for_ids(self, folder_ids: Iterable[str]) -> None:
        """把若干父节点的子行列表与 VFS 对齐（不整树 reset）。"""
        self._tree_area.resync_folders(folder_ids)

    def on_tree_node_deleted(
        self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]
    ) -> None:
        """VFS 已删除子树后的增量更新（须在删除**前**计算 row 与 subtree_ids）。"""
        self._tree_area.on_node_deleted(parent_id, child_id, row, subtree_ids)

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
        """VFS 已完成跨目录移动后的增量更新（与拖放使用相同模型通知路径）。"""
        self._tree_area.on_node_moved(
            old_parent_id,
            new_parent_id,
            child_id,
            old_row,
            new_row,
            snapshot_old_parent_kids,
            snapshot_new_parent_kids_before,
        )

    def on_tree_node_renamed(self, node_id: str) -> None:
        """VFS 重命名后刷新树项与已打开 Tab 标题。"""
        self._tree_area.on_node_renamed(node_id)

    def is_tree_node_expanded(self, node_id: str) -> bool:
        """当前树中某节点是否处于展开状态。"""
        return self._tree_area.is_node_expanded(node_id)

    def expand_tree_node_recursively(self, node_id: str) -> None:
        """展开某文件夹及其子层级。"""
        self._tree_area.expand_recursively(node_id)

    def collapse_tree_node_recursively(self, node_id: str) -> None:
        """折叠某文件夹及其子层级。"""
        self._tree_area.collapse_recursively(node_id)

    # -- 标题、导航面板与已打开数据表的批量刷新 --
    def _refresh_after_imported_settings(self) -> None:
        """工作空间备份里的应用设置写回之后，让已经打开的界面跟上。"""
        from fx.ui.user_preferences import apply_ocr_engine_preferences

        user_settings().sync()
        apply_ocr_engine_preferences()
        self.apply_main_window_title()
        self.refresh_navigation_panel_actions()
        self.refresh_all_spreadsheet_validity_highlights()
        self.refresh_all_spreadsheet_goal_seek_ui()
        self.refresh_all_spreadsheet_generation_ui()

    def apply_main_window_title(self, *, workspace_display: str | None = None) -> None:
        """按当前系统名称与工作空间名刷新主窗口标题与导航面板。"""
        if workspace_display is None and self._workspace.catalog is not None:
            workspace_display = self._workspace_display_name()
        title = read_system_title()
        subtitle = read_navigation_subtitle()
        self.setWindowTitle(format_main_window_title(system_title=title, workspace_display=workspace_display))
        self._docs.apply_navigation_panel_titles(title, subtitle)

    def refresh_navigation_panel_actions(self) -> None:
        """导航面板设置保存后重建快捷卡片。"""
        self._docs.rebuild_navigation_panel_actions()

    def refresh_all_spreadsheet_validity_highlights(self) -> None:
        """有效期标识字符设置保存后，重刷已打开数据表的终止日期底色。"""
        self._docs.refresh_spreadsheet_tabs(SpreadsheetTab.refresh_validity_row_highlight)

    def refresh_all_spreadsheet_goal_seek_ui(self) -> None:
        """变量求解规则保存后，重刷已打开数据表的求解入口。"""
        self._docs.refresh_spreadsheet_tabs(SpreadsheetTab.refresh_goal_seek_ui)

    def refresh_all_spreadsheet_generation_ui(self) -> None:
        """生成文档规则保存后，重刷已打开数据表的生成入口。"""
        self._docs.refresh_spreadsheet_tabs(SpreadsheetTab.refresh_generation_ui)

    def open_workspace_filter_tab(self, query: str) -> None:
        """单例 Tab：列出工作空间内名称匹配的文件与文件夹。"""
        self._docs.open_workspace_filter_tab(query)

    def _open_navigation_panel_tab(self) -> None:
        """切换到导航面板 Tab（工作空间打开后始终存在）。"""
        self._docs.focus_navigation_tab()

    def _on_generation_task_finished_navigate(self, task_id: str, _result: object) -> None:
        """批量生成成功结束后打开任务中心并定位到该次任务。"""
        self._docs.open_task_center_tab(focus_task_id=task_id)

    def _on_generation_task_failed_navigate(self, task_id: str, _message: str) -> None:
        """批量生成失败后打开任务中心并定位到该次任务。"""
        self._docs.open_task_center_tab(focus_task_id=task_id)

    def _restore_layout_state(self) -> None:
        """从 QSettings 恢复窗口几何与分割条比例。"""
        s = user_settings()
        g = s.value("main_window/geometry")
        if g is not None:
            self.restoreGeometry(g)
        st = s.value("main_window/splitter_state")
        if st is not None:
            self._splitter.restoreState(st)
        else:
            self._splitter.setSizes([320, 880])
        split = bool(s.value("main_window/content_split", False))
        orientation = int(s.value("main_window/content_split_orientation", 2) or 2)
        sizes_raw = s.value("main_window/content_split_sizes", [])
        sizes = [int(v) for v in sizes_raw] if isinstance(sizes_raw, (list, tuple)) else []
        self._docs.restore_split_state(orientation, sizes, split)

    def _on_about(self) -> None:
        try:
            from importlib.metadata import version

            ver = version("fx")
        except Exception:
            ver = "0.1.0"
        system_title = read_system_title()
        QMessageBox.about(
            self,
            f"关于 {system_title}",
            f"<h3>{system_title}</h3>"
            f"<p>版本 <b>{ver}</b></p>"
            f"{self._about_license_html()}"
            "<p>目录树、多工作空间、文档预览、Excel 工作表树、文档合并与导出等。</p>",
        )

    @staticmethod
    def _about_license_html() -> str:
        """
        「关于」中的授权信息块。

        只读本地注册码，不发起任何网络请求；任何异常都不应让「关于」打不开。
        """
        try:
            summary = license_summary()
        except Exception:  # noqa: BLE001
            logger.warning("读取授权信息失败，关于对话框将省略该部分", exc_info=True)
            return ""

        text = summary.headline()
        if summary.state == "active" and summary.days_left is not None:
            if summary.days_left <= EXPIRY_WARNING_DAYS:
                color = "#c62828" if summary.days_left <= 7 else "#ef6c00"
                return (
                    f'<p>授权：<b style="color:{color}">{text}</b></p>'
                )
        if summary.state == "expired":
            return f'<p>授权：<b style="color:#c62828">{text}</b></p>'
        if summary.state in {"inactive", "invalid"}:
            return f'<p>授权：<b style="color:#c62828">{text}</b></p>'
        return f"<p>授权：{text}</p>"

    def reveal_tree_node(self, node_id: str, *, open_node: bool = True) -> None:
        """在左侧树中展开祖先、选中并滚动到 ``node_id``；可选再打开该节点。"""
        self._tree_area.reveal(node_id, open_node=open_node)

    def open_tree_node(self, node_id: str) -> None:
        """
        树或文件夹表触发：文件夹打开浏览 Tab；文件先查特殊预览注册，否则系统默认打开。
        """
        self._tree_area.open_node(node_id)

    def open_node_in_other_pane(self, node_id: str) -> None:
        """在内容区另一栏打开节点。同一节点已打开时移到另一栏，不复制视图。"""
        self._docs.open_node_in_other_pane(node_id)

    def replace_spreadsheet_preview_sheet(self, old: SpreadsheetTab, sheet_name: str) -> None:
        """用新 Tab 实例原位替换预览页并加载指定工作表；列宽与表头状态不跨表「串味」。"""
        self._docs.replace_spreadsheet_preview_sheet(old, sheet_name)

    def open_node_with_system_default(
        self,
        node_id: str,
        *,
        data: bytes | None = None,
        filename: str | None = None,
        prefix: str = "fx_open_",
    ) -> Path | None:
        """
        用系统默认程序打开 VFS 节点；已登记的外部临时副本会被复用，失败时弹窗提示。

        编排实现在 :class:`fx.ui.external_open.NodeSystemOpener`。
        """
        return self._node_opener.open_node(node_id, data=data, filename=filename, prefix=prefix)

    def register_external_temp_open(self, node_id: str, path: Path) -> None:
        """登记通过临时文件从系统关联程序打开的文件；保存后监听器将字节写回对应虚拟节点。"""
        self._external_edits.register(node_id, path)

    def unregister_external_temp_path(self, path: Path) -> None:
        """临时文件删除前取消登记（例如预览 Tab 关闭）。"""
        self._external_edits.unregister_path(path)

    def find_external_temp_path_for_node(self, node_id: str) -> Path | None:
        """返回该节点当前仍有效的外部打开临时路径（若有）。"""
        return self._external_edits.find_existing_path_for_node(node_id)

    def push_bytes_to_external_temp(self, node_id: str, data: bytes) -> bool:
        """
        将工作区最新字节写回已打开的外部临时文件（若存在且可写）。

        用于变量求解等在副本上完成后，尽量让外部 Excel 窗口也能看到新结果。
        Excel 占用锁定时可能失败，返回 ``False`` 即可。写回后会刷新监听基线，不会被当成用户保存。
        """
        return self._external_edits.replace_registered_bytes(node_id, data)

    def refresh_external_temp(self, node_id: str, data: bytes) -> str:
        """
        工作区更新后刷新已登记副本。

        外部还有未同步修改时不覆盖。文件被占用时返回 ``locked``。
        """
        return self._external_edits.refresh_registered_copy(node_id, data)

    def touch_external_temp_registration(self, node_id: str, path: Path) -> None:
        """刷新外部临时文件登记的 mtime，避免刚写入后被轮询误判为外部变更。"""
        self._external_edits.register(node_id, path)

    def _on_external_edit_committed(self, commit: ExternalEditCommit) -> None:
        """外部保存已经进入工作区。预览自己订阅提交结果，这里只刷新树图标。"""
        self.notify_file_decoration_refresh(commit.node_id)

    def _write_external_edit(self, node_id: str, data: bytes) -> None:
        """外部保存的字节写入当前工作区。工作区未打开或身份不符时抛错。"""
        if self._workspace.catalog is None:
            msg = "工作区未打开"
            raise RuntimeError(msg)
        if not self._external_edits.copy_belongs_to_current_workspace(node_id):
            msg = "外部副本不属于当前工作区"
            raise RuntimeError(msg)
        with origin(Origin.EXTERNAL_EXCEL):
            self._workspace.require_vfs().write_file_bytes(node_id, data)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._imports.is_running():
            answer = QMessageBox.question(
                self,
                "确认退出",
                "本地文件导入仍在进行中。\n\n"
                "选择「是」将取消导入并退出（已成功写入的文件会保留）。\n"
                "选择「否」返回继续等待导入完成。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if not self._imports.stop_for_shutdown(cooperative_ms=8000, terminate_wait_ms=15_000):
                QMessageBox.warning(
                    self,
                    "无法退出",
                    "导入任务未在 15 秒内结束。\n请稍后再关闭窗口；若界面已无响应可结束进程（可能留下未提交的数据库状态）。",
                )
                event.ignore()
                return
        if not self._workspace_actions.ensure_idle_for_close():
            event.ignore()
            return
        if not self._confirm_external_copies_closed():
            event.ignore()
            return
        if not self._confirm_background_tasks_for_close():
            event.ignore()
            return
        if not self._docs.close_all_tabs():
            event.ignore()
            return
        s = user_settings()
        s.setValue("main_window/geometry", self.saveGeometry())
        s.setValue("main_window/splitter_state", self._splitter.saveState())
        split_state = self._docs.save_split_state()
        s.setValue("main_window/content_split", split_state["split"])
        s.setValue("main_window/content_split_orientation", split_state["orientation"])
        s.setValue("main_window/content_split_sizes", split_state["sizes"])
        self._workspace.begin_quiesce()
        self._workspace_events.close_all()
        self._workspace.close()
        self._external_edits.shutdown()
        super().closeEvent(event)

    def _confirm_background_tasks_for_close(self) -> bool:
        """关窗前询问任务运行时，并协作停止仍在跑的后台任务。"""
        self.background_tasks.snapshot()
        running = [
            task
            for task in self.background_tasks.shutdown.blocking_tasks()
            if not task.task_id.startswith("local-import-")
        ]
        if not running:
            return True
        answer = QMessageBox.question(
            self,
            "确认退出",
            "以下任务仍在进行：\n"
            + "\n".join(f"　· {task.name}" for task in running)
            + "\n\n选择「是」将取消这些任务并退出。\n选择「否」返回继续等待。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return False
        self.background_tasks.shutdown.request_cancel_all(tuple(running))
        for task in running:
            if task.cancellable:
                self.background_tasks.cancel(task.task_id)
        self.background_tasks.snapshot()
        leftover = [
            task
            for task in self.background_tasks.shutdown.blocking_tasks()
            if not task.task_id.startswith("local-import-")
        ]
        if leftover:
            QMessageBox.warning(self, "无法退出", "后台任务尚未结束，请稍后再关闭窗口。")
            return False
        return True

    def _confirm_external_copies_closed(self) -> bool:
        """
        退出前确认没有仍打开的 Word/Excel 副本或未同步的修改。

        这些副本放在系统临时目录，用户往往以为「关掉主程序也一并关掉了」。
        若直接退出，外部窗口里之后保存的内容会写进一个随即被清理的临时文件，
        数据就丢了。所以这里拦下并说明原因，让用户先处理。

        Returns:
            ``True`` 表示可以继续退出；``False`` 表示用户选择留在系统里。
        """
        labels = self._external_edits.open_copies_in_use()
        if not labels:
            return True
        shown = "\n".join(f"　· {name}" for name in labels[:20])
        more = f"\n　…另有 {len(labels) - 20} 个" if len(labels) > 20 else ""
        answer = QMessageBox.warning(
            self,
            "还有文件未关闭",
            "以下文件仍在 Word / Excel 等外部程序中打开，或有尚未同步回工作区的修改：\n\n"
            f"{shown}{more}\n\n"
            "此时退出，这些文件中的修改不会保存到系统里。\n"
            "请先在外部程序中保存并关闭这些文件，再退出。",
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Ignore,
            QMessageBox.StandardButton.Ok,
        )
        # 默认按钮是「知道了」，只有显式选择「仍要退出」才放行。
        if answer == QMessageBox.StandardButton.Ignore:
            return True
        return False


def _explain_ocr_startup_failure() -> None:
    """
    OCR 引擎起不来时，把最可能的原因写进日志。

    实测现场：``oar-ocr-json.exe`` 静态依赖 ``DirectML.dll``，
    而 exe 旁的 ``DirectML.dll`` 是断开的符号链接或 0 字节文件，
    子进程一启动就以 0xC0000135（缺 DLL）退出，终端只剩引擎自己 print 的一行关闭提示。
    ``resolve_oarocr_exe`` 已经会尝试修复；这里只在修复后仍不可用时记一条日志。
    """
    try:
        from layer.paths import resolve_oarocr_exe

        exe = resolve_oarocr_exe()
    except Exception:  # noqa: BLE001
        return
    if exe is None:
        return
    dll = exe.parent / "DirectML.dll"
    if dll.is_symlink() and not dll.exists():
        logger.warning(
            "DirectML.dll 是断开的符号链接：{}。OCR 子进程会以缺 DLL 退出，"
            "证书扫描与证书信息提取不可用，其它功能不受影响。",
            dll,
        )
        return
    if not dll.exists():
        # 目录里没有该文件时，Windows 会加载 System32 自带的 DirectML.dll。
        return
    size = dll.stat().st_size
    if size == 0:
        logger.warning(
            "DirectML.dll 是 0 字节（损坏）：{}。OCR 子进程会以缺 DLL 退出，"
            "证书扫描与证书信息提取不可用，其它功能不受影响。请重新获取该 DLL。",
            dll,
        )


def bootstrap_or_open_workspace(app_paths: AppPaths) -> str:
    """确保注册表存在并返回应打开的工作空间 id。"""
    return WorkspaceRegistryService(app_paths).ensure_active_workspace(DEFAULT_WORKSPACE_DISPLAY_NAME)


def launch() -> None:
    import sys

    from fx.ui.qt_webview import initialize_qt_webview

    initialize_qt_webview()
    from fx.features.map.sidecar_hooks import register_map_sidecar_hooks
    from fx.presentation.adapters.qt_settings import install_qt_settings_store

    register_map_sidecar_hooks()
    app = QApplication(sys.argv)
    app.setOrganizationName("FX")
    app.setApplicationName("VirtualFileWorkspace")
    install_qt_settings_store()

    from fx.ui.user_preferences import apply_ocr_engine_preferences

    apply_ocr_engine_preferences()

    from fx.ui.single_instance import SingleInstanceGuard

    single_guard = SingleInstanceGuard(app)
    if not single_guard.ensure_primary():
        sys.exit(0)

    # 必须先包装原生风格再加载 QSS：QStyleSheetStyle 会包裹当时的 base style，
    # 顺序颠倒则代理不生效。作用见 fx.ui.theme.SelectionAccentSuppressor。
    suppress_selection_accent(app)
    apply_light_stylesheet(app)
    if not ensure_license_for_startup():
        sys.exit(1)
    # app.setStyle("Fusion")  不要设置Fusion风格，会导致样式不生效
    translator = QTranslator(app)
    translations_dir = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load("qtbase_zh_CN", translations_dir):
        app.installTranslator(translator)
        app._fx_qt_translator = translator  # type: ignore[attr-defined]
    app_paths = AppPaths(get_app_data_dir())
    wid = bootstrap_or_open_workspace(app_paths)
    win = MainWindow(app_paths, wid)
    single_guard.activated.connect(win.bring_to_front)
    win.show()
    # 主窗口显示后再后台预热 OCR，避免第一次扫描干等引擎冷启动
    from PySide6.QtCore import QTimer

    def _warm_ocr_later() -> None:
        import threading

        def _run() -> None:
            try:
                from layer.ocr.engine import warm_ocr_engine

                warm_ocr_engine()
            except Exception as exc:  # noqa: BLE001
                # 预热失败不影响使用：第一次扫描时会再试。
                # 但要留下原因，否则终端只剩引擎子进程的噪音，排查无从下手。
                logger.warning("OCR 预热失败（不影响扫描，首次使用会重试）: {}", exc)
                _explain_ocr_startup_failure()

        threading.Thread(target=_run, name="ocr-warmup", daemon=True).start()

    QTimer.singleShot(800, _warm_ocr_later)
    sys.exit(app.exec())


__all__ = ["MainWindow", "launch", "bootstrap_or_open_workspace"]
