"""主窗口：菜单、工作空间、左侧树、右侧多 Tab 文本编辑。"""

from __future__ import annotations

import traceback
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QItemSelectionModel,
    QLibraryInfo,
    QModelIndex,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    QTranslator,
)
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QInputDialog,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QSplitter,
    QTabWidget,
    QToolBar,
    QTreeView,
    QVBoxLayout,
    QWidget,
)
from loguru import logger
from sqlmodel import Session

from fx.constants import DEFAULT_WORKSPACE_DISPLAY_NAME
from fx.domain.dtos import NodeDTO, WorkspaceSummaryDTO
from fx.paths import get_app_data_dir
from fx.persistence.session import catalog_engine, registry_engine
from fx.persistence.tables import WorkspaceRow
from fx.services.excel_metadata import is_workbook_filename
from fx.services.local_import_filters import should_skip_local_import_filename
from fx.services.directory_visibility import get_directory_visibility_policy
from fx.services.virtual_fs import ROOT_NODE_ID, VirtualFsService
from fx.services.workspace_registry import (
    AppPaths,
    WORKSPACE_ARCHIVE_EXTENSION,
    WORKSPACE_ARCHIVE_FILE_FILTER,
    WorkspaceRegistryService,
)
from fx.storage.port import StoragePort
from fx.ui.builtin_actions import build_default_action_registry
from fx.ui.action_registry import ActionContext
from fx.ui.external_temp_sync import ExternalTempSyncWatcher
from fx.ui.dialogs.data_import_dialog import DataImportDialog
from fx.ui.dialogs.local_document_ops_dialog import show_local_document_ops_dialog
from fx.ui.dialogs.local_path_picker import pick_local_files
from fx.ui.dialogs.double_pdf_settings_dialog import DoublePdfSettingsDialog
from fx.ui.dialogs.excel_sheet_picker import pick_excel_visible_sheets
from fx.ui.dialogs.file_access_error_dialog import FileAccessErrorDialog
from fx.ui.dialogs.file_conflict_settings_dialog import FileConflictSettingsDialog
from fx.ui.dialogs.preferences_dialog import PreferencesDialog
from fx.ui.dialogs.navigation_panel_settings_dialog import NavigationPanelSettingsDialog
from fx.ui.dialogs.system_name_settings_dialog import SystemNameSettingsDialog
from fx.ui.docx_integrity_ui import run_word_integrity_for_folder
from fx.ui.dialogs.template_library_dialog import TemplateLibraryDialog
from fx.ui.dialogs.excel_goal_seek_settings_dialog import ExcelGoalSeekSettingsDialog
from fx.ui.dialogs.validity_period_settings_dialog import ValidityPeriodSettingsDialog
from fx.ui.components.status_bar import AppStatusBar
from fx.ui.signals import AppSignals
from fx.services.docx_integrity import DocxIntegrityTaskResult
from fx.ui.generation_task_center import GenerationTaskCenter
from fx.ui.tabs.generation_task_center_tab import GenerationTaskCenterTab
from fx.ui.welcome_tab import NavigationPanelTab, WelcomeTab
from fx.ui.workers.local_document_ops_worker import LocalDocumentOpKind
from fx.ui.file_icon_registry import FileIconRegistry, build_default_file_icon_registry
from fx.ui.system_open import open_local_default, write_temp_copy
from fx.ui.tabs import (
    DocxPreviewTab,
    FolderBrowseTab,
    PdfPreviewTab,
    SpecialTabRegistry,
    SpreadsheetTab,
    TabOpenContext,
    WorkspaceFilterTab,
    build_default_special_tab_registry,
)
from fx.ui.theme import apply_light_stylesheet, tree_branch_expander_stylesheet
from fx.ui.tree_model import VfsTreeModel
from fx.ui.user_preferences import (
    format_main_window_title,
    read_file_conflict_strategy,
    read_navigation_subtitle,
    read_system_title,
)
from fx.ui.vfs_drop_tree_view import VfsDropTreeView
from fx.ui.workers.local_import_worker import LocalImportWorker
from fx.ui.workers.workspace_archive_worker import (
    WorkspaceExportBackupWorker,
    WorkspaceImportBackupWorker,
)

_IMPORT_SUBTREE_INCREMENTAL_MAX = 800


class CatalogBinding:
    """绑定单个工作空间的 SQLModel Session 与存储端口。"""

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self._engine = catalog_engine(self.workspace_root)
        self.session = Session(self._engine)
        self.storage = StoragePort(self.workspace_root)

    def vfs(self) -> VirtualFsService:
        return VirtualFsService(self.session, self.storage)

    def close(self) -> None:
        self.session.close()
        self._engine.dispose()


