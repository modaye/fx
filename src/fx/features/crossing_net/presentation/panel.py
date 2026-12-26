"""跨越封网工具面板：点位拾取、复制绘图、保存结果与 Word。"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from fx.features.crossing_net.domain.crossing_net import (
    CrossingPointField,
    CrossingPointKind,
    XY,
    suspicious_point_kinds,
    visible_point_fields,
)
from fx.features.cad.application.api import CadDocumentLoader
from fx.features.crossing_net.application.api import (
    CrossingPointsTable,
    CrossingSceneContext,
    add_distance_dimension,
    build_crossing_net_docx,
    clone_cad_document,
    create_span_folders_from_table,
    draw_crossing_net,
    ensure_rope_tension_headers,
    find_source_dwg_node,
    load_crossing_points,
    rename_span,
    save_result_docx,
    save_result_dwg,
)
from fx.core.events.workspace_types import (
    Origin,
    origin,
)
from fx.features.crossing_net.presentation.pick_dialog import (
    CrossingNetPickDialog,
    CrossingNetPointPicker,
)
from fx.features.crossing_net.presentation.span_rename_dialog import CrossingNetSpanRenameDialog
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.features.crossing_net.presentation.canvas_png import render_canvas_png
from fx.features.crossing_net.presentation.point_save_worker import CrossingPointSaveWorker
from fx.features.crossing_net.presentation.points_reload_worker import CrossingPointsReloadWorker

if TYPE_CHECKING:
    from fx.core.vfs.service import VirtualFsService

_LOG = "[crossing-net]"


class CrossingNetPanel(QWidget):
    """挂在 DWG 页签右侧的跨越封网操作区。"""

    status = Signal(str)
    result_saved = Signal(str)
    #: 点位表字节已写回工作区（参数为工作簿节点 id），供已打开的表格页刷新。
    workbook_changed = Signal(str)
    #: 点位已写回。``(工作簿节点 id, CrossingPointsTable)``，表格页可先改可见格子。
    points_saved = Signal(str, object)
    #: 已切换到初始图的工作副本（参数为新文档句柄）。
    working_document_ready = Signal(object)
    #: 按表建档 / 档号重命名后，目录树需要刷新。
    structure_changed = Signal()
    #: 画布已切回打开时的原始图纸。
    document_restored = Signal()

    def __init__(
        self,
        vfs: VirtualFsService,
        context: CrossingSceneContext,
        *,
        get_canvas: Callable[[], QWidget | None],
        get_document: Callable[[], Any | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._vfs = vfs
        self._context = context
        self._get_canvas = get_canvas
        self._get_document = get_document
        self._table = CrossingPointsTable(span_name=context.match.span_name or "")
        self._point_buttons: dict[CrossingPointKind, QPushButton] = {}
        self._picker: CrossingNetPointPicker | None = None
        self._picking_field: CrossingPointField | None = None
        #: 当前画布是否已是「自初始图克隆」的工作副本。
        self.working_from_clone = False
        self._drawn = context.match.role == "result"
        #: 打开页签时的图纸。绘图后点「恢复」切回这份，不改源文件。
        self._original_document: Any | None = None
        self._original_meta = ""
        #: 刚写入的点位表字节。连续拾取时不再整本重读工作区。
        self._workbook_bytes: bytes | None = None
        #: 正在后台算点位写入的线程。同一时刻只留一个。
        self._save_worker: CrossingPointSaveWorker | None = None
        #: 正在后台重读点位表的线程。同一时刻只留一个，新的请求合并到它之后。
        self._reload_worker: CrossingPointsReloadWorker | None = None
        #: 最近一次已应用的代次。后台结果回来时比它旧就丢掉。
        self._applied_generation = 0
        #: 后台重读期间又来了新事件：当前线程结束后再补一次。
        self._reload_pending = False
        #: 后台线程完成前又点的点，按拾取顺序全部留下，落盘后接着写。
        self._pending_saves: list[tuple[CrossingPointField, XY]] = []

        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        # 按钮列高于可视区域时滚动，避免整页最小高度被右侧按钮总高钉死。
        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("crossingNetPanelScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        shell.addWidget(self._scroll)

        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(6, 6, 6, 6)
        title = QLabel(f"跨越封网 · {context.match.span_name}")
        title.setWordWrap(True)
        root.addWidget(title)
        role = "初始图" if context.match.role == "source" else "结果图"
        self._meta = QLabel(f"当前：{role}")
        root.addWidget(self._meta)

        if context.data_workbook is None:
            warn = QLabel("未找到点位工作簿（含「跨越封网」表的 xlsx）。拾取将不可用。")
            warn.setWordWrap(True)
            warn.setStyleSheet("color: #b45309;")
            root.addWidget(warn)
        else:
            root.addWidget(QLabel(f"数据表：{context.data_workbook.name}"))

        self._rope_hint = QLabel("")
        self._rope_hint.setWordWrap(True)
        root.addWidget(self._rope_hint)

        self._build_point_groups(root)
        self._build_actions(root)
        root.addStretch(1)
        self._scroll.setWidget(body)
        self._ensure_sheet_schema()
        self.reload_points()

    def _ensure_sheet_schema(self) -> None:
        """补齐自定索力表头（表中没有就建列，不填数）。"""
        wb = self._context.data_workbook
        if wb is None:
            return
        try:
            created = ensure_rope_tension_headers(self._vfs, wb, self._context.prefs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 补齐索力表头失败", _LOG)
            self.status.emit(f"补齐索力表头失败：{exc}")
            return
        if created:
            self.status.emit("已在数据表补齐索力列：" + "、".join(created))
            self.workbook_changed.emit(wb.id)

    def reload_points(self) -> None:
        """从 Excel 刷新点位与索力状态。

        读的是工作区当前字节，缓存字节同时作废：否则下次拾取会拿旧内容写盘，
        把用户在 Excel 里的删除或改表头冲掉。
        """
        wb = self._context.data_workbook
        span = self._context.match.span_name
        if wb is None or not span:
            return
        self._workbook_bytes = None
        try:
            self._table = load_crossing_points(self._vfs, wb, span, self._context.prefs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 读取点位失败", _LOG)
            self.status.emit(f"读取点位失败：{exc}")
            return
        self._apply_table(self._table)

    def on_workbook_changed_externally(self, generation: int | None = None) -> None:
        """工作簿被外部程序改过：丢掉缓存字节，按新内容刷新按钮。

        外部编辑（Excel 里删坐标、改表头）不会经过本面板。继续用缓存字节写盘，
        会把外部改动整份覆盖回去。本面板刚写回的同一份字节不算外部改动，
        否则每次拾取都会把刚写好的缓存丢掉再整本重读。

        带 ``generation`` 时走后台线程：真实点位表约 11MB，冷读约 1.4 秒，
        放在界面线程会让窗口明显卡住。不带代次的直接调用（旧接线、测试）
        仍同步读取，行为与以前一致。
        """
        if generation is not None and generation <= getattr(self, "_applied_generation", 0):
            return
        wb = self._context.data_workbook
        if wb is not None and self._workbook_bytes is not None:
            try:
                current = self._vfs.read_file_bytes(wb.id)
            except Exception:  # noqa: BLE001
                current = None
            if current == self._workbook_bytes:
                return
        self._workbook_bytes = None
        if generation is None:
            self.reload_points()
            return
        self._reload_points_async(generation)

    def _reload_points_async(self, generation: int | None) -> None:
        """在后台线程解析点位表；已有线程在跑时合并成一次补读。

        读字节留在界面线程：``VirtualFsService`` 背后是主线程的 SQLAlchemy 会话，
        不能在工作线程里调用。11MB 读盘约几十毫秒，耗时的整本解析才进线程。
        """
        wb = self._context.data_workbook
        span = self._context.match.span_name
        if wb is None or not span:
            return
        if getattr(self, "_reload_worker", None) is not None:
            self._reload_pending = True
            return
        try:
            data = self._vfs.read_file_bytes(wb.id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 读取点位工作簿失败", _LOG)
            self.status.emit(f"读取点位失败：{exc}")
            return
        target = generation if generation is not None else getattr(self, "_applied_generation", 0) + 1
        worker = CrossingPointsReloadWorker(
            data,
            wb.name,
            span,
            self._context.prefs,
            target,
            self,
        )
        self._reload_worker = worker
        worker.finished_ok.connect(self._on_reload_finished)
        worker.failed.connect(self._on_reload_failed)
        worker.finished.connect(self._on_reload_worker_finished)
        self._track_worker(worker, "读取跨越封网点位")
        worker.start()

    def _on_reload_finished(self, table: object, generation: int) -> None:
        """后台读完：代次没过期就刷新按钮。"""
        if not isinstance(table, CrossingPointsTable):
            return
        if generation < getattr(self, "_applied_generation", 0):
            return
        self._applied_generation = generation
        self._apply_table(table)

    def _on_reload_failed(self, message: str) -> None:
        self.status.emit(f"读取点位失败：{message}")

    def _on_reload_worker_finished(self) -> None:
        worker, self._reload_worker = getattr(self, "_reload_worker", None), None
        if worker is not None:
            worker.deleteLater()
        if getattr(self, "_reload_pending", False):
            self._reload_pending = False
            self._reload_points_async(None)

    def _apply_table(self, table: CrossingPointsTable) -> None:
        """把已读到的点位写到按钮上，避免保存后再整本重开工作簿。"""
        self._table = table
        suspicious = set(suspicious_point_kinds(table.points))
        for kind, button in self._point_buttons.items():
            label = str(button.property("base_label"))
            point = self._table.points.get(kind)
            if point is None:
                button.setText(label)
                button.setToolTip(label)
                continue
            coords = f"{point.x:.3f}, {point.y:.3f}"
            if kind in suspicious:
                # 不显示 ✓：这类值多半是公式残留，显示成已拾取会误导。
                button.setText(f"⚠ {label}\n{coords}")
                button.setToolTip(
                    f"{label} {coords}\n"
                    "这个坐标明显不像图纸绝对坐标，可能是公式算出的相对值。"
                    "请在 Excel 里核对，确认是坐标再使用。"
                )
                continue
            button.setText(f"✓ {label}\n{coords}")
            button.setToolTip(f"{label} {coords}")
        hint = getattr(self, "_rope_hint", None)
        if hint is None:
            return
        if self._table.rope_tensions:
            texts = "、".join(item.display_text() for item in self._table.rope_tensions)
            hint.setText(f"索力（只读）：{texts}")
        else:
            hint.setText(
                "索力列已就绪（导引绳/牵引绳/导线张力吨）。在 Excel 填入数值后绘图即可标注。"
            )

    def _build_point_groups(self, root: QVBoxLayout) -> None:
        fields = visible_point_fields(self._context.prefs)
        groups = {
            "left": ("左侧点位", []),
            "right": ("右侧点位", []),
            "control": ("控制点", []),
        }
        for field_def in fields:
            groups.get(field_def.group, groups["control"])[1].append(field_def)

        for key in ("left", "right", "control"):
            title, items = groups[key]
            if not items:
                continue
            box = QGroupBox(title)
            grid = QGridLayout(box)
            for index, field_def in enumerate(items):
                btn = QPushButton(field_def.label)
                btn.setProperty("base_label", field_def.label)
                # 拾取后要显示「名称 + 坐标」两行，46px 留给按钮本身；整列高度由滚动区消化。
                btn.setMinimumHeight(46)
                btn.setStyleSheet("QPushButton { padding: 3px 4px; font-size: 12px; }")
                btn.clicked.connect(
                    lambda _checked=False, f=field_def: self._on_point_clicked(f)
                )
                self._point_buttons[field_def.kind] = btn
                grid.addWidget(btn, index // 2, index % 2)
            root.addWidget(box)

    def _build_actions(self, root: QVBoxLayout) -> None:
        row1 = QHBoxLayout()
        draw_btn = QPushButton("绘图")
        draw_btn.setToolTip("基于初始图复制后绘制；不改坏原图文件")
        draw_btn.clicked.connect(self._on_draw)
        restore_btn = QPushButton("恢复")
        restore_btn.setToolTip("回到打开这张图时的原始图纸，去掉本次绘制的封网内容")
        restore_btn.clicked.connect(self._on_restore)
        save_btn = QPushButton("保存到结果")
        save_btn.clicked.connect(self._on_save_result)
        row1.addWidget(draw_btn)
        row1.addWidget(restore_btn)
        row1.addWidget(save_btn)
        root.addLayout(row1)

        row2 = QHBoxLayout()
        word_btn = QPushButton("保存到 Word")
        word_btn.clicked.connect(self._on_save_word)
        dim_btn = QPushButton("距离标注")
        dim_btn.setToolTip("在左右塔挂点之间标注距离")
        dim_btn.clicked.connect(self._on_distance)
        row2.addWidget(word_btn)
        row2.addWidget(dim_btn)
        root.addLayout(row2)

        row3 = QHBoxLayout()
        batch_btn = QPushButton("按表建档")
        batch_btn.setToolTip("按点位表档号批量创建「档号/初始/结果」目录")
        batch_btn.clicked.connect(self._on_batch_create)
        rename_btn = QPushButton("档号重命名")
        rename_btn.setToolTip("文件夹与数据表档号联动改名")
        rename_btn.clicked.connect(self._on_rename_span)
        row3.addWidget(batch_btn)
        row3.addWidget(rename_btn)
        root.addLayout(row3)

    def _on_point_clicked(self, field_def: CrossingPointField) -> None:
        wb = self._context.data_workbook
        span = self._context.match.span_name
        if wb is None or not span:
            QMessageBox.warning(self, "无法拾取", "未找到点位工作簿。")
            return

        existing = self._table.points.get(field_def.kind)
        if (
            existing is not None
            and self._context.prefs.confirm_overwrite_point
            and QMessageBox.question(
                self,
                "覆盖点位",
                f"「{field_def.label}」已有坐标，是否重新拾取并覆盖？",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return

        canvas = self._get_canvas()
        if canvas is None:
            dialog = CrossingNetPickDialog(
                field_def,
                initial=existing,
                canvas=None,
                parent=self,
            )
            if dialog.exec() != dialog.DialogCode.Accepted:
                return
            self._save_picked_point(field_def, dialog.result_point())
            return

        self._stop_picker()
        self._picking_field = field_def
        self._picker = CrossingNetPointPicker(canvas, self)
        self._picker.picked.connect(self._on_direct_picked)
        self._picker.cancelled.connect(self._on_direct_pick_cancelled)
        self._picker.start()
        self.status.emit(
            f"请在图上点选「{field_def.label}」。出现捕捉标记即已吸到端点/交点，Esc 取消。"
        )

    def _on_direct_picked(self, point: object) -> None:
        field_def = self._picking_field
        self._stop_picker()
        if field_def is None or not isinstance(point, XY):
            return
        self._save_picked_point(field_def, point)

    def _on_direct_pick_cancelled(self) -> None:
        label = self._picking_field.label if self._picking_field is not None else "点位"
        self._stop_picker()
        self.status.emit(f"已取消「{label}」拾取")

    def stop_picker(self) -> None:
        """页签关闭前停掉点选，避免事件过滤还挂在即将销毁的视口上。"""
        self._stop_picker()

    def shutdown(self) -> None:
        """页签关闭前停掉点选与后台写入。"""
        self._stop_picker()
        self.stop_save_worker()

    def save_working_copy(self) -> bool:
        """关页时把工作副本保存到结果目录。成功返回 ``True``。"""
        if not self._drawn:
            QMessageBox.warning(self, "无法保存", "请先绘图，再保存到结果。未绘制的图纸不会覆盖已有成果。")
            return False
        document = self._get_document()
        if document is None:
            QMessageBox.warning(self, "无法保存", "图纸尚未加载完成。")
            return False
        try:
            node = save_result_dwg(self._vfs, self._context, document)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 保存结果失败", _LOG)
            QMessageBox.critical(self, "保存失败", str(exc))
            return False
        self.status.emit(f"已保存到结果：{node.name}")
        self.result_saved.emit(node.id)
        return True

    def _stop_picker(self) -> None:
        picker = self._picker
        self._picker = None
        self._picking_field = None
        if picker is not None:
            picker.stop()

    def _save_picked_point(self, field_def: CrossingPointField, point: XY) -> None:
        """
        把拾取到的坐标写回点位表。

        openpyxl 整本写回可能要几秒。这里只把坐标和当前字节交给后台线程，
        按钮先用新坐标显示，写盘完成后再刷新表格；连续点几个点也不会卡住界面。
        """
        wb = self._context.data_workbook
        span = self._context.match.span_name
        if wb is None or not span:
            QMessageBox.warning(self, "无法保存", "未找到点位工作簿。")
            return
        # 下一次拾取不等待上一次落盘：按钮立刻显示新坐标。
        self._apply_optimistic_point(field_def.kind, point)
        if self._save_worker is not None:
            # 前一次还在写：按顺序排队，写完后每个点都落盘，不丢中间点。
            self._pending_saves.append((field_def, point))
            self.status.emit(f"正在保存上一个点位，「{field_def.label}」稍后写入")
            return
        self._workbook_bytes = self._workbook_bytes or self._vfs.read_file_bytes(wb.id)
        worker = CrossingPointSaveWorker(
            self._workbook_bytes,
            wb.name,
            span,
            field_def.kind,
            point,
            self._context.prefs,
            self,
        )
        worker.finished_ok.connect(
            lambda table, saved, f=field_def, w=worker: self._on_point_saved(w, f, table, saved)
        )
        worker.failed.connect(lambda message, w=worker: self._on_point_save_failed(w, message))
        worker.finished.connect(lambda w=worker: self._on_point_worker_finished(w))
        self._save_worker = worker
        self._track_worker(worker, "保存跨越封网点位")
        worker.start()

    def _apply_optimistic_point(self, kind: CrossingPointKind, point: XY) -> None:
        """按钮先显示刚点的坐标，等后台写盘完成再以回读结果为准。"""
        table = self._table
        points = dict(table.points)
        points[kind] = point
        self._apply_table(
            CrossingPointsTable(
                span_name=table.span_name,
                points=points,
                rope_tensions=table.rope_tensions,
                scale_x=table.scale_x,
                scale_y=table.scale_y,
                bearing_sag=table.bearing_sag,
                row_1based=table.row_1based,
            )
        )

    def _on_point_saved(
        self,
        worker: CrossingPointSaveWorker,
        field_def: CrossingPointField,
        table: object,
        saved: bytes,
    ) -> None:
        """后台算好新工作簿：主线程写回工作区，再刷新已打开的表格。"""
        if worker is not self._save_worker:
            return
        if worker.is_cancel_requested():
            return
        wb = self._context.data_workbook
        if wb is None:
            return
        if not isinstance(table, CrossingPointsTable):
            return
        try:
            with origin(Origin.CAD_PICK):
                self._vfs.write_file_bytes(wb.id, saved)
            persisted = load_crossing_points(self._vfs, wb, table.span_name, self._context.prefs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 写回点位失败", _LOG)
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        expected = table.points.get(field_def.kind)
        actual = persisted.points.get(field_def.kind)
        if expected is None or actual is None or abs(actual.x - expected.x) > 1e-6 or abs(actual.y - expected.y) > 1e-6:
            QMessageBox.critical(self, "保存失败", f"「{field_def.label}」没有写进 {wb.name}。")
            self.reload_points()
            return
        self._workbook_bytes = saved
        self._apply_table(persisted)
        self._reapply_pending_points()
        self.points_saved.emit(wb.id, persisted)
        # 通知接线方：点位表已变。有总线的宿主会按 cad_pick 去重，
        # 表格走就地改格子；没有总线的旧宿主仍靠这条信号刷新表格。
        self.workbook_changed.emit(wb.id)
        # 点位已经由表格页就地改格子。再整本重读 1600 列大表，界面会像没同步，也会卡住。
        saved_point = persisted.points.get(field_def.kind)
        if saved_point is None:
            self.status.emit(f"已写入 {field_def.label}，但回读未看到坐标")
        else:
            self.status.emit(
                f"已保存 {field_def.label} ({saved_point.x:.3f}, {saved_point.y:.3f}) → {wb.name}"
            )

    def _on_point_save_failed(self, worker: CrossingPointSaveWorker, message: str) -> None:
        if worker is not self._save_worker:
            return
        QMessageBox.critical(self, "保存失败", message)
        # 按钮上的乐观值可能没落盘，重新按工作区读一遍。
        self.reload_points()

    def _reapply_pending_points(self) -> None:
        """上一笔落盘回读后，把还在排队的点重新画到按钮上。"""
        for field_def, point in self._pending_saves:
            self._apply_optimistic_point(field_def.kind, point)

    def _task_board(self):
        """主窗口任务板。面板挂在 CAD 页上时从顶层窗口取得。"""
        window = self.window()
        return getattr(window, "background_tasks", None)

    def _track_worker(self, worker: object, name: str) -> None:
        """把封网后台线程登记到任务运行时。"""
        board = self._task_board()
        if board is None:
            return
        task_id = f"crossing-net-{id(worker)}"
        board.track(
            task_id,
            name=name,
            cancellable=True,
            workspace_bound=True,
            running=worker.isRunning,  # type: ignore[attr-defined]
            worker=worker,  # type: ignore[arg-type]
        )
        worker.finished.connect(lambda _wid=task_id: board.untrack(_wid))  # type: ignore[attr-defined]

    def _on_point_worker_finished(self, worker: CrossingPointSaveWorker) -> None:
        """线程结束：释放它，再按拾取顺序把排队的点接着写。"""
        if worker is self._save_worker:
            self._save_worker = None
        release_qthread(worker)
        if not self._pending_saves:
            return
        field_def, point = self._pending_saves.pop(0)
        self._save_picked_point(field_def, point)

    def stop_save_worker(self) -> None:
        """页签关闭前停掉后台写入，避免线程还在改已释放的控件。"""
        self._pending_saves.clear()
        worker = self._save_worker
        self._save_worker = None
        if worker is not None:
            release_qthread(
                worker,
                disconnect=(worker.finished_ok, worker.failed, worker.finished),
            )
        reload_worker = getattr(self, "_reload_worker", None)
        self._reload_worker = None
        self._reload_pending = False
        if reload_worker is not None:
            release_qthread(
                reload_worker,
                disconnect=(reload_worker.finished_ok, reload_worker.failed, reload_worker.finished),
            )

    def _prepare_working_document(self) -> Any | None:
        """确保在初始图的工作副本上操作；返回可绘制的文档。"""
        document = self._get_document()
        if document is None:
            QMessageBox.warning(self, "无法绘图", "图纸尚未加载完成。")
            return None
        self._remember_original(document)

        # 结果图或工作副本再次绘图时，从初始图重新克隆，避免实体叠画。
        if self._context.match.role == "result" or self.working_from_clone:
            rebuilt = self._reclone_from_source()
            if rebuilt is None:
                QMessageBox.warning(self, "无法绘图", "无法从初始图重新复制工作副本，已取消本次绘图。")
            return rebuilt

        tip = (
            "将复制当前初始图到内存工作副本后再绘制封网实体。\n"
            "原「初始」文件不会被改写；请用「保存到结果 / Word」落盘。"
        )
        if QMessageBox.question(self, "绘图", tip) != QMessageBox.StandardButton.Yes:
            return None

        try:
            cloned = clone_cad_document(document, suffix=".dxf")
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 克隆初始图失败", _LOG)
            QMessageBox.critical(self, "克隆失败", str(exc))
            return None

        canvas = self._get_canvas()
        if canvas is not None and hasattr(canvas, "set_document"):
            canvas.set_document(cloned)
        self.working_from_clone = True
        self._meta.setText("当前：初始图工作副本（未写回初始文件）")
        self.working_document_ready.emit(cloned)
        return cloned

    def _reclone_from_source(self) -> Any | None:
        """从同档初始图重新打开一份工作副本，供再次绘图。"""
        source = find_source_dwg_node(self._vfs, self._context)
        if source is None:
            return None
        loader = CadDocumentLoader(self._vfs)
        try:
            path = loader.materialize(source.id, source.name)
            import cadcore

            opened = cadcore.CadDocument.open(str(path))
            cloned = clone_cad_document(opened, suffix=path.suffix or ".dxf")
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 重新克隆初始图失败", _LOG)
            QMessageBox.critical(self, "克隆失败", str(exc))
            return None
        finally:
            loader.release(source.id)
        canvas = self._get_canvas()
        if canvas is not None and hasattr(canvas, "set_document"):
            canvas.set_document(cloned)
        self.working_from_clone = True
        self._meta.setText("当前：初始图工作副本（未写回初始文件）")
        self.working_document_ready.emit(cloned)
        return cloned

    def _canvas_viewport(self) -> QWidget | None:
        """解析画布视口：CadCanvas.viewport 是属性，QGraphicsView.viewport 是方法。"""
        canvas = self._get_canvas()
        if canvas is None:
            return None
        viewport = getattr(canvas, "viewport", None)
        if viewport is None:
            return canvas
        return viewport() if callable(viewport) else viewport

    def _refresh_canvas(self) -> None:
        canvas = self._get_canvas()
        if canvas is None:
            return
        if hasattr(canvas, "zoom_to_extents"):
            with contextlib.suppress(Exception):
                canvas.zoom_to_extents("cluster")
        vp = self._canvas_viewport()
        if vp is not None and hasattr(vp, "refresh"):
            with contextlib.suppress(Exception):
                vp.refresh()
        elif canvas is not None and hasattr(canvas, "update"):
            canvas.update()

    def _remember_original(self, document: Any) -> None:
        """第一次改动画布前，留下打开时的图纸句柄。"""
        if self._original_document is None and document is not None:
            self._original_document = document
            self._original_meta = self._meta.text()

    def _on_restore(self) -> None:
        """把画布切回打开时的原始图纸。不写回初始文件，也不删结果文件。"""
        document = self._original_document
        if document is None:
            document = self._get_document()
        if document is None:
            QMessageBox.warning(self, "无法恢复", "图纸尚未加载完成。")
            return
        if not self.working_from_clone and not self._drawn:
            self.status.emit("当前已是原始图纸")
            return
        canvas = self._get_canvas()
        if canvas is None or not hasattr(canvas, "set_document"):
            QMessageBox.warning(self, "无法恢复", "画布尚未就绪。")
            return
        try:
            canvas.set_document(document)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 恢复原始图纸失败", _LOG)
            QMessageBox.critical(self, "恢复失败", str(exc))
            return
        self.working_from_clone = False
        self._drawn = self._context.match.role == "result"
        if self._original_meta:
            self._meta.setText(self._original_meta)
        self._refresh_canvas()
        self.document_restored.emit()
        self.status.emit("已恢复原始图纸")

    def _on_draw(self) -> None:
        document = self._prepare_working_document()
        if document is None:
            return
        self.reload_points()
        try:
            result = draw_crossing_net(document, self._table, self._context.prefs)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 绘图异常", _LOG)
            QMessageBox.critical(self, "绘图失败", str(exc))
            self.status.emit(f"绘图失败：{exc}")
            return
        if not result.ok:
            QMessageBox.warning(self, "绘图未完成", result.message)
            self.status.emit(result.message)
            return
        self._drawn = True
        self._refresh_canvas()
        self.status.emit(
            "绘图完成：曲线 {c} 点，承锚线 {l}，吊索 {h}，标注 {a}，符号 {s}，投影 {p}".format(
                c=result.curve_points,
                l=result.line_count,
                h=result.hanger_count,
                a=result.label_count,
                s=result.symbol_count,
                p="是" if result.plan_drawn else "否",
            )
        )

    def _on_distance(self) -> None:
        document = self._prepare_working_document()
        if document is None:
            return
        self.reload_points()
        left = self._table.points.get(CrossingPointKind.LEFT_TOWER)
        right = self._table.points.get(CrossingPointKind.RIGHT_TOWER)
        if left is None or right is None:
            QMessageBox.warning(self, "无法标注", "请先采集左、右塔挂点。")
            return
        if not add_distance_dimension(document, left, right):
            QMessageBox.warning(self, "标注失败", "无法创建对齐尺寸。")
            return
        self._refresh_canvas()
        self.status.emit("已标注左右塔挂点距离")

    def _on_save_result(self) -> None:
        if not self._drawn:
            QMessageBox.warning(self, "无法保存", "请先绘图，再保存到结果。未绘制的图纸不会覆盖已有成果。")
            return
        document = self._get_document()
        if document is None:
            QMessageBox.warning(self, "无法保存", "图纸尚未加载完成。")
            return
        try:
            node = save_result_dwg(self._vfs, self._context, document)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 保存结果失败", _LOG)
            QMessageBox.critical(self, "保存失败", str(exc))
            return
        self.status.emit(f"已保存到结果：{node.name}")
        self.result_saved.emit(node.id)

    def _on_save_word(self) -> None:
        """离屏渲染示意图写入 Word，不缩放、不刷新当前画布视口。"""
        canvas = self._get_canvas()
        if canvas is None:
            QMessageBox.warning(self, "无法导出", "画布未就绪。")
            return
        document = self._get_document()
        if document is None:
            QMessageBox.warning(self, "无法导出", "图纸尚未加载完成。")
            return
        try:
            # 白底离屏渲染；界面上的缩放 / 背景开关保持不动
            png = render_canvas_png(canvas, paper_background=True)
            span = self._context.match.span_name or ""
            docx = build_crossing_net_docx(
                title=f"{span} 封网示意图" if span else "封网示意图",
                png_bytes=png,
                caption="由 FX 跨越封网模块导出",
            )
            node = save_result_docx(self._vfs, self._context, docx)
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 导出 Word 失败", _LOG)
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        self.status.emit(f"已保存到 Word：{node.name}")
        self.result_saved.emit(node.id)

    def _on_batch_create(self) -> None:
        try:
            result = create_span_folders_from_table(
                self._vfs,
                self._context.prefs,
                workbook_node=self._context.data_workbook,
                scene_folder_id=self._context.match.scene_folder_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 按表建档失败", _LOG)
            QMessageBox.critical(self, "建档失败", str(exc))
            return
        self.status.emit(
            f"按表建档：新建 {len(result.created_spans)}，跳过 {len(result.skipped_spans)}"
        )
        QMessageBox.information(
            self,
            "按表建档完成",
            f"新建 {len(result.created_spans)} 档，已存在跳过 {len(result.skipped_spans)} 档。",
        )
        self.structure_changed.emit()

    def _on_rename_span(self) -> None:
        dialog = CrossingNetSpanRenameDialog(
            old_name=self._context.match.span_name or "",
            parent=self,
        )
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        try:
            result = rename_span(
                self._vfs,
                self._context.prefs,
                old_name=dialog.old_name(),
                new_name=dialog.new_name(),
                workbook_node=self._context.data_workbook,
                scene_folder_id=self._context.match.scene_folder_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("{} 档号重命名失败", _LOG)
            QMessageBox.critical(self, "重命名失败", str(exc))
            return
        self.status.emit(f"档号已联动：{result.old_name} → {result.new_name}")
        if result.table_updated and self._context.data_workbook is not None:
            self.workbook_changed.emit(self._context.data_workbook.id)
        QMessageBox.information(
            self,
            "档号已联动",
            f"{result.old_name} → {result.new_name}\n"
            f"文件夹：{'已改' if result.folder_renamed else '无'}\n"
            f"数据表：{'已改' if result.table_updated else '无'}\n"
            "请重新打开对应档号下的图纸。",
        )
        self.structure_changed.emit()


__all__ = ["CrossingNetPanel"]
