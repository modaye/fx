"""DWG/DXF 内置预览与编辑：把 cad-editor 的画布嵌进 fx 页签。

## 数据流

虚拟文件系统里没有「本地路径」概念，而 ``cadcore`` 只接受本地文件路径，因此：

1. :class:`~fx.features.cad.presentation.document_load_worker.CadDocumentLoadWorker` 在后台把
   节点字节写成临时副本并解析（真实图纸约 660ms，不能占主线程）；
2. 主线程把文档句柄装进 ``CadCanvas``（``set_document`` 会立刻算视图变换，必须在主线程）；
3. 编辑后用 :meth:`save_to_vfs` 把成品写回节点——写回走 ``cadcore`` 自身的 DWG 写能力，
   不经过临时文件的再次解析。

## 编辑与撤销

画布自带命令面板（32 个命令）与撤销栈。文档被修改时置脏标记，关闭页签前提示保存，
避免用户画了半天却把结果丢掉。
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from fx.domain.scene_rules import FEATURE_GENERAL_PLAN_HINT
from fx.features.cad.application.api import (
    CadDocumentLoader,
    cad_bytes_digest,
    drop_cached_cad_document,
    remember_cad_document,
)
from fx.features.cad.presentation.canvas import create_cad_canvas, release_cad_canvas
from fx.features.crossing_net.application.api import (
    has_feature,
    inspect_crossing_scene,
    read_crossing_net_prefs,
    read_scene_rules,
    resolve_crossing_scene,
)
from fx.core.vfs.service import VirtualFsService
from fx.core.events.workspace_types import (
    NodeContentChanged,
    Origin,
    Topic,
)
from fx.presentation.adapters.qt_workspace_events import SubscriptionHandle
from fx.presentation.ports.host import HostShell, HostSignals
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.features.crossing_net.presentation.factory import create_crossing_net_panel
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.features.cad.presentation.document_load_worker import CadDocumentLoadWorker

#: 状态栏提示的默认显示时长（毫秒）。
_STATUS_TIMEOUT_MS = 5000


class DwgPreviewTab(QWidget):
    """
    虚拟文件节点的 DWG/DXF 预览与编辑页签。

    画布与命令面板来自 ``cad_editor``，本类只负责三件事：
    把字节变成画布能用的文档、把编辑结果写回虚拟文件、管理临时文件生命周期。
    """

    #: 文档已写回虚拟文件系统（参数为节点 id），供树刷新图标/大小。
    saved_to_vfs = Signal(str)

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: HostShell,
    ) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: HostSignals = host.signals
        self._loader = CadDocumentLoader(vfs)
        self._worker: CadDocumentLoadWorker | None = None
        self._canvas: QWidget | None = None
        self._crossing_panel: QWidget | None = None
        self._workbook_subscription: SubscriptionHandle | None = None
        """点位工作簿的内容订阅。页签销毁时随 owner 一起断开。"""
        self._scene_hint: QLabel | None = None
        self._dirty = False
        self._source_digest = ""
        self._load_seq = 0
        self._disposed = False
        """已 cleanup；用于拦截 ``QTimer.singleShot`` 延迟触发的加载。"""

        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node is not None else f"{self._node_id}.dwg"

        self._setup_ui()
        # 延后到事件循环启动后再读盘，避免构造 Tab 时同步阻塞主窗口。
        QTimer.singleShot(0, self._begin_load)

    # ------------------------------------------------------------------ UI

    @property
    def display_name(self) -> str:
        """页签标题用的文件名。"""
        return self._display_name

    @property
    def is_dirty(self) -> bool:
        """画布里的图纸是否已被修改且尚未写回。"""
        return self._dirty

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QStackedWidget(self)
        self._busy = BusyLoadingPanel(
            self._stack,
            title="正在加载图纸",
            subtitle="大图纸需要几秒钟；界面就绪后将自动显示。",
            show_bar=True,
        )
        self._stack.addWidget(self._busy)
        self._placeholder = QWidget(self._stack)
        self._stack.addWidget(self._placeholder)
        layout.addWidget(self._stack, 1)
        self._stack.setCurrentWidget(self._busy)
        self._maybe_attach_crossing_panel(layout)
        self._maybe_attach_scene_hint(outer)
        outer.addLayout(layout, 1)

    def _emit_status(self, message: str, timeout_ms: int = _STATUS_TIMEOUT_MS) -> None:
        """往状态栏发一条短消息。"""
        self._signals.status_message.emit(message, timeout_ms)

    def _maybe_attach_crossing_panel(self, layout: QHBoxLayout) -> None:
        """路径命中「跨越封网」规则时挂上右侧工具面板。"""
        prefs = read_crossing_net_prefs()
        context = resolve_crossing_scene(self._vfs, self._node_id, prefs)
        if context is None:
            return
        panel = create_crossing_net_panel(
            self._vfs,
            context,
            get_canvas=lambda: self._canvas,
            get_document=self._current_document,
            parent=self,
        )
        # 两列按钮要放下「855.790, 256.350」这类坐标，窄面板会裁掉首位数字。
        panel.setFixedWidth(448)
        # 分栏后单栏可能只有 240px；带封网面板的图纸至少要放下画布和这块面板。
        self.setMinimumWidth(448 + 240)
        panel.status.connect(self._emit_status)
        panel.result_saved.connect(self._on_crossing_result_saved)
        panel.working_document_ready.connect(self._on_crossing_working_document)
        panel.document_restored.connect(self._on_crossing_document_restored)
        panel.structure_changed.connect(self._on_crossing_structure_changed)
        panel.workbook_changed.connect(self._on_crossing_workbook_changed)
        panel.points_saved.connect(self._on_crossing_points_saved)
        self._crossing_panel = panel
        layout.addWidget(panel)
        # 外部（Excel）或其它页签改了点位工作簿：面板要丢掉缓存字节并按新内容刷新，
        # 否则下次拾取会把用户在 Excel 里的删除写回去。
        workbook = getattr(context, "data_workbook", None)
        if workbook is not None:
            host_events = getattr(self._host, "workspace_events", None)
            if host_events is not None:
                self._workbook_subscription = host_events.subscribe(
                    owner=self,
                    slot=self._on_workbook_content_changed,
                    topics={Topic.CONTENT},
                    node_ids={workbook.id},
                    ignore_origins={Origin.CAD_PICK},
                    coalesce_ms=250,
                )
            else:
                # 没有总线的宿主（旧接线、精简测试宿主）退回旧信号，行为不变。
                signal = getattr(self._signals, "external_content_changed", None)
                if signal is not None:
                    signal.connect(
                        lambda node_id, wb_id=workbook.id: self._on_legacy_workbook_touched(node_id, wb_id)
                    )

    def _on_workbook_content_changed(self, event: object) -> None:
        """点位工作簿内容变了：让面板丢掉缓存字节并按新内容刷新。"""
        panel = self._crossing_panel
        if panel is None or not isinstance(event, NodeContentChanged):
            return
        with contextlib.suppress(Exception):
            panel.on_workbook_changed_externally(event.generation)

    def _on_legacy_workbook_touched(self, node_id: str, workbook_id: str) -> None:
        """没有总线时的旧路径：只处理点位工作簿自己的改动。"""
        if node_id != workbook_id:
            return
        panel = self._crossing_panel
        if panel is None:
            return
        with contextlib.suppress(Exception):
            panel.on_workbook_changed_externally()

    def _maybe_attach_scene_hint(self, layout: QVBoxLayout) -> None:
        """未挂专用面板时给出场景提示：跨越封网未命中原因，或总平面轻量提示。"""
        if self._crossing_panel is not None:
            return
        prefs = read_crossing_net_prefs()
        inspected = inspect_crossing_scene(self._vfs, self._node_id, prefs)
        if inspected is not None:
            match, names = inspected
            if prefs.scene_folder_name in names and not match.matched:
                hint = QLabel(
                    "当前图纸在「{scene}」目录下，但未挂跨越封网工具：{reason}。"
                    "DXF 与 DWG 使用同一规则，路径需为「{scene} / 档号 / {source}|{result} / 图纸」。".format(
                        scene=prefs.scene_folder_name,
                        reason=match.reason,
                        source=prefs.source_folder_name,
                        result=prefs.result_folder_name,
                    )
                )
                hint.setWordWrap(True)
                hint.setStyleSheet(
                    "padding: 6px 10px; background: #f5f0e8; color: #5c4a32; border-bottom: 1px solid #e0d6c8;"
                )
                self._scene_hint = hint
                layout.addWidget(hint)
                return
        rules = read_scene_rules()
        if not has_feature(
            self._vfs,
            self._node_id,
            FEATURE_GENERAL_PLAN_HINT,
            rules,
        ):
            return
        hint = QLabel("总平面图场景已识别（通用规则）。平面布置专用工具可在后续版本启用。")
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "padding: 6px 10px; background: #f5f0e8; color: #5c4a32; border-bottom: 1px solid #e0d6c8;"
        )
        self._scene_hint = hint
        layout.addWidget(hint)

    def _current_document(self) -> Any | None:
        """当前画布上的 CAD 文档句柄。"""
        canvas = self._canvas
        if canvas is None:
            return None
        return getattr(canvas, "document", None)

    def _on_crossing_result_saved(self, node_id: str) -> None:
        """结果 DWG/Word 写入后刷新树装饰，并清除本页脏标记。"""
        self._dirty = False
        with contextlib.suppress(Exception):
            self._host.notify_file_decoration_refresh(node_id)
            self._host.notify_file_decoration_refresh(self._node_id)

    def _on_crossing_working_document(self, _document: Any) -> None:
        """已切换到初始图工作副本：置脏，但禁止误写回初始节点。"""
        self._dirty = True
        self._emit_status("已进入初始图工作副本，请「保存到结果」落盘")

    def _on_crossing_document_restored(self) -> None:
        """画布已切回打开时的图纸。没有写回，页签不再算未保存。"""
        self._dirty = False
        self._emit_status("已恢复原始图纸")

    def _on_crossing_structure_changed(self) -> None:
        """按表建档 / 档号重命名后刷新左侧目录树。"""
        with contextlib.suppress(Exception):
            self._host.refresh_tree()

    def _on_crossing_points_saved(self, node_id: str, table: object) -> None:
        """先把新坐标画到已打开的点位表上，避免大表重读期间看起来像没保存。"""
        docs = getattr(self._host, "document_area", None)
        refresh = getattr(docs, "refresh_spreadsheet_tabs", None)
        if not callable(refresh):
            return
        with contextlib.suppress(Exception):
            refresh(lambda tab: tab.apply_crossing_points(node_id, table))

    def _on_crossing_workbook_changed(self, node_id: str) -> None:
        """点位写入后刷新已打开的表格页。

        有总线时由总线发布，表格订阅方按 ``cad_pick`` 忽略并走就地改格子；
        没有总线的宿主退回旧信号，保持原行为。
        """
        host_events = getattr(self._host, "workspace_events", None)
        if host_events is None:
            signal = getattr(self._signals, "external_content_changed", None)
            if signal is not None:
                with contextlib.suppress(Exception):
                    signal.emit(node_id)
            return
        with contextlib.suppress(Exception):
            self._host.notify_file_decoration_refresh(node_id)

    # ------------------------------------------------------------ 加载流程

    def _begin_load(self) -> None:
        """启动后台加载。已释放的页签不再加载，避免延迟触发起线程。"""
        if self._disposed:
            return
        self._load_seq += 1
        seq = self._load_seq
        try:
            payload = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"无法读取图纸：{exc}")
            return
        worker = CadDocumentLoadWorker(
            self._vfs,
            self._node_id,
            self._display_name,
            self._loader,
            self,
            data=payload,
        )
        self._worker = worker
        worker.finished_ok.connect(lambda doc, path, s=seq, w=worker: self._on_loaded(doc, path, s, w.source_digest))
        worker.failed.connect(lambda msg, s=seq: self._on_failed(msg, s))
        worker.finished.connect(self._on_worker_finished)
        attach_task_worker(self, worker, name="加载 CAD 图纸", workspace_bound=True)
        worker.start()

    def _on_loaded(self, document: Any, local_path: str, seq: int, digest: str = "") -> None:
        """后台解析完成：在主线程把文档装进画布。"""
        if seq != self._load_seq or document is None:
            return
        del local_path  # 临时文件由 loader 统一管理，这里只需要文档句柄
        self._source_digest = digest

        previous = self._canvas
        self._canvas = None
        if previous is not None:
            release_cad_canvas(previous)

        canvas = self._create_canvas()
        if canvas is None:
            self._show_error("缺少 cad_editor 画布组件，无法显示图纸。")
            return

        # 必须先挂到 stack 并显示，再 set_document。
        # CadCanvas.set_document 会立刻按当前控件宽高做 zoom_to_extents；
        # 未布局时宽高为 0，会按 1×1 像素适配，图就缩成画面中心的小点。
        # FX 并不持久化缩放；这是打开时序问题，不是「记住了上次缩放」。
        self._canvas = canvas
        self._stack.insertWidget(1, canvas)
        self._stack.setCurrentWidget(canvas)
        canvas.document_modified.connect(self._on_document_modified)  # type: ignore[attr-defined]

        try:
            canvas.set_document(document)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            logger.exception("CAD 文档装入画布失败: node_id={}", self._node_id)
            self._show_error(f"无法显示图纸：{type(exc).__name__}")
            return

        # 本帧布局可能尚未算出真实尺寸，下一事件循环再按主簇适配一次。
        QTimer.singleShot(0, lambda c=canvas, s=seq: self._refit_canvas_after_layout(c, s))
        self._emit_status(f"已打开图纸 {self._display_name}")

    def _refit_canvas_after_layout(self, canvas: QWidget, seq: int) -> None:
        """布局完成后按主体簇重新适配视口，避免打开时缩成小图。"""
        if seq != self._load_seq or self._disposed or self._canvas is not canvas:
            return
        zoom = getattr(canvas, "zoom_to_extents", None)
        if not callable(zoom):
            return
        with contextlib.suppress(Exception):
            zoom("cluster")

    def _create_canvas(self) -> QWidget | None:
        """构造 CAD 画布（带浮动命令面板，支持编辑）。"""
        canvas = create_cad_canvas(self._stack, with_palette=True)
        if canvas is None:
            logger.warning("cad_editor 不可用，无法构造图纸画布")
        return canvas

    def _on_failed(self, message: str, seq: int) -> None:
        if seq != self._load_seq:
            return
        self._show_error(message)

    def _on_worker_finished(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()

    def _show_error(self, message: str) -> None:
        """加载失败：切到占位页并提示，避免页签空白无反馈。"""
        self._stack.setCurrentWidget(self._placeholder)
        self._emit_status(message, 8000)
        QMessageBox.warning(self, "打开图纸失败", message)

    def _on_document_modified(self) -> None:
        """画布报告文档已修改：置脏标记。"""
        self._dirty = True

    # ------------------------------------------------------------ 写回虚拟文件

    def save_to_vfs(self) -> bool:
        """
        把当前图纸写回虚拟文件系统节点。

        返回是否写回成功；未加载完成或文档为空时返回 ``False``。
        若当前是跨越封网「初始图工作副本」，拒绝覆盖初始文件，引导保存到结果。
        保存前重读节点字节，SHA256 与打开时摘要不同则拒绝覆盖。
        """
        panel = self._crossing_panel
        if panel is not None and getattr(panel, "working_from_clone", False):
            QMessageBox.warning(
                self,
                "请勿覆盖初始图",
                "当前图纸是初始图的工作副本。\n"
                "请使用右侧「保存到结果」或「保存到 Word」写入结果目录，"
                "不要把封网实体写回初始文件。",
            )
            return False

        canvas = self._canvas
        document = getattr(canvas, "document", None) if canvas is not None else None
        if document is None:
            return False

        if not self._source_matches_workspace():
            return False

        path: Path | None = None
        try:
            path = self._loader.materialize(self._node_id, self._display_name)
            document.save(str(path))
            data = path.read_bytes()
            self._vfs.write_file_bytes(self._node_id, data)
            if self._source_digest:
                drop_cached_cad_document(self._source_digest)
            self._source_digest = cad_bytes_digest(data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("CAD 图纸写回失败: node_id={}", self._node_id)
            QMessageBox.critical(
                self,
                "保存失败",
                f"无法把图纸写回工作区：{type(exc).__name__}: {exc}",
            )
            return False

        self._dirty = False
        self._emit_status(f"已保存 {self._display_name}")
        self.saved_to_vfs.emit(self._node_id)
        with contextlib.suppress(Exception):
            self._host.notify_file_decoration_refresh(self._node_id)
        return True

    def _source_matches_workspace(self) -> bool:
        """
        保存前核对工作区节点是否仍是打开时的那份字节。

        重读失败或摘要已变时提示并返回 ``False``，调用方不得继续写入。
        用户确认重新加载后，按当前节点内容重新打开图纸。
        """
        try:
            current = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("CAD 保存前重读图纸失败: node_id={}", self._node_id)
            QMessageBox.critical(
                self,
                "保存失败",
                f"无法重新读取图纸以确认是否被更新：{type(exc).__name__}: {exc}",
            )
            return False

        if cad_bytes_digest(current) == self._source_digest:
            return True

        choice = QMessageBox.question(
            self,
            "图纸已被更新",
            f"图纸「{self._display_name}」在打开后已被更新。\n"
            "为避免覆盖新内容，本次保存已取消。\n"
            "是否放弃当前编辑并重新加载？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if choice == QMessageBox.StandardButton.Yes:
            self._reload_from_vfs()
        return False

    def _reload_from_vfs(self) -> None:
        """丢掉当前画布与脏标记，按工作区最新字节重新加载。"""
        canvas = self._canvas
        self._canvas = None
        if canvas is not None:
            release_cad_canvas(canvas)
        # 加载器会复用已落盘的临时副本；不先释放就会按打开时的旧字节重载。
        self._loader.release(self._node_id)
        self._dirty = False
        self._source_digest = ""
        self._stack.setCurrentWidget(self._busy)
        self._begin_load()

    # ---------------------------------------------------------------- 生命周期

    def request_close(self) -> bool:
        """
        页签即将关闭：有未保存修改时询问，返回是否可以关闭。

        宿主在真正移除页签前调用；返回 ``False`` 表示用户选择留下。
        """
        if not self._dirty:
            return True
        choice = QMessageBox.question(
            self,
            "未保存的修改",
            f"图纸「{self._display_name}」有未保存的修改，是否保存后关闭？",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Save:
            panel = self._crossing_panel
            if panel is not None and getattr(panel, "working_from_clone", False):
                return panel.save_working_copy()
            return self.save_to_vfs()
        return True

    def prepare_destroy(self) -> None:
        """内容区用 ``deleteLater`` 关页时不会走 ``closeEvent``，这里停掉加载线程。"""
        self.cleanup()

    def cleanup(self) -> None:
        """释放资源：停后台线程、卸载文档、删临时文件。可重复调用。"""
        self._disposed = True
        if self._workbook_subscription is not None:
            self._workbook_subscription.close()
            self._workbook_subscription = None
        panel = self._crossing_panel
        cloned = bool(panel is not None and getattr(panel, "working_from_clone", False))
        if panel is not None:
            panel.shutdown()
        worker = self._worker
        self._worker = None
        if worker is not None:
            still_running = worker.isRunning()
            release_qthread(
                worker,
                wait_ms=5000,
                disconnect=(worker.finished_ok, worker.failed),
            )
            if still_running and worker.isRunning():
                logger.warning("CAD 加载线程未在 5 秒内结束: node_id={}", self._node_id)
                # 解析还握着临时文件，等线程结束后再删。
                worker.finished.connect(self._loader.release_all)
            else:
                self._loader.release_all()
        else:
            self._loader.release_all()

        canvas = self._canvas
        self._canvas = None
        document = getattr(canvas, "document", None) if canvas is not None else None
        # 画布内部持有渲染缓存、命令状态机和视口事件过滤器；必须先卸过滤器再删除，
        # 否则关页后浮动条仍会收到 Resize/Show，事件循环里会 AttributeError。
        release_cad_canvas(canvas)
        if document is not None and self._source_digest and not self._dirty and not cloned:
            remember_cad_document(self._source_digest, document)


__all__ = ["DwgPreviewTab"]