class TextEditorTab(QWidget):
    """单文件文本 Tab（UTF-8，容错解码）。"""

    def __init__(self, node_id: str, vfs: VirtualFsService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._node_id = node_id
        self._vfs = vfs
        self._dirty = False
        layout = QVBoxLayout(self)
        self._editor = QPlainTextEdit(self)
        layout.addWidget(self._editor)
        try:
            raw = vfs.read_file_bytes(node_id)
            text = raw.decode("utf-8", errors="replace")
        except Exception:
            text = ""
        self._editor.setPlainText(text)
        self._editor.textChanged.connect(self._on_text_changed)
        self._dirty = False

    def _on_text_changed(self) -> None:
        self._dirty = True

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def mark_clean(self) -> None:
        self._dirty = False

    def save(self) -> None:
        data = self._editor.toPlainText().encode("utf-8")
        self._vfs.write_file_bytes(self._node_id, data)
        self.mark_clean()

    def reload_from_vfs(self) -> None:
        """外部临时文件已同步进工作区后，刷新编辑器文本。"""
        try:
            raw = self._vfs.read_file_bytes(self._node_id)
            self._editor.setPlainText(raw.decode("utf-8", errors="replace"))
            self.mark_clean()
        except Exception:
            pass


class MainWindow(QMainWindow):
    """应用壳：左树右文档，工作空间与注册表协调。"""

    def __init__(self, app_paths: AppPaths, initial_workspace_id: str) -> None:
        super().__init__()
        self.resize(1200, 700)
        self._app_paths = app_paths
        self._registry = WorkspaceRegistryService(app_paths)
        self._action_registry = build_default_action_registry()
        self._file_icons = build_default_file_icon_registry()
        self._special_tabs: SpecialTabRegistry = build_default_special_tab_registry()

        self._workspace_id: str = initial_workspace_id
        self._binding: CatalogBinding | None = None
        self._main_toolbar: QToolBar | None = None
        self._import_worker: LocalImportWorker | None = None
        self._import_task_id: str | None = None
        self._workspace_archive_worker: QThread | None = None

        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.setCentralWidget(self._splitter)

        self._tree = VfsDropTreeView(self, self._splitter)
        self._tree.setHeaderHidden(False)
        self._tree.setSelectionMode(QTreeView.SelectionMode.ExtendedSelection)
        self._tree.setDragEnabled(True)
        self._tree.setAcceptDrops(True)
        self._tree.setDropIndicatorShown(True)
        self._tree.setDragDropMode(QTreeView.DragDropMode.DragDrop)
        self._tree.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._tree.setIconSize(QSize(20, 20))
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setAnimated(False)
        self._tree.setIndentation(16)
        self._tree.setExpandsOnDoubleClick(False)
        self._tree.setMinimumWidth(260)
        branch_qss = tree_branch_expander_stylesheet()
        if branch_qss:
            self._tree.setStyleSheet(branch_qss)

        self._tabs = QTabWidget(self._splitter)
        self._tabs.setMinimumWidth(520)
        self._tabs.setTabsClosable(True)
        self._tabs.tabBar().setMovable(True)
        self._tabs.tabCloseRequested.connect(self._on_tab_close_requested)

        self._model: VfsTreeModel | None = None

        self._status_bar = AppStatusBar(self)
        self.setStatusBar(self._status_bar)
        self._signals = AppSignals(self)
        self._generation_task_center = GenerationTaskCenter(self)
        self._connect_app_signals()

        self._temp_sync = ExternalTempSyncWatcher(self)
        self._temp_sync.sync_pending.connect(
            self._on_external_temp_sync_requested,
            Qt.ConnectionType.QueuedConnection,
        )

        self._build_menus()
        self._build_toolbar()
        self._attach_tree_context_menu()
        self._attach_tree_header_context_menu()
        self._tree_open_timer = QTimer(self)
        self._tree_open_timer.setSingleShot(True)
        self._tree_open_timer.setInterval(280)
        self._tree_open_timer.timeout.connect(self._flush_debounced_tree_open)
        self._pending_tree_open_target: tuple[str, ...] | None = None
        self._tree.clicked.connect(self._on_tree_clicked)
        self._tree.doubleClicked.connect(self._on_tree_double_clicked)
        self._open_workspace(self._workspace_id)
        self._restore_layout_state()

    @property
    def file_icon_registry(self) -> FileIconRegistry:
        """可在运行期继续 ``register_extension`` / ``register_mime`` 扩展树图标。"""
        return self._file_icons

    @property
    def status_bar(self) -> AppStatusBar:
        """状态栏：``show_info``、任务进度 API、工作空间路径展示。"""
        return self._status_bar

    @property
    def special_tab_registry(self) -> SpecialTabRegistry:
        """运行期可 ``register`` 更多 :class:`~fx.ui.tabs.SpecialTabProvider`。"""
        return self._special_tabs

    @property
    def signals(self) -> AppSignals:
        """应用级信号总线（导航面板、上下文菜单等与主窗口解耦）。"""
        return self._signals

    def _connect_app_signals(self) -> None:
        self._signals.status_message.connect(self._on_app_status_message)
        self._signals.refresh_tree_requested.connect(self.refresh_tree)
        self._signals.import_files_requested.connect(self._welcome_import_files)
        self._signals.import_folder_requested.connect(self._welcome_import_folder)
        self._signals.import_data_requested.connect(self._on_import_data)
        self._signals.import_workspace_backup_requested.connect(self._on_import_workspace_backup)
        self._signals.export_workspace_backup_requested.connect(self._on_export_workspace_backup)
        self._signals.word_integrity_requested.connect(self._on_word_integrity_from_navigation)
        self._signals.word_to_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.WORD_TO_PDF)
        )
        self._signals.word_to_double_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.WORD_TO_DOUBLE_PDF)
        )
        self._signals.merge_docx_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.MERGE_DOCX)
        )
        self._signals.merge_pdf_local_requested.connect(
            lambda: self._open_local_document_ops_dialog(LocalDocumentOpKind.MERGE_PDF)
        )
        c = self._generation_task_center
        self._signals.generation_task_started.connect(c.on_task_started)
        self._signals.generation_task_progress.connect(c.on_task_progress)
        self._signals.generation_task_finished.connect(c.on_task_finished)
        self._signals.generation_task_failed.connect(c.on_task_failed)
        self._signals.generation_task_finished.connect(self._on_generation_task_finished_navigate)
        self._signals.generation_task_failed.connect(self._on_generation_task_failed_navigate)
        self._status_bar.task_cancel_requested.connect(self._on_task_cancel_requested)

    def _on_task_cancel_requested(self, task_id: str) -> None:
        """
        状态栏「取消」：按任务类型停止对应 Worker。

        - 本地导入：协作中断，约 300ms 后仍运行则 ``terminate()``
        - Word→PDF / 双层 PDF：立即 ``terminate()``（转换过程无法安全协作退出）
        - 批量 Word 生成：转发至数据表 Tab（协作中断 + 必要时强杀）
        """
        if self._import_task_id is not None and task_id == self._import_task_id:
            self._cancel_import_worker()
            return
        if task_id.startswith("docx2pdf-"):
            self._cancel_docx2pdf_task(task_id)
            return
        if task_id.startswith("layer-pdf-"):
            self._cancel_layer_pdf_task(task_id)
            return
        self._signals.cancel_generation_task.emit(task_id)

    def _cancel_import_worker(self) -> None:
        from fx.ui.worker_lifecycle import stop_qthread

        worker = self._import_worker
        if worker is None:
            return
        if not worker.isRunning():
            return
        stop_qthread(worker, cooperative_ms=300, terminate_wait_ms=8000)
        if worker.isRunning():
            return
        tid = self._import_task_id
        if tid is not None:
            self._on_import_worker_interrupted(tid)
        self._clear_import_worker_ref()

    def _cancel_docx2pdf_task(self, task_id: str) -> None:
        from fx.services.document_ops import recover_after_docx_to_pdf_worker_abort
        from fx.ui.worker_lifecycle import stop_qthread

        worker = getattr(self, "_docx2pdf_worker", None)
        if worker is not None and worker.isRunning():
            stop_qthread(worker, cooperative_ms=0, terminate_wait_ms=5000)
            recover_after_docx_to_pdf_worker_abort()
            setattr(self, "_docx2pdf_worker", None)
            worker.deleteLater()
        cleanup = getattr(self, "_docx2pdf_cancel_cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception:  # noqa: BLE001
                pass
            setattr(self, "_docx2pdf_cancel_cleanup", None)
        setattr(self, "_docx2pdf_task_id", None)
        self._status_bar.fail_task(task_id, "已取消")

    def _cancel_layer_pdf_task(self, task_id: str) -> None:
        from fx.ui.worker_lifecycle import stop_qthread

        worker = getattr(self, "_layer_double_pdf_worker", None)
        if worker is not None and worker.isRunning():
            stop_qthread(worker, cooperative_ms=0, terminate_wait_ms=8000)
            setattr(self, "_layer_double_pdf_worker", None)
            worker.deleteLater()
        cleanup = getattr(self, "_layer_pdf_cancel_cleanup", None)
        if callable(cleanup):
            try:
                cleanup()
            except Exception:  # noqa: BLE001
                pass
            setattr(self, "_layer_pdf_cancel_cleanup", None)
        setattr(self, "_layer_pdf_task_id", None)
        self._status_bar.fail_task(task_id, "已取消")

    def _on_app_status_message(self, message: str, timeout_ms: int) -> None:
        if timeout_ms <= 0:
            self._status_bar.showMessage(message)
        else:
            self._status_bar.show_info(message, timeout_ms)

    def _import_target_folder_id(self) -> str:
        """
        工具栏 / 菜单 / 导航面板触发的导入落点。

        仅当用户在左侧树中**明确多选行里包含至少一个文件夹**时，落在**第一个选中的文件夹**；
        若仅有文件、虚拟工作表行、或树中无选中行，则落到工作空间**根目录**（与 py-tplx「未选文件夹则顶层」一致）。
        """
        if self._binding is None or self._model is None:
            return ROOT_NODE_ID
        sm = self._tree.selectionModel()
        if sm is None:
            return ROOT_NODE_ID
        selected = sm.selectedRows()
        if not selected:
            return ROOT_NODE_ID
        vfs = self._binding.vfs()
        for idx in selected:
            sh = self._model.excel_sheet_from_index(idx)
            if sh is not None:
                continue
            nid = self._model.node_id_from_index(idx)
            if nid is None:
                continue
            node = vfs.get(nid)
            if node is not None and node.is_folder:
                return nid
        return ROOT_NODE_ID

    def folder_id_for_tree_external_drop(self, index: QModelIndex) -> str:
        """供 :class:`~fx.ui.vfs_drop_tree_view.VfsDropTreeView` 解析系统拖入时的目标文件夹 id。"""
        if self._model is None:
            return ROOT_NODE_ID
        return self._model.folder_id_for_external_file_drop(index)

    def run_external_paths_import(self, paths: Sequence[Path], target_parent_id: str) -> None:
        """将本机路径列表（文件与/或目录）按与菜单「导入文件」相同规则加入后台导入队列。"""
        jobs = self._build_jobs_from_local_paths(paths)
        if jobs:
            self.run_local_import_jobs(jobs, target_parent_id)

    def _build_jobs_from_local_paths(self, paths: Sequence[Path]) -> list[tuple[Path, list[str] | None]]:
        """把本机路径转为 :meth:`run_local_import_jobs` 所需的 ``jobs``（Excel 会弹出可见 sheet 选择）。"""
        jobs: list[tuple[Path, list[str] | None]] = []
        for raw in paths:
            p = Path(raw).resolve()
            if not p.exists():
                continue
            if p.is_file():
                if should_skip_local_import_filename(p.name):
                    continue
                excel_sheets: list[str] | None = None
                if is_workbook_filename(p.name):
                    picked = pick_excel_visible_sheets(self, p)
                    if picked is None:
                        continue
                    excel_sheets = picked
                jobs.append((p, excel_sheets))
            elif p.is_dir():
                jobs.append((p, None))
        return jobs

    def _welcome_import_files(self) -> None:
        if self._binding is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        parent_id = self._import_target_folder_id()
        paths = pick_local_files(self, "选择文件（可多选）", start_dir=Path.home())
        if not paths:
            return
        jobs = self._build_jobs_from_local_paths(paths)
        if not jobs:
            return
        self.run_local_import_jobs(jobs, parent_id)

    def _welcome_import_folder(self) -> None:
        if self._binding is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        parent_id = self._import_target_folder_id()
        d = QFileDialog.getExistingDirectory(self, "选择文件夹", str(Path.home()))
        if not d:
            return
        self.run_local_import_jobs([(Path(d), None)], parent_id)

    def _on_word_integrity_from_navigation(self) -> None:
        """导航面板：对当前导入目标文件夹（或根）子树执行 Word 校验。"""
        if self._binding is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        folder_id = self._import_target_folder_id()
        run_word_integrity_for_folder(self, self._binding.vfs(), folder_id)

    def _open_local_document_ops_dialog(self, kind: LocalDocumentOpKind) -> None:
        """导航面板：打开本机 Word / PDF 转换或合并对话框（不依赖工作空间）。"""
        show_local_document_ops_dialog(kind, parent=self)

    def _on_import_data(self) -> None:
        """导入数据：Excel 整本入库并可选树中可见 sheet；其它格式按原文件复制。"""
        if self._binding is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        parent_id = self._import_target_folder_id()
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择数据文件",
            str(Path.home()),
            "Excel (*.xlsx *.xlsm);;CSV (*.csv);;JSON (*.json);;Parquet (*.parquet);;所有文件 (*)",
        )
        if not paths:
            return
        dlg = DataImportDialog(
            [Path(p) for p in paths],
            self._binding.vfs(),
            parent_id,
            parent=self,
        )
        if dlg.exec():
            parent_id = dlg.import_target_parent_id
            for nid in dlg.imported_node_ids:
                self.on_tree_node_created(parent_id, nid)
            n = len(dlg.imported_node_ids)
            self._status_bar.show_info(f"已导入 {n} 个文件", 3500)

    def run_local_import_jobs(
        self,
        jobs: list[tuple[Path, list[str] | None]],
        target_parent_id: str,
    ) -> None:
        """
        **后台型**导入：子线程执行，状态栏显示进度；导入期间避免在同一工作空间并行其它写入。

        与工作空间**备份**导入/导出的模态阻塞流程区分，后者见 :meth:`_on_import_workspace_backup`。
        """
        if self._binding is None or not jobs:
            return
        if self._import_worker is not None and self._import_worker.isRunning():
            QMessageBox.information(self, "请稍候", "已有导入任务正在进行。")
            return

        ws_root = self._binding.workspace_root
        task_id = f"local-import-{uuid.uuid4().hex[:10]}"
        self._import_task_id = task_id
        self._status_bar.start_task(
            task_id,
            "导入本地文件",
            total=0,
            current=0,
            status_text="正在统计待导入文件（子线程中）…",
        )

        worker = LocalImportWorker(
            ws_root,
            target_parent_id,
            jobs,
            conflict_strategy=read_file_conflict_strategy(),
            parent=self,
        )
        self._import_worker = worker

        worker.progress.connect(
            lambda c, t, m, tid=task_id: self._status_bar.update_task(
                tid, current=c, total=t, status_text=m
            )
        )
        worker.job_finished.connect(self.on_tree_import_finished)
        worker.file_access_error.connect(self._on_import_file_access_error)
        worker.failed.connect(lambda msg, tid=task_id: self._on_import_worker_failed(tid, msg))
        worker.interrupted.connect(lambda tid=task_id: self._on_import_worker_interrupted(tid))
        worker.all_finished.connect(lambda tid=task_id: self._on_import_worker_done(tid))
        worker.finished.connect(self._clear_import_worker_ref)
        worker.start()

    def _on_import_file_access_error(self, path: str, message: str) -> None:
        """本地导入线程遇到文件占用/权限错误时，在主线程询问处理策略。"""
        worker = self._import_worker
        if worker is None:
            return
        dlg = FileAccessErrorDialog(path, message, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            worker.resolve_file_access_error(dlg.decision(), apply_all=dlg.apply_all())
        else:
            worker.resolve_file_access_error("cancel", apply_all=dlg.apply_all())

    def _on_import_worker_failed(self, task_id: str, message: str) -> None:
        self._status_bar.fail_task(task_id, message)
        QMessageBox.warning(self, "导入失败", message)

    def _on_import_worker_done(self, task_id: str) -> None:
        self._status_bar.finish_task(task_id, status_text="导入完成")
        self._on_app_status_message("导入完成", 4000)

    def _on_import_worker_interrupted(self, task_id: str) -> None:
        self._status_bar.fail_task(task_id, "导入已取消")
        self._on_app_status_message("导入已取消", 4000)

    def _clear_import_worker_ref(self) -> None:
        self._import_worker = None
        self._import_task_id = None

    def _add_navigation_panel_tab(self) -> None:
        panel = NavigationPanelTab(self._signals, self._tabs)
        panel.setProperty("fx_tab_key", "fx_navigation_panel")
        self._tabs.addTab(panel, "导航")
        bar = self._tabs.tabBar()
        bar.setTabButton(0, bar.ButtonPosition.RightSide, None)

    # -- workspace --
    def _workspace_root(self) -> Path:
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            row = s.get(WorkspaceRow, self._workspace_id)
            if row is None:
                raise RuntimeError("工作空间不存在")
            return Path(row.root_path)

    def _workspace_display_name(self) -> str:
        """注册表中的工作空间显示名（用于默认导出文件名等）。"""
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            row = s.get(WorkspaceRow, self._workspace_id)
            if row is not None and row.name.strip():
                return row.name.strip()
        return "工作空间"

    def _open_workspace(self, workspace_id: str) -> None:
        self._workspace_id = workspace_id
        self._registry.save_active_workspace_id(workspace_id)
        if self._binding is not None:
            self._binding.close()
        root = self._workspace_root()
        visibility = get_directory_visibility_policy()
        self._binding = CatalogBinding(root)
        vfs = self._binding.vfs()
        if self._model is None:
            self._model = VfsTreeModel(
                vfs,
                self._file_icons,
                self,
                directory_visibility=visibility,
            )
            self._tree.setModel(self._model)
        else:
            self._model.set_vfs(vfs)
            self._model.set_directory_visibility(visibility)
        self._tabs.clear()
        self._add_navigation_panel_tab()
        display = self._workspace_display_name()
        self._apply_main_window_title(workspace_display=display)
        if self._model is not None:
            self._model.set_workspace_header_caption(display)
        self._status_bar.set_workspace_path(str(root.resolve()))
        self._status_bar.show_info(f"已加载工作空间「{display}」", 4000)

    def start_docx_integrity_task(self, *, folder_label: str, total: int) -> str:
        """登记 Word 文件校验任务（状态栏 + 任务中心）。"""
        task_id = str(uuid.uuid4())
        self._status_bar.start_task(
            task_id,
            "Word 文件校验",
            total=total,
            current=0,
            status_text="准备…",
        )
        self._signals.generation_task_started.emit(task_id, "Word 文件校验", folder_label, total)
        rec = self._generation_task_center.get_record(task_id)
        if rec is not None:
            rec.task_kind = "docx_integrity"
        return task_id

    def report_docx_integrity_progress(
        self,
        task_id: str,
        current: int,
        total: int,
        message: str,
    ) -> None:
        """更新校验进度（当前文件路径显示在状态栏与任务记录中）。"""
        self._status_bar.update_task(
            task_id,
            current=current,
            total=total,
            status_text=message,
        )
        self._signals.generation_task_progress.emit(task_id, current, total, message)

    def complete_docx_integrity_task(self, task_id: str, result: DocxIntegrityTaskResult) -> None:
        """校验结束：写入任务中心逐文件结果并触发打开任务中心 Tab。"""
        summary = f"完好 {result.ok_count}，损坏或无法打开 {result.bad_count}"
        if result.cancelled:
            summary = f"已取消 — {summary}"
        self._status_bar.finish_task(
            task_id,
            status_text=summary,
            current=result.processed,
            total=result.total,
        )
        self._signals.generation_task_finished.emit(task_id, result)

    def refresh_tree(self) -> None:
        """显式全量重建树（F5 / 菜单「刷新树」）；日常增删改请用 ``on_tree_node_*`` / ``resync_tree_*``。"""
        if self._model is not None:
            self._status_bar.show_info("正在刷新树…", 2500)
            m = self._model
            QTimer.singleShot(0, m.invalidate_and_reset)

    def notify_file_decoration_refresh(self, node_id: str) -> None:
        """节点 ``extra`` 等影响图标的数据变更后，刷新目录树与已打开的文件夹浏览 Tab。"""
        if self._model is not None:
            self._model.notify_file_content_synced(node_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if isinstance(w, FolderBrowseTab) and not isinstance(w, WorkspaceFilterTab):
                w.notify_file_content_synced(node_id)
            elif isinstance(w, WorkspaceFilterTab):
                w.notify_file_content_synced(node_id)

    def on_tree_node_created(self, parent_id: str, child_id: str) -> None:
        """VFS 已新建子节点后的增量更新。"""
        if self._model is not None:
            self._model.notify_node_inserted(parent_id, child_id)
        self._refresh_folder_tabs_listing()

    def on_tree_import_finished(self, parent_id: str, result: NodeDTO | None) -> None:
        """导入本地文件/目录完成后更新树（单个文件因「跳过」策略未写入时 ``result`` 为 ``None``）。"""
        if self._model is None or result is None:
            return
        if result.is_folder:
            # 大目录若逐边 beginInsertRows，会导致主线程长时间卡住；超过阈值则整表轻量重建。
            if self._binding is not None:
                n_sub = len(self._binding.vfs().subtree_node_ids(result.id))
            else:
                n_sub = _IMPORT_SUBTREE_INCREMENTAL_MAX + 1
            if n_sub <= _IMPORT_SUBTREE_INCREMENTAL_MAX:
                self._model.notify_subtree_inserted_bfs(parent_id, result.id)
            else:
                self._status_bar.show_info(f"已导入较大目录（{n_sub} 个节点），正在刷新树…", 4000)
                self._model.invalidate_and_reset()
        else:
            self._model.notify_node_inserted(parent_id, result.id)
        self._refresh_folder_tabs_listing()

    def apply_batch_created_nodes(self, node_ids: list[str]) -> None:
        """
        批量生成等场景下：按 VFS 中各新文件的 ``parent_id`` 增量插入树，避免 ``refresh_tree`` 全量重建。
        """
        if self._binding is None or self._model is None or not node_ids:
            return
        vfs = self._binding.vfs()
        for nid in node_ids:
            node = vfs.get(nid)
            if node is None:
                continue
            parent_id = node.parent_id or ROOT_NODE_ID
            self._model.notify_node_inserted(parent_id, nid)
        self._refresh_folder_tabs_listing()

    def resync_tree_folders_for_ids(self, folder_ids: Iterable[str]) -> None:
        """
        将若干父节点下的子行列表与 VFS 对齐（不整树 reset）。

        用于回收站移动等路径上无法得到精确行号时的回退，或右键「刷新」当前文件夹。
        """
        if self._model is None:
            return
        for fid in dict.fromkeys(folder_ids):
            self._model.notify_folder_children_resync(fid)
        self._refresh_folder_tabs_listing()

    def resync_tree_folders_under_parents_of_nodes(self, node_ids: list[str]) -> None:
        """根据一批节点 id 解析其父目录并分别 resync（批量生成等场景的轻量树更新）。"""
        if self._binding is None or self._model is None or not node_ids:
            return
        vfs = self._binding.vfs()
        parents: set[str] = set()
        for nid in node_ids:
            node = vfs.get(nid)
            if node is not None and node.parent_id is not None:
                parents.add(node.parent_id)
        self.resync_tree_folders_for_ids(parents)

    def on_tree_node_deleted(self, parent_id: str, child_id: str, row: int, subtree_ids: frozenset[str]) -> None:
        """VFS 已删除子树后的增量更新（须在删除**前**计算 row 与 subtree_ids）。"""
        logger.debug(
            "on_tree_node_deleted: parent_id={} child_id={} row={} subtree_ids={}",
            parent_id,
            child_id,
            row,
            len(subtree_ids),
        )
        # 删除过程中禁止再使用旧索引做延迟单击打开，避免 QPersistentModelIndex/已删行交错。
        self._tree_open_timer.stop()
        self._pending_tree_open_target = None
        # 删除行前先释放当前选择，避免 QTreeView 在 removeRows 过程中继续绘制已删除索引。
        sm = self._tree.selectionModel()
        if sm is not None:
            sm.clear()
        self._tree.setCurrentIndex(QModelIndex())
        if self._model is not None:
            self._model.notify_node_removed(parent_id, child_id, row, subtree_ids)
        logger.debug("on_tree_node_deleted: model update finished child_id={}", child_id)
        self._close_tabs_for_deleted_nodes(subtree_ids)
        logger.debug("on_tree_node_deleted: closed related tabs child_id={}", child_id)
        QTimer.singleShot(0, self._refresh_folder_tabs_listing)

    def _prepare_tab_widget_for_removal(self, ww: QWidget | None) -> None:
        """在 ``removeTab`` + ``deleteLater`` 之前调用 Tab 的可选 ``prepare_destroy`` 协议。"""
        if ww is None:
            return
        try:
            prepare = getattr(ww, "prepare_destroy", None)
            if callable(prepare):
                prepare()
        except Exception:
            logger.exception("关闭 Tab 时 prepare_destroy 失败")

    def _close_tabs_for_deleted_nodes(self, subtree_ids: frozenset[str]) -> None:
        """关闭指向已删除节点（含子树）的内容区 Tab，避免保留失效视图。"""
        dead = set(subtree_ids)
        to_close: list[int] = []
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is None or isinstance(w, WelcomeTab) or isinstance(w, GenerationTaskCenterTab):
                continue
            key = w.property("fx_tab_key")
            close_tab = False
            if isinstance(key, str):
                if key.startswith("preview:"):
                    rest = key.partition(":")[2]
                    if rest in dead:
                        close_tab = True
                elif key.startswith("folder:"):
                    rest = key.partition(":")[2]
                    if rest in dead:
                        close_tab = True
            if not close_tab and isinstance(w, TextEditorTab) and w.node_id in dead:
                close_tab = True
            if not close_tab and isinstance(w, SpreadsheetTab) and w.node_id in dead:
                close_tab = True
            if close_tab:
                to_close.append(i)
        logger.debug(
            "_close_tabs_for_deleted_nodes: subtree_size={} closing_tabs={}",
            len(subtree_ids),
            len(to_close),
        )
        for i in reversed(to_close):
            ww = self._tabs.widget(i)
            self._tabs.removeTab(i)
            if ww is not None:
                self._prepare_tab_widget_for_removal(ww)
                ww.deleteLater()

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
        if self._model is not None:
            self._model.notify_node_moved_cross_parent(
                old_parent_id,
                new_parent_id,
                child_id,
                old_row,
                new_row,
                snapshot_old_parent_kids,
                snapshot_new_parent_kids_before,
            )
        self._refresh_folder_tabs_listing()

    def on_tree_node_renamed(self, node_id: str) -> None:
        """VFS 重命名后刷新树项与已打开 Tab 标题。"""
        if self._model is not None:
            self._model.notify_node_renamed(node_id)
        if self._binding is None:
            return
        node = self._binding.vfs().get(node_id)
        name = node.name if node is not None else node_id

        te_i = self._find_tab_index_for_node(node_id)
        if te_i >= 0:
            self._tabs.setTabText(te_i, name)

        pkey = self._tab_key_preview(node_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == pkey:
                self._tabs.setTabText(i, name)

        fkey = self._tab_key_folder(node_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == fkey:
                self._tabs.setTabText(i, name)

        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is None:
                continue
            if w.property("fx_workbook_node_id") == node_id:
                sh = w.property("fx_sheet_name")
                if isinstance(sh, str):
                    self._tabs.setTabText(i, f"{name} — {sh}")

        self._refresh_folder_tabs_listing()

    def is_tree_node_expanded(self, node_id: str) -> bool:
        """当前树中某节点是否处于展开状态。"""
        if self._model is None:
            return False
        if node_id == ROOT_NODE_ID:
            return self._tree_has_expanded_items()
        idx = self._model.index_for_node_id(node_id)
        return idx.isValid() and self._tree.isExpanded(idx)

    def expand_tree_node_recursively(self, node_id: str) -> None:
        """展开某文件夹及其子层级。"""
        if self._model is None:
            return
        if node_id == ROOT_NODE_ID:
            self._tree.expandAll()
            return
        idx = self._model.index_for_node_id(node_id)
        if idx.isValid():
            self._tree.expandRecursively(idx)

    def collapse_tree_node_recursively(self, node_id: str) -> None:
        """折叠某文件夹及其子层级。"""
        if self._model is None:
            return
        if node_id == ROOT_NODE_ID:
            self._tree.collapseAll()
            return
        idx = self._model.index_for_node_id(node_id)
        if not idx.isValid():
            return

        def collapse_children(parent: QModelIndex) -> None:
            for r in range(self._model.rowCount(parent)):
                child = self._model.index(r, 0, parent)
                if child.isValid():
                    collapse_children(child)
            self._tree.collapse(parent)

        collapse_children(idx)

    def _tree_has_expanded_items(self) -> bool:
        """根上下文菜单使用：整棵树中是否存在至少一个已展开的有效节点。"""
        if self._model is None:
            return False

        def walk(parent: QModelIndex) -> bool:
            for row in range(self._model.rowCount(parent)):
                idx = self._model.index(row, 0, parent)
                if not idx.isValid():
                    continue
                if self._tree.isExpanded(idx):
                    return True
                if walk(idx):
                    return True
            return False

        return walk(QModelIndex())


    # -- menus --
    def _build_menus(self) -> None:
        from fx.ui.icons import Icons

        bar = self.menuBar()
        file_menu = bar.addMenu("文件")

        act_import_files = QAction(Icons.import_file(), "导入文件…", self)
        act_import_files.setShortcut(QKeySequence("Ctrl+Alt+I"))
        act_import_files.setStatusTip("从本机多选文件导入到当前树选中文件夹；未选文件夹时导入到工作空间根目录")
        act_import_files.triggered.connect(self._welcome_import_files)
        file_menu.addAction(act_import_files)

        act_import_data = QAction(Icons.data_file(), "导入数据…", self)
        act_import_data.setShortcut(QKeySequence("Ctrl+Alt+D"))
        act_import_data.setStatusTip("预览并导入数据文件（Excel 整本 + 可选可见 sheet；其它格式原样复制）")
        act_import_data.triggered.connect(self._on_import_data)
        file_menu.addAction(act_import_data)

        act_import_folder = QAction(Icons.import_folder(), "导入文件夹…", self)
        act_import_folder.setShortcut(QKeySequence("Ctrl+Alt+F"))
        act_import_folder.setStatusTip("将本机文件夹内容递归导入到当前树选中文件夹；未选文件夹时导入到工作空间根目录")
        act_import_folder.triggered.connect(self._welcome_import_folder)
        file_menu.addAction(act_import_folder)

        file_menu.addSeparator()

        act_save_tab = QAction("保存当前编辑页到工作区", self)
        act_save_tab.setShortcut(QKeySequence("Ctrl+S"))
        act_save_tab.setStatusTip("保存当前打开的文本或表格编辑页到工作区")
        act_save_tab.triggered.connect(self._on_save_active_tab)
        file_menu.addAction(act_save_tab)

        file_menu.addSeparator()

        act_quit = QAction("退出", self)
        act_quit.triggered.connect(QApplication.instance().quit)  # type: ignore[union-attr]
        file_menu.addAction(act_quit)

        ws_menu = bar.addMenu("工作空间")
        ws_menu.addAction("新建工作空间…", self._on_new_workspace)
        ws_menu.addAction("切换工作空间…", self._on_switch_workspace)
        ws_menu.addAction("删除当前工作空间…", self._on_delete_workspace)
        ws_menu.addSeparator()
        ws_menu.addAction("导出工作空间备份…", self._on_export_workspace_backup)
        ws_menu.addAction("导入工作空间备份…", self._on_import_workspace_backup)

        settings_menu = bar.addMenu("设置")
        settings_menu.addAction("系统名称配置", self._on_system_name_settings)
        settings_menu.addAction("导航面板设置…", self._on_navigation_panel_settings)
        settings_menu.addSeparator()
        settings_menu.addAction("文件冲突设置…", self._on_file_conflict_settings)
        settings_menu.addAction("模板库设置", self._on_template_library_settings)
        settings_menu.addAction("转换为双层 PDF 设置…", self._on_double_pdf_settings)
        settings_menu.addAction("有效期标识字符设置", self._on_validity_period_settings)
        settings_menu.addAction("Excel 变量求解规则…", self._on_excel_goal_seek_settings)
        settings_menu.addSeparator()
        settings_menu.addAction("导出文件设置…", self._on_preferences)

        help_menu = bar.addMenu("帮助")
        help_menu.addAction("关于 FX…", self._on_about)

    def _apply_main_window_title(self, *, workspace_display: str | None = None) -> None:
        """按当前系统名称与工作空间名刷新主窗口标题与导航面板。"""
        binding = getattr(self, "_binding", None)
        if workspace_display is None and binding is not None:
            workspace_display = self._workspace_display_name()
        title = read_system_title()
        subtitle = read_navigation_subtitle()
        self.setWindowTitle(format_main_window_title(system_title=title, workspace_display=workspace_display))
        tabs = getattr(self, "_tabs", None)
        if tabs is None:
            return
        for i in range(tabs.count()):
            w = tabs.widget(i)
            if isinstance(w, (NavigationPanelTab, WelcomeTab)):
                w.set_system_title(title)
                w.set_navigation_subtitle(subtitle)

    def _refresh_navigation_panel_actions(self) -> None:
        """导航面板设置保存后重建快捷卡片。"""
        tabs = getattr(self, "_tabs", None)
        if tabs is None:
            return
        for i in range(tabs.count()):
            w = tabs.widget(i)
            if isinstance(w, (NavigationPanelTab, WelcomeTab)):
                w.rebuild_actions()

    def _on_navigation_panel_settings(self) -> None:
        if NavigationPanelSettingsDialog(self).exec():
            self._refresh_navigation_panel_actions()
            self._on_app_status_message("已保存导航面板设置", 2500)

    def _on_system_name_settings(self) -> None:
        """打开系统显示名称配置。"""
        if SystemNameSettingsDialog(self).exec():
            self._apply_main_window_title()
            self._on_app_status_message("已保存系统名称", 2500)

    def _on_preferences(self) -> None:
        """打开导出文件设置（本机另存为行为等）。"""
        if PreferencesDialog(self).exec():
            self._on_app_status_message("已保存导出文件设置", 2500)

    def _on_file_conflict_settings(self) -> None:
        """打开单独的文件冲突策略设置。"""
        if FileConflictSettingsDialog(self).exec():
            self._on_app_status_message("已保存文件冲突设置", 2500)

    def _on_template_library_settings(self) -> None:
        """打开应用级模板库管理（增删改模板文件）。"""
        TemplateLibraryDialog(self).exec()

    def _on_double_pdf_settings(self) -> None:
        """打开转换为双层 PDF 参数设置。"""
        if DoublePdfSettingsDialog(self).exec():
            self._on_app_status_message("已保存转换为双层 PDF 设置", 2500)

    def _on_validity_period_settings(self) -> None:
        """打开数据表「终止日期」整行底色相关全局设置。"""
        if ValidityPeriodSettingsDialog(self).exec():
            self._refresh_all_spreadsheet_validity_highlights()
            self._on_app_status_message("已保存数据表有效期行底色设置", 2500)

    def _refresh_all_spreadsheet_validity_highlights(self) -> None:
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if isinstance(w, SpreadsheetTab):
                w.refresh_validity_row_highlight()

    def _on_excel_goal_seek_settings(self) -> None:
        """打开 Excel 单变量求解（Goal Seek）全局正则规则设置。"""
        if ExcelGoalSeekSettingsDialog(self).exec():
            self._refresh_all_spreadsheet_goal_seek_ui()
            self._on_app_status_message("已保存 Excel 变量求解规则", 2500)

    def _refresh_all_spreadsheet_goal_seek_ui(self) -> None:
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if isinstance(w, SpreadsheetTab):
                w.refresh_goal_seek_ui()

    def _build_toolbar(self) -> None:
        """快捷入口：与导航面板/菜单能力对应的常用操作。"""
        from fx.ui.icons import Icons

        tb = QToolBar("主工具栏", self)
        tb.setObjectName("MainToolBar")
        tb.setMovable(True)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        self._main_toolbar = tb

        a_imp = QAction(Icons.import_file(), "导入文件", self)
        a_imp.setToolTip("多选本机文件导入到当前树选中文件夹；未选文件夹时导入到工作空间根（Ctrl+Alt+I）")
        a_imp.triggered.connect(self._welcome_import_files)
        tb.addAction(a_imp)

        a_dir = QAction(Icons.import_folder(), "导入文件夹", self)
        a_dir.setToolTip("导入文件夹到当前树选中文件夹；未选文件夹时导入到工作空间根（Ctrl+Alt+F）")
        a_dir.triggered.connect(self._welcome_import_folder)
        tb.addAction(a_dir)

        a_data = QAction(Icons.data_file(), "导入数据", self)
        a_data.setToolTip("预览并导入数据文件（Ctrl+Alt+D）")
        a_data.triggered.connect(self._on_import_data)
        tb.addAction(a_data)

        tb.addSeparator()
        a_ref = QAction(Icons.refresh(), "刷新树", self)
        a_ref.setToolTip("重建左侧目录树（F5）")
        a_ref.triggered.connect(self.refresh_tree)
        tb.addAction(a_ref)

        tb.addSeparator()
        a_tasks = QAction(Icons.batch_generation_tasks(), "任务中心", self)
        a_tasks.setToolTip("打开任务中心（批量生成、Word 文件校验等任务的逐行/逐文件结果）")
        a_tasks.triggered.connect(self._open_generation_task_center_tab)
        tb.addAction(a_tasks)

        a_nav = QAction(Icons.navigation_panel(), "导航面板", self)
        a_nav.setToolTip("切换到导航面板页（快捷入口）")
        a_nav.triggered.connect(self._open_navigation_panel_tab)
        tb.addAction(a_nav)

        tb.addSeparator()
        self._workspace_filter_edit = QLineEdit(self)
        self._workspace_filter_edit.setObjectName("workspaceFilterEdit")
        self._workspace_filter_edit.setPlaceholderText("筛选工作空间文件…")
        self._workspace_filter_edit.setClearButtonEnabled(True)
        self._workspace_filter_edit.setFixedWidth(220)
        self._workspace_filter_edit.setToolTip("按名称筛选工作空间内文件与文件夹；回车打开筛选结果 Tab")
        self._workspace_filter_edit.returnPressed.connect(self._on_workspace_filter_submitted)
        self._workspace_filter_debounce = QTimer(self)
        self._workspace_filter_debounce.setSingleShot(True)
        self._workspace_filter_debounce.setInterval(250)
        self._workspace_filter_debounce.timeout.connect(self._on_workspace_filter_debounced)
        self._workspace_filter_edit.textChanged.connect(self._on_workspace_filter_text_changed)
        tb.addWidget(self._workspace_filter_edit)

    def _on_workspace_filter_text_changed(self, _text: str) -> None:
        self._workspace_filter_debounce.start()

    def _on_workspace_filter_debounced(self) -> None:
        query = self._workspace_filter_edit.text().strip()
        if not query:
            return
        self._open_workspace_filter_tab(query)

    def _on_workspace_filter_submitted(self) -> None:
        self._workspace_filter_debounce.stop()
        query = self._workspace_filter_edit.text().strip()
        if not query:
            self._status_bar.show_info("请输入筛选关键字", 2000)
            return
        self._open_workspace_filter_tab(query)

    def _open_workspace_filter_tab(self, query: str) -> None:
        """单例 Tab：列出工作空间内名称匹配的文件与文件夹。"""
        if self._binding is None:
            self._status_bar.show_info("请先打开工作空间", 2500)
            return
        tab_key = "fx_workspace_filter"
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == tab_key and isinstance(w, WorkspaceFilterTab):
                w.set_search_query(query)
                w.refresh_listing()
                self._tabs.setCurrentIndex(i)
                self._status_bar.show_info(f"筛选: {query}", 2000)
                return
        tab = WorkspaceFilterTab(
            self._binding.vfs(),
            self._file_icons,
            self,
            self._tabs,
            action_registry=self._action_registry,
            directory_visibility=get_directory_visibility_policy(),
        )
        tab.setProperty("fx_tab_key", tab_key)
        tab.set_search_query(query)
        self._tabs.addTab(tab, "筛选")
        self._tabs.setCurrentWidget(tab)
        self._status_bar.show_info(f"已打开筛选 Tab: {query}", 2500)

    def _open_navigation_panel_tab(self) -> None:
        """切换到导航面板 Tab（工作空间打开后始终存在）。"""
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and (
                isinstance(w, (NavigationPanelTab, WelcomeTab))
                or w.property("fx_tab_key") == "fx_navigation_panel"
            ):
                self._tabs.setCurrentIndex(i)
                return

    def _on_generation_task_finished_navigate(self, task_id: str, _result: object) -> None:
        """批量生成成功结束后打开任务中心并定位到该次任务。"""
        self._open_generation_task_center_tab(focus_task_id=task_id)

    def _on_generation_task_failed_navigate(self, task_id: str, _message: str) -> None:
        """批量生成失败后打开任务中心并定位到该次任务。"""
        self._open_generation_task_center_tab(focus_task_id=task_id)

    def _open_generation_task_center_tab(self, focus_task_id: str | None = None) -> None:
        """单例 Tab：列出数据表触发的批量 Word 生成任务；可选选中 ``focus_task_id``。"""
        tab_key = "fx_generation_task_center"
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == tab_key:
                self._tabs.setCurrentIndex(i)
                if focus_task_id is not None and isinstance(w, GenerationTaskCenterTab):
                    w.focus_task_by_id(focus_task_id)
                return
        tab = GenerationTaskCenterTab(self._generation_task_center, self)
        tab.setProperty("fx_tab_key", tab_key)
        idx = self._tabs.addTab(tab, "任务中心")
        self._tabs.setCurrentIndex(idx)
        if focus_task_id is not None:
            tab.focus_task_by_id(focus_task_id)

    def _restore_layout_state(self) -> None:
        """从 QSettings 恢复窗口几何与分割条比例。"""
        s = QSettings()
        g = s.value("main_window/geometry")
        if g is not None:
            self.restoreGeometry(g)
        st = s.value("main_window/splitter_state")
        if st is not None:
            self._splitter.restoreState(st)
        else:
            self._splitter.setSizes([320, 880])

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
            f"<p>版本 <b>{ver}</b> · PySide6 · SQLModel</p>"
            "<p>目录树、多工作空间、文档预览、Excel 工作表树、文档合并与导出等。</p>",
        )

    def _attach_tree_context_menu(self) -> None:
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_tree_context_menu)

    def _attach_tree_header_context_menu(self) -> None:
        """表头（工作空间名）右键：全部展开 / 全部折叠。"""
        hdr = self._tree.header()
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(self._on_tree_header_context_menu)

    def _on_tree_header_context_menu(self, pos) -> None:
        if self._model is None:
            return
        hdr = self._tree.header()
        menu = QMenu(self)
        act_expand = QAction("全部展开", self)
        act_expand.triggered.connect(self._tree_expand_all)
        act_collapse = QAction("全部折叠", self)
        act_collapse.triggered.connect(self._tree_collapse_all)
        menu.addAction(act_expand)
        menu.addAction(act_collapse)
        menu.exec(hdr.mapToGlobal(pos))

    def _tree_expand_all(self) -> None:
        if self._model is not None:
            self._tree.expandAll()

    def _tree_collapse_all(self) -> None:
        if self._model is not None:
            self._tree.collapseAll()

    def _tree_context_dtos(self, vfs: VirtualFsService, indexes: list) -> list[NodeDTO]:
        """树索引导出 VFS 节点；虚拟 Excel 工作表行解析为其工作簿（同一工作簿去重）。"""
        if self._model is None:
            return []
        seen: set[str] = set()
        out: list[NodeDTO] = []
        for idx in indexes:
            if not idx.isValid():
                continue
            sh = self._model.excel_sheet_from_index(idx)
            if sh is not None:
                wb_id, _ = sh
                if wb_id not in seen:
                    n = vfs.get(wb_id)
                    if n is not None:
                        out.append(n)
                        seen.add(wb_id)
                continue
            nid = self._model.node_id_from_index(idx)
            if nid is None or nid in seen:
                continue
            n = vfs.get(nid)
            if n is not None:
                out.append(n)
                seen.add(nid)
        return out

    def _on_tree_context_menu(self, pos) -> None:
        index = self._tree.indexAt(pos)
        if self._binding is None or self._model is None:
            return
        vfs = self._binding.vfs()
        nodes: list[NodeDTO] = []
        if index.isValid():
            selected = list(self._tree.selectionModel().selectedRows())
            nodes = self._tree_context_dtos(vfs, selected)
            if not nodes:
                nodes = self._tree_context_dtos(vfs, [index])
        if not nodes:
            pnode = vfs.get(ROOT_NODE_ID)
            if pnode is not None:
                nodes.append(pnode)
        m = QMenu(self)
        ctx = ActionContext(vfs=vfs, host=self, selected_nodes=nodes)
        self._action_registry.populate_menu(m, ctx)

        m.exec(self._tree.mapToGlobal(pos))

    def _is_word_file_node_id(self, node_id: str) -> bool:
        """是否为 Word 文档文件节点（``.doc`` / ``.docx``）。"""
        if self._binding is None:
            return False
        node = self._binding.vfs().get(node_id)
        if node is None or not node.is_file:
            return False
        lower = node.name.lower()
        return lower.endswith(".docx") or lower.endswith(".doc")

    def _on_tree_clicked(self, index) -> None:
        if not index.isValid():
            return
        # 扩展多选（Ctrl/Shift，macOS 上 Command）时不应触发「单击打开」
        mods = QApplication.keyboardModifiers()
        if mods & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.MetaModifier
        ):
            self._tree_open_timer.stop()
            self._pending_tree_open_target = None
            return
        if self._model is None:
            return
        sh = self._model.excel_sheet_from_index(index)
        if sh is not None:
            wb_id, sheet_name = sh
            self._pending_tree_open_target = ("sheet", wb_id, sheet_name)
        else:
            nid = self._model.node_id_from_index(index)
            if nid is None:
                self._tree_open_timer.stop()
                self._pending_tree_open_target = None
                return
            if self._is_word_file_node_id(nid):
                self._tree_open_timer.stop()
                self._pending_tree_open_target = None
                return
            self._pending_tree_open_target = ("node", nid)
        self._tree_open_timer.start()

    def _on_tree_double_clicked(self, index: QModelIndex) -> None:
        """双击打开：Word 文档仅双击时走系统关联程序（单击仅选中）。"""
        if not index.isValid() or self._model is None:
            return
        self._tree_open_timer.stop()
        self._pending_tree_open_target = None
        sh = self._model.excel_sheet_from_index(index)
        if sh is not None:
            wb_id, sheet_name = sh
            self._open_or_focus_excel_sheet_tab(wb_id, sheet_name)
            return
        nid = self._model.node_id_from_index(index)
        if nid is None:
            return
        if self._is_word_file_node_id(nid):
            self.open_tree_node(nid)

    def _flush_debounced_tree_open(self) -> None:
        target = self._pending_tree_open_target
        self._pending_tree_open_target = None
        if target is None or self._model is None:
            return
        if target[0] == "sheet" and len(target) == 3:
            _, wb_id, sheet_name = target
            self._open_or_focus_excel_sheet_tab(wb_id, sheet_name)
            return
        if target[0] != "node" or len(target) != 2:
            return
        _, nid = target
        self.open_tree_node(nid)

    def reveal_tree_node(self, node_id: str, *, open_node: bool = True) -> None:
        """
        在左侧树中展开祖先文件夹、选中并滚动到 ``node_id``；可选再打开该节点（预览/浏览 Tab）。

        供任务中心等从虚拟路径定位到树节点。
        """
        if self._model is None:
            if open_node:
                self.open_tree_node(node_id)
            return
        idx = self._model.index_for_node_id(node_id)
        if not idx.isValid():
            if open_node:
                self.open_tree_node(node_id)
            return
        parent = idx.parent()
        while parent.isValid():
            self._tree.expand(parent)
            parent = parent.parent()
        self._tree.setCurrentIndex(idx)
        self._tree.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtCenter)
        sm = self._tree.selectionModel()
        if sm is not None:
            sm.select(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
        if open_node:
            self.open_tree_node(node_id)

    def open_tree_node(self, node_id: str) -> None:
        """
        树或文件夹表触发：文件夹打开浏览 Tab；文件先查特殊预览注册，否则系统默认打开。
        """
        if self._binding is None or self._model is None:
            return
        vfs = self._binding.vfs()
        node = vfs.get(node_id)
        if node is None:
            return
        if node.is_folder:
            self._open_or_focus_folder_tab(node_id)
            return
        ctx = TabOpenContext(node_id=node_id, node=node, vfs=vfs, host=self)
        prov = self._special_tabs.resolve(ctx)
        if prov is not None:
            self._open_or_focus_special_tab(ctx, prov)
            return
        self._open_file_with_system_default(node_id)

    def _tab_key_folder(self, folder_id: str) -> str:
        return f"folder:{folder_id}"

    def _tab_key_preview(self, node_id: str) -> str:
        return f"preview:{node_id}"

    def _open_or_focus_excel_sheet_tab(self, workbook_id: str, sheet_name: str) -> None:
        """
        树中虚拟 sheet 行：打开工作簿并定位到指定工作表。

        若已存在同一文件的预览 Tab，则通过 :meth:`replace_spreadsheet_preview_sheet`
        用**新 Tab 实例**切换表（保留 ``fx_tab_key``），避免在同一 ``QTableView`` 上残留列宽记忆。
        """
        assert self._binding is not None
        vfs = self._binding.vfs()
        key = self._tab_key_preview(workbook_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == key and isinstance(w, SpreadsheetTab):
                if w.node_id == workbook_id and w.focus_sheet(sheet_name):
                    self._tabs.setCurrentIndex(i)
                    node = vfs.get(workbook_id)
                    base = node.name if node is not None else workbook_id
                    self._status_bar.show_info(f"已切换工作表: {base} — {sheet_name}", 2000)
                    return
        tab = SpreadsheetTab(
            workbook_id,
            vfs,
            self,
            self._tabs,
            initial_sheet_name=sheet_name,
        )
        tab.setProperty("fx_tab_key", key)
        node = vfs.get(workbook_id)
        base = node.name if node is not None else workbook_id
        self._tabs.addTab(tab, base)
        self._tabs.setCurrentWidget(tab)
        self._status_bar.show_info(f"已打开: {base} — {sheet_name}", 2000)

    def replace_spreadsheet_preview_sheet(self, old: SpreadsheetTab, sheet_name: str) -> None:
        """
        用新的 :class:`~fx.ui.tabs.spreadsheet_tab.SpreadsheetTab` 替换当前预览页并加载指定工作表。

        与在同一 ``QTableView`` 上反复 ``_load_sheet`` 相比，列宽与表头状态不会跨表「串味」。
        """
        assert self._binding is not None
        if (
            old._fx_last_committed_sheet == sheet_name
            and old._model.rowCount() > 0
            and old._sheet_combo.currentText() == sheet_name
        ):
            return
        if old._batch_worker is not None and old._batch_worker.isRunning():
            QMessageBox.information(
                self,
                "请稍候",
                "批量 Word 生成进行中，请待任务完成或取消后再切换工作表。",
            )
            self._revert_spreadsheet_sheet_combo(old)
            return
        idx = self._tabs.indexOf(old)
        if idx < 0:
            return
        vfs = self._binding.vfs()
        node_id = old.node_id
        tab_key = old.property("fx_tab_key")
        file_fmt = old._file_format
        file_name = old._file_name
        pinned = old.is_workbook_sheet_pinned()
        self._prepare_tab_widget_for_removal(old)
        self._tabs.removeTab(idx)
        old.deleteLater()

        if pinned:
            new_tab = SpreadsheetTab(
                node_id,
                vfs,
                self,
                self._tabs,
                initial_sheet_name=sheet_name,
            )
        else:
            new_tab = SpreadsheetTab(
                node_id,
                vfs,
                self,
                self._tabs,
                preferred_sheet=sheet_name,
            )
        if tab_key is not None:
            new_tab.setProperty("fx_tab_key", tab_key)
        if file_fmt in {".xlsx", ".xlsm"}:
            new_label = f"{Path(file_name).name} — {sheet_name}"
        else:
            new_label = Path(file_name).name
        self._tabs.insertTab(idx, new_tab, new_label)
        self._tabs.setCurrentIndex(idx)

    def _revert_spreadsheet_sheet_combo(self, old: SpreadsheetTab) -> None:
        """批量任务阻止切换表时，将工作表下拉框恢复到当前已提交的工作表。"""
        target = old._fx_last_committed_sheet or old.property("fx_sheet_name") or ""
        if not isinstance(target, str) or not target.strip():
            return
        i = old._sheet_combo.findText(target)
        if i < 0:
            return
        old._sheet_combo.blockSignals(True)
        old._sheet_combo.setCurrentIndex(i)
        old._sheet_combo.blockSignals(False)

    def _folder_tab_title(self, folder_id: str) -> str:
        if folder_id == ROOT_NODE_ID:
            return "工作空间"
        n = self._binding.vfs().get(folder_id) if self._binding is not None else None
        return n.name if n is not None else folder_id

    def _open_or_focus_folder_tab(self, folder_id: str) -> None:
        assert self._binding is not None
        key = self._tab_key_folder(folder_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == key:
                self._tabs.setCurrentIndex(i)
                if isinstance(w, FolderBrowseTab):
                    w.refresh_listing()
                return
        tab = FolderBrowseTab(
            folder_id,
            self._binding.vfs(),
            self._file_icons,
            self,
            self._tabs,
            action_registry=self._action_registry,
            directory_visibility=get_directory_visibility_policy(),
        )
        tab.setProperty("fx_tab_key", key)
        tab.navigated.connect(lambda fid, title, t=tab: self._on_folder_tab_navigated(t, fid, title))
        title = self._folder_tab_title(folder_id)
        self._tabs.addTab(tab, title)
        self._tabs.setCurrentWidget(tab)
        self._status_bar.show_info(f"已打开文件夹: {title}", 2500)

    def _on_folder_tab_navigated(self, tab: FolderBrowseTab, folder_id: str, title: str) -> None:
        tab.setProperty("fx_tab_key", self._tab_key_folder(folder_id))
        idx = self._tabs.indexOf(tab)
        if idx >= 0:
            self._tabs.setTabText(idx, title)

    def _open_or_focus_special_tab(self, ctx: TabOpenContext, prov) -> None:
        key = self._tab_key_preview(ctx.node_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is not None and w.property("fx_tab_key") == key:
                self._tabs.setCurrentIndex(i)
                return
        widget = prov.create_tab(ctx)
        widget.setProperty("fx_tab_key", key)
        label = ctx.node.name
        self._tabs.addTab(widget, label)
        self._tabs.setCurrentWidget(widget)
        self._status_bar.show_info(f"已打开: {label}", 2000)

    def _open_file_with_system_default(self, node_id: str) -> None:
        if self._binding is None:
            return
        vfs = self._binding.vfs()
        node = vfs.get(node_id)
        if node is None or not node.is_file:
            return
        try:
            data = vfs.read_file_bytes(node_id)
            tmp = write_temp_copy(node.name, data)
            open_local_default(tmp)
            self.register_external_temp_open(node_id, tmp)
        except OSError as e:
            QMessageBox.warning(self, "打开失败", str(e))
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", str(e))

    def _refresh_folder_tabs_listing(self) -> None:
        logger.debug("_refresh_folder_tabs_listing: tab_count={}", self._tabs.count())
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if isinstance(w, FolderBrowseTab) and not isinstance(w, WorkspaceFilterTab):
                logger.debug(
                    "_refresh_folder_tabs_listing: refreshing folder tab index={} folder_id={}",
                    i,
                    w.folder_id,
                )
                w.refresh_listing()
            elif isinstance(w, WorkspaceFilterTab):
                w.refresh_listing()

    # -- tabs --
    def _find_tab_index_for_node(self, node_id: str) -> int:
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if isinstance(w, TextEditorTab) and w.node_id == node_id:
                return i
        return -1

    def _on_tab_close_requested(self, idx: int) -> None:
        w = self._tabs.widget(idx)
        if isinstance(w, WelcomeTab):
            return
        if isinstance(w, TextEditorTab) and w.is_dirty:
            r = QMessageBox.question(
                self,
                "未保存",
                "是否保存更改？",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if r == QMessageBox.StandardButton.Cancel:
                return
            if r == QMessageBox.StandardButton.Save:
                w.save()
        if isinstance(w, SpreadsheetTab) and w.is_dirty:
            r = QMessageBox.question(
                self,
                "未保存",
                "表格有未保存更改，是否保存？",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if r == QMessageBox.StandardButton.Cancel:
                return
            if r == QMessageBox.StandardButton.Save:
                w.save()
        self._tabs.removeTab(idx)
        if w is not None:
            self._prepare_tab_widget_for_removal(w)
            w.deleteLater()

    def _on_save_active_tab(self) -> None:
        w = self._tabs.currentWidget()
        if isinstance(w, TextEditorTab):
            try:
                w.save()
                self._after_file_maybe_workbook_refresh(w.node_id)
                self._status_bar.show_info("已保存当前编辑页到工作区", 2500)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "保存失败", str(e))
            return
        if isinstance(w, SpreadsheetTab):
            try:
                w.save()
                self._after_file_maybe_workbook_refresh(w.node_id)
            except Exception as e:  # noqa: BLE001
                QMessageBox.warning(self, "保存失败", str(e))

    def _after_file_maybe_workbook_refresh(self, node_id: str) -> None:
        """保存文本后若节点为 Excel 工作簿，刷新树中虚拟 sheet 列表缓存。"""
        if self._model is None or self._binding is None:
            return
        node = self._binding.vfs().get(node_id)
        if node is not None and is_workbook_filename(node.name):
            self._model.notify_workbook_bytes_changed(node_id)

    # -- workspace slots --
    def _on_new_workspace(self) -> None:
        name, ok = QInputDialog.getText(self, "新建工作空间", "显示名称:")
        if not ok or not name.strip():
            return
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            dto = self._registry.create_workspace(s, name.strip())
        self._open_workspace(dto.id)

    def _on_switch_workspace(self) -> None:
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            items = self._registry.list_workspaces(s)
        dlg = QDialog(self)
        dlg.setWindowTitle("切换工作空间")
        lay = QVBoxLayout(dlg)
        lw = QListWidget(dlg)
        for it in items:
            lw.addItem(f"{it.name}  ({it.id})")
        lay.addWidget(lw)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        lay.addWidget(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        row = lw.currentRow()
        if row < 0 or row >= len(items):
            return
        self._open_workspace(items[row].id)

    def _on_delete_workspace(self) -> None:
        if QMessageBox.question(self, "确认", "删除当前工作空间（磁盘目录与注册表）？") != QMessageBox.StandardButton.Yes:
            return
        wid = self._workspace_id
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            root = self._registry.delete_workspace_record(s, wid)
        if root is not None and root.is_dir():
            import shutil

            shutil.rmtree(root, ignore_errors=True)
        # 切换到任意剩余
        with Session(registry_engine(self._app_paths.app_data_dir)) as s:
            rest = self._registry.list_workspaces(s)
        if not rest:
            with Session(registry_engine(self._app_paths.app_data_dir)) as s:
                dto = self._registry.create_workspace(s, DEFAULT_WORKSPACE_DISPLAY_NAME)
            self._open_workspace(dto.id)
        else:
            self._open_workspace(rest[0].id)

    def _workspace_archive_busy(self) -> bool:
        w = self._workspace_archive_worker
        return w is not None and w.isRunning()

    def _finalize_workspace_archive_worker(self, worker: QThread) -> None:
        if self._workspace_archive_worker is worker:
            self._workspace_archive_worker = None
        worker.deleteLater()

    def _create_modal_archive_progress(self, window_title: str, message: str) -> QProgressDialog:
        """
        阻塞型任务用进度框：应用程序级模态，完成前用户不能操作主窗口其它区域。

        与可在后台继续操作的「状态栏任务」（如本地文件导入、Word 转 PDF）区分。
        """
        dlg = QProgressDialog(message, "", 0, 0, self)
        dlg.setWindowTitle(window_title)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.setMinimumDuration(0)
        dlg.setCancelButton(None)
        dlg.setMinimumWidth(420)
        dlg.setAutoClose(True)
        dlg.setAutoReset(True)
        return dlg

    def _on_export_workspace_backup(self) -> None:
        if self._binding is None:
            self._on_app_status_message("请先打开工作空间", 3500)
            return
        if self._workspace_archive_busy():
            QMessageBox.information(
                self,
                "请稍候",
                "工作空间备份任务正在进行，请完成后重试。",
            )
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出工作空间备份",
            str(Path.home() / f"{self._workspace_display_name()}备份{WORKSPACE_ARCHIVE_EXTENSION}"),
            WORKSPACE_ARCHIVE_FILE_FILTER,
        )
        if not path:
            return
        p = Path(path)
        if p.suffix.lower() not in (".zip", WORKSPACE_ARCHIVE_EXTENSION):
            p = p.with_suffix(WORKSPACE_ARCHIVE_EXTENSION)

        progress = self._create_modal_archive_progress(
            "导出工作空间备份",
            "正在打包工作空间备份，完成前请勿操作主界面…",
        )
        worker = WorkspaceExportBackupWorker(self._workspace_root(), p, parent=self)
        self._workspace_archive_worker = worker

        def on_ok() -> None:
            QMessageBox.information(self, "完成", f"备份已保存：{p.name}")

        def on_fail(msg: str) -> None:
            QMessageBox.warning(self, "导出失败", f"{msg}\n{traceback.format_exc()}")

        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_fail)
        worker.finished.connect(lambda w=worker: self._finalize_workspace_archive_worker(w))
        worker.finished.connect(progress.close)

        progress.show()
        worker.start()

    def _on_import_workspace_backup(self) -> None:
        if self._workspace_archive_busy():
            QMessageBox.information(
                self,
                "请稍候",
                "工作空间备份任务正在进行，请完成后重试。",
            )
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择工作空间备份",
            str(Path.home()),
            WORKSPACE_ARCHIVE_FILE_FILTER,
        )
        if not path:
            return
        zip_path = Path(path)
        dlg = QDialog(self)
        dlg.setWindowTitle("导入工作空间备份")
        form = QFormLayout(dlg)
        name_edit = QLineEdit(zip_path.stem, dlg)
        form.addRow("新工作空间名称", name_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        display = name_edit.text().strip() or zip_path.stem

        progress = self._create_modal_archive_progress(
            "导入工作空间备份",
            "正在解压并注册工作空间，完成前请勿操作主界面…",
        )
        worker = WorkspaceImportBackupWorker(
            self._app_paths.app_data_dir,
            zip_path,
            display,
            parent=self,
        )
        self._workspace_archive_worker = worker

        def on_ok(dto: object) -> None:
            if not isinstance(dto, WorkspaceSummaryDTO):
                return
            self._open_workspace(dto.id)
            QMessageBox.information(self, "完成", f"已创建并切换到工作空间：{dto.name}")

        def on_fail(msg: str) -> None:
            QMessageBox.warning(self, "导入失败", msg)

        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_fail)
        worker.finished.connect(lambda w=worker: self._finalize_workspace_archive_worker(w))
        worker.finished.connect(progress.close)

        progress.show()
        worker.start()

    def register_external_temp_open(self, node_id: str, path: Path) -> None:
        """登记通过临时文件从系统关联程序打开的文件；保存后监听器将字节写回对应虚拟节点。"""
        self._temp_sync.register(node_id, path)

    def unregister_external_temp_path(self, path: Path) -> None:
        """临时文件删除前取消登记（例如预览 Tab 关闭）。"""
        self._temp_sync.unregister_path(path)

    def _on_external_temp_sync_requested(self, path_str: str, node_id: str) -> None:
        if self._binding is None:
            return
        p = Path(path_str)
        try:
            data = p.read_bytes()
        except PermissionError:
            self._temp_sync.retry_path(p)
            self._status_bar.show_info("外部文件正被占用，暂缓同步到工作区", 4000)
            return
        except OSError as e:
            self._status_bar.show_info(f"无法读取临时文件: {e}", 4000)
            return
        vfs = self._binding.vfs()
        try:
            vfs.write_file_bytes(node_id, data)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "同步失败", str(e))
            return
        self._refresh_open_tabs_for_node(node_id, source_path=p)
        self.notify_file_decoration_refresh(node_id)
        self._status_bar.show_info("已从关联程序保存同步到工作区", 3500)

    def _refresh_open_tabs_for_node(self, node_id: str, *, source_path: Path | None = None) -> None:
        """将已打开且对应该节点的 Tab 从 VFS 重新加载。"""
        assert self._binding is not None
        key = self._tab_key_preview(node_id)
        for i in range(self._tabs.count()):
            w = self._tabs.widget(i)
            if w is None:
                continue
            if w.property("fx_tab_key") == key:
                if isinstance(w, SpreadsheetTab):
                    w.reload_from_vfs()
                elif isinstance(w, DocxPreviewTab):
                    w.reload_from_vfs(source_path=source_path)
                elif isinstance(w, PdfPreviewTab):
                    w.reload_from_vfs(source_path=source_path)
            elif isinstance(w, TextEditorTab) and w.node_id == node_id:
                w.reload_from_vfs()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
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
            from fx.ui.worker_lifecycle import stop_qthread

            worker = self._import_worker
            assert worker is not None
            if not stop_qthread(worker, cooperative_ms=500, terminate_wait_ms=15_000):
                QMessageBox.warning(
                    self,
                    "无法退出",
                    "导入任务未在 15 秒内结束。\n请稍后再关闭窗口；若界面已无响应可结束进程（可能留下未提交的数据库状态）。",
                )
                event.ignore()
                return
            self._import_worker = None
            self._import_task_id = None
        if self._workspace_archive_worker is not None and self._workspace_archive_worker.isRunning():
            QMessageBox.information(
                self,
                "请稍候",
                "工作空间导入或导出尚未结束，请等待备份进度完成后关闭程序。",
            )
            event.ignore()
            return
        s = QSettings()
        s.setValue("main_window/geometry", self.saveGeometry())
        s.setValue("main_window/splitter_state", self._splitter.saveState())
        for i in range(self._tabs.count() - 1, -1, -1):
            self._on_tab_close_requested(i)
        if self._binding is not None:
            self._binding.close()
        self._temp_sync.shutdown()
        super().closeEvent(event)


def bootstrap_or_open_workspace(app_paths: AppPaths) -> str:
    """确保注册表存在并返回应打开的工作空间 id。"""
    reg = WorkspaceRegistryService(app_paths)
    reg.ensure_schema()
    active = reg.load_active_workspace_id()
    with Session(registry_engine(app_paths.app_data_dir)) as s:
        items = reg.list_workspaces(s)
        if active and any(x.id == active for x in items):
            return active
        if items:
            reg.save_active_workspace_id(items[0].id)
            return items[0].id
        dto = reg.create_workspace(s, DEFAULT_WORKSPACE_DISPLAY_NAME)
        reg.save_active_workspace_id(dto.id)
        return dto.id


def launch() -> None:
    import sys

    app = QApplication(sys.argv)
    app.setOrganizationName("FX")
    app.setApplicationName("VirtualFileWorkspace")
    apply_light_stylesheet(app)
    from fx.license_gate import ensure_license_for_startup

    if not ensure_license_for_startup():
        sys.exit(1)
    # app.setStyle("Fusion")  不要设置Fusion风格，会导致样式不生效
    translator = QTranslator(app)
    translations_dir = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    if translator.load("qtbase_zh_CN", translations_dir):
        app.installTranslator(translator)
        app._fx_qt_translator = translator  # type: ignore[attr-defined]
    # 在 MainWindow 之前用独立隐藏窗口预热 WebEngine，避免挂到主窗后再初始化导致合成闪烁。
    # from fx.ui.web_engine_preload import prewarm_web_engine_standalone_before_main_window
    # 注释，现在最新版本不用预加载webengine了
    # prewarm_web_engine_standalone_before_main_window(app)
    app_paths = AppPaths(get_app_data_dir())
    wid = bootstrap_or_open_workspace(app_paths)
    win = MainWindow(app_paths, wid)
    win.show()
    sys.exit(app.exec())


__all__ = ["MainWindow", "launch", "bootstrap_or_open_workspace"]
