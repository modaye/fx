"""地图出图页签。

框选或整图导出都打开这一页。图例与地图页共用一份会话，
设施拖到图幅上会换算成经纬度写回标注。
"""

from __future__ import annotations

import warnings
from dataclasses import replace
from pathlib import Path

from loguru import logger
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QMessageBox, QVBoxLayout, QWidget

from fx.domain.windows_filename import sanitize_windows_filename
from fx.features.map.application.api import ContextBundle, ImageFormat
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.map.presentation.dialogs.export_preview_dialog import MapExportPreviewPane
from fx.features.map.presentation.dialogs.export_settings_dialog import MapExportSettings
from fx.ui.document_actions.common import notify_vfs_file_created
from fx.presentation.ports.host import HostShell, HostSignals
from fx.features.map.presentation.pin_names import set_pin_group_names_visible, set_pin_name_visible
from fx.features.map.presentation.sheet_session import session_for
from fx.presentation.adapters.qt_task_worker import request_worker_cancel
from fx.features.map.presentation.workers.map_export_worker import MapExportWorker, query_bounds_cover, surrounding_query_bounds

__all__ = ["OvitalMapExportTab"]

_EXPORT_SHUTDOWN_WAIT_MS = 15000
_STATUS_TIMEOUT_MS = 5000


class OvitalMapExportTab(QWidget):
    """一份地图的出图页。范围和标注从对应的地图页读取。"""

    def __init__(self, node_id: str, vfs: VirtualFsService, host: HostShell) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._signals: HostSignals = host.signals
        self._session = session_for(node_id)
        self._disposed = False
        self._prepare_destroy_done = False
        self._preview_seq = 0
        self._preview_workers: dict[int, MapExportWorker] = {}
        self._export_worker: MapExportWorker | None = None
        self._context_cache: ContextBundle | None = None
        self._context_cache_key: tuple[object, ...] | None = None
        self._context_query_bounds: tuple[float, float, float, float] | None = None
        self._writing_markers = False
        self._surroundings_retry_seq = -1
        node = self._vfs.get(self._node_id)
        self._display_name = node.name if node is not None else node_id

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._pane = MapExportPreviewPane(
            self,
            default_title=Path(self._display_name).stem,
            session=self._session,
        )
        layout.addWidget(self._pane)
        self._pane.preview_requested.connect(self._start_preview)
        self._pane.save_requested.connect(self._save_export)
        self._pane.reselect_requested.connect(self._reselect)
        self._pane.canvas.markers_changed.connect(self._write_markers_back)
        self._pane.canvas.annotation_line_removed.connect(self._on_annotation_line_removed)
        self._pane.canvas.annotation_line_restyled.connect(self._on_annotation_line_restyled)
        QTimer.singleShot(0, self._bind_map_tab)

    @property
    def node_id(self) -> str:
        """对应的地图节点。"""
        return self._node_id

    @property
    def display_name(self) -> str:
        """页签标题用的文件名。"""
        return self._display_name

    def apply_viewport(
        self,
        viewport: tuple[float, float, float, float] | None,
        corners: tuple[tuple[float, float], ...] | None = None,
    ) -> None:
        """换一块出图范围并重新生成预览。``None`` 表示整图。"""
        self._session.viewport = viewport
        self._session.viewport_quad = corners if corners else None
        self._pane.start_preview()
        self._start_preview(self._pane.settings())

    def _map_tab(self):
        docs = getattr(self._host, "document_area", None)
        if docs is None:
            return None
        return docs.find_map_tab(self._node_id)

    def _bind_map_tab(self) -> None:
        """等地图页加载完成后再接图例和标注。"""
        if self._disposed:
            return
        tab = self._map_tab()
        if tab is None or tab.document is None or tab.annotations is None:
            QTimer.singleShot(200, self._bind_map_tab)
            return
        self._pane.legend.bind(self._session, tab.symbol_library)
        self._pane.set_name_tree_document(tab.document, tab.annotations.document.pins)
        self._pane.set_name_tree_lines(tab.annotations.document.lines)
        self._pane.name_tree.pin_label_changed.connect(self._on_export_pin_label)
        self._pane.name_tree.pin_group_changed.connect(self._on_export_pin_group)
        self._pane.name_tree.pin_delete_requested.connect(self._on_export_pin_delete)
        self._pane.name_tree.line_visible_changed.connect(self._on_export_line_visible)
        self._pane.name_tree.line_group_changed.connect(self._on_export_line_group)
        self._pane.legend.set_editable(tab.map_tools_enabled)
        self._pane.legend.edit_line_requested.connect(tab._on_legend_edit_line)
        self._pane.legend.edit_symbol_requested.connect(tab._on_legend_edit_symbol)
        self._pane.legend.reset_symbol_requested.connect(tab._on_legend_reset_symbol)
        self._pane.legend.add_custom_requested.connect(tab._on_upload_symbol)
        self._pane.legend.delete_custom_requested.connect(tab._on_delete_custom_symbol)
        self._pane.legend.add_requested.connect(self._place_at_sheet_center)
        self._pane.legend.symbol_chosen.connect(tab._on_palette_symbol_chosen)
        tab.annotations.changed.connect(self._on_map_annotations_changed)
        if self._pane.canvas.has_image():
            self._pane.canvas.overlay_annotation_pins(list(tab.annotations.document.pins))
            self._pane.canvas.overlay_annotation_lines(list(tab.annotations.document.lines))
        self._pane.start_preview()

    def _on_export_pin_label(self, pin_id: str, visible: bool) -> None:
        """出图页名称树改设施名字，写回地图页同一份图钉。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            return
        set_pin_name_visible(self._session, tab.annotations, pin_id, visible)
        self._pane.name_tree.refresh_checks()

    def _on_export_pin_group(self, visible: bool) -> None:
        """出图页整组开关设施名称。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            return
        set_pin_group_names_visible(tab.annotations, visible)
        self._pane.name_tree.refresh_checks()

    def _on_export_pin_delete(self, pin_id: str) -> None:
        """出图页名称树删除设施，写回地图页同一份标注。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None or not tab.map_tools_enabled:
            return
        tab.annotations.remove_pin(pin_id)
        self._pane.canvas.overlay_annotation_pins(list(tab.annotations.document.pins))
        self._pane.name_tree.set_pins(tab.annotations.document.pins)

    def _on_map_annotations_changed(self) -> None:
        """地图页改了图钉后，出图页上的设施跟着换位置。"""
        if self._disposed or self._writing_markers:
            return
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            return
        self._pane.canvas.overlay_annotation_pins(list(tab.annotations.document.pins))
        self._pane.canvas.overlay_annotation_lines(list(tab.annotations.document.lines))
        self._pane.name_tree.set_pins(tab.annotations.document.pins)
        self._pane.name_tree.set_lines(tab.annotations.document.lines)

    def _on_export_line_visible(self, line_id: str, visible: bool) -> None:
        """出图页名称树开关手绘线，写回地图页同一份标注。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            return
        tab.annotations.set_line_visible(line_id, visible)
        self._pane.canvas.overlay_annotation_lines(list(tab.annotations.document.lines))
        self._pane.name_tree.set_lines(tab.annotations.document.lines)

    def _on_export_line_group(self, visible: bool) -> None:
        """出图页整组开关手绘线。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            return
        tab.annotations.set_lines_visible(visible)
        self._pane.canvas.overlay_annotation_lines(list(tab.annotations.document.lines))
        self._pane.name_tree.set_lines(tab.annotations.document.lines)

    def _place_at_sheet_center(self, symbol_key: str) -> None:
        """双击图例：在当前图幅中心落一个图钉。"""
        canvas = self._pane.canvas
        if canvas._facts is None or not canvas.has_image():
            return
        center = canvas._facts.content
        x = center[0] + center[2] / 2
        y = center[1] + center[3] / 2
        from PySide6.QtCore import QPointF

        canvas.place_marker(symbol_key, QPointF(x, y))

    def _write_markers_back(self) -> None:
        """把图幅上的设施写回标注。图幅外的图钉保持不动。"""
        if self._disposed or self._writing_markers:
            return
        tab = self._map_tab()
        if tab is None or tab.annotations is None or not tab.map_tools_enabled:
            return
        canvas = self._pane.canvas
        if canvas._facts is None:
            return
        self._writing_markers = True
        try:
            records = canvas._marker_records()
            shown_ids = {pin_id for _kind, _lon, _lat, pin_id in records if pin_id}
            document = tab.annotations.document
            for pin in list(document.pins):
                x, y = canvas._facts.view.lonlat_to_pixel(pin.lon, pin.lat)
                on_sheet = 0 <= x <= canvas._image.width() and 0 <= y <= canvas._image.height()
                if on_sheet and pin.id not in shown_ids:
                    tab.annotations.remove_pin(pin.id)
            items = list(canvas._user_markers)
            for item, (kind, lon, lat, pin_id) in zip(items, records, strict=True):
                if pin_id and document.find_pin(pin_id) is not None:
                    existing = document.find_pin(pin_id)
                    if existing is not None and (
                        abs(existing.lon - lon) > 1e-9 or abs(existing.lat - lat) > 1e-9
                    ):
                        tab.annotations.move_pin(pin_id, lon, lat)
                    continue
                created = tab.annotations.add_pin_at(kind, lon, lat)
                if created is not None:
                    item.annotation_id = created.id
                    shown_ids.add(created.id)
        finally:
            self._writing_markers = False

    def _on_annotation_line_removed(self, line_id: str) -> None:
        """出图页删掉手绘线后，写回地图页同一份标注。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None or not tab.map_tools_enabled:
            return
        tab.annotations.remove_annotation(line_id)

    def _on_annotation_line_restyled(self, line_id: str) -> None:
        """出图页改了手绘线样式后，写回地图页同一份标注。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None or not tab.map_tools_enabled:
            return
        line = self._pane.canvas.annotation_line(line_id)
        if line is None:
            return
        tab.annotations.replace_line(line)

    def _start_preview(self, settings: object) -> None:
        """按较小尺寸重画预览。新范围仍落在已取周边里时不再联网。"""
        tab = self._map_tab()
        if self._disposed:
            return
        if tab is None or tab.annotations is None or tab.document is None:
            QTimer.singleShot(200, lambda s=settings: self._start_preview(s))
            return
        if not isinstance(settings, MapExportSettings):
            return
        for worker in list(self._preview_workers.values()):
            request_worker_cancel(worker)
        self._preview_seq += 1
        seq = self._preview_seq
        # 预览按保存尺寸排版。缩到 960 长边时，最小边距和固定字号会改掉比例和名称疏密。
        width, height = max(int(settings.width), 64), max(int(settings.height), 64)
        options = replace(
            self._export_options(tab, settings, width=width, height=height, image_format=ImageFormat.PNG),
            sheet_chrome=False,
            bake_overlay=False,
            bake_annotation_pins=False,
            bake_annotation_lines=False,
        )
        worker = self._open_worker(
            tab,
            settings,
            options,
            seq=seq,
            on_ok=lambda result, payload: self._on_preview_ready(seq, result, payload),
            on_failed=lambda message: self._on_preview_failed(seq, message),
            on_progress=lambda message: self._on_preview_progress(seq, message),
            progressive=True,
            on_partial=lambda result, payload: self._on_preview_partial(seq, result, payload),
        )
        if worker is None:
            return
        self._preview_workers[id(worker)] = worker

    def _save_export(self) -> None:
        """按用户选的输出尺寸保存到工作区。"""
        tab = self._map_tab()
        if tab is None or tab.annotations is None:
            QMessageBox.warning(self, "导出失败", "请先打开对应的地图页。")
            return
        settings = self._pane.settings()
        options = self._export_options(tab, settings)
        name = self._default_export_name(self._pane.format_suffix())
        worker = self._open_worker(
            tab,
            settings,
            options,
            seq=self._preview_seq,
            on_ok=lambda result, payload: self._on_export_done(name, result, payload),
            on_failed=lambda message: QMessageBox.warning(self, "导出失败", message),
        )
        if worker is None:
            return
        self._export_worker = worker
        worker.finished.connect(worker.deleteLater)
        self._emit_status("正在按当前范围导出…")

    def _export_options(
        self,
        tab,
        settings: MapExportSettings,
        *,
        width: int | None = None,
        height: int | None = None,
        image_format: ImageFormat | None = None,
    ):
        options = settings.to_options()
        viewport = self._session.viewport
        extra = {}
        if viewport is not None:
            extra["viewport"] = viewport
        if self._session.viewport_quad:
            extra["viewport_quad"] = self._session.viewport_quad
        extra["show_annotation_lengths"] = self._session.show_annotation_lengths
        return replace(
            options,
            width=options.width if width is None else width,
            height=options.height if height is None else height,
            image_format=options.image_format if image_format is None else image_format,
            annotations=tab.annotations.document,
            symbols=tab.symbol_library,
            map_rotation=tab.canvas.map_rotation,
            source_crs=tab.canvas.effective_crs(),
            visible_line_keys=self._session.visible_line_keys,
            visible_place_keys=self._session.visible_place_keys,
            hidden_name_keys=self._session.hidden_name_keys,
            placed_markers=(),
            **extra,
        )

    def _open_worker(
        self,
        tab,
        settings: MapExportSettings,
        options,
        *,
        seq: int,
        on_ok,
        on_failed,
        on_progress=None,
        progressive: bool = False,
        on_partial=None,
    ) -> MapExportWorker:
        key = self._context_key(settings)
        needed = surrounding_query_bounds(tab.document, options) if settings.fetch_surroundings else None
        reuse = (
            key == self._context_cache_key
            and self._context_cache is not None
            and not (settings.fetch_surroundings and self._context_cache.is_empty)
            and (
                not settings.fetch_surroundings
                or query_bounds_cover(self._context_query_bounds, needed)
            )
        )
        try:
            payload = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            on_failed(f"无法读取地图：{exc}")
            return None
        worker = MapExportWorker(
            self._vfs,
            self._node_id,
            self._display_name,
            options,
            data=payload,
            fetch_surroundings=settings.fetch_surroundings,
            offline_data=settings.offline_data,
            allow_network=settings.allow_network,
            prepared_context=self._context_cache if reuse else None,
            reuse_context=reuse,
            progressive=progressive,
            parent=self,
        )
        worker.progress.connect(lambda text: self._emit_status(text))
        if on_progress is not None:
            worker.progress.connect(on_progress)
        if on_partial is not None:
            worker.partial_ok.connect(on_partial)
        worker.finished_ok.connect(on_ok)
        worker.failed.connect(on_failed)
        worker.context_loaded.connect(
            lambda bundle, k=key, s=seq, bounds=needed, reused=reuse: self._remember_context(
                s, k, bundle, bounds, reused
            )
        )
        worker.finished.connect(lambda w=worker: self._drop_preview_worker(w))
        board = getattr(self._host, "background_tasks", None)
        if board is not None:
            task_id = f"map-export-{id(worker)}"
            board.register(task_id, lambda _task_id, current=worker: request_worker_cancel(current))
            board.track(
                task_id,
                name="地图出图",
                cancellable=True,
                workspace_bound=True,
                running=worker.isRunning,
                worker=worker,
            )
        worker.start()
        return worker

    def _context_key(self, settings: MapExportSettings) -> tuple[object, ...]:
        offline = str(settings.offline_data) if settings.offline_data else ""
        return (
            self._node_id,
            settings.fetch_surroundings,
            settings.allow_network,
            offline,
            settings.road_source,
        )

    def _remember_context(
        self,
        seq: int,
        key: tuple[object, ...],
        bundle: object,
        query_bounds: tuple[float, float, float, float] | None,
        reused: bool,
    ) -> None:
        if seq != self._preview_seq:
            return
        incoming = bundle if isinstance(bundle, ContextBundle) else None
        if reused:
            return
        if (
            incoming is not None
            and incoming.is_empty
            and isinstance(self._context_cache, ContextBundle)
            and not self._context_cache.is_empty
            and self._context_cache_key == key
            and query_bounds_cover(self._context_query_bounds, query_bounds)
        ):
            return
        self._context_cache_key = key
        self._context_cache = incoming
        self._context_query_bounds = query_bounds

    def _on_preview_partial(self, seq: int, result: object, payload: object) -> None:
        """先把已经能画的预览铺上，底图和周边随后替换。"""
        if self._disposed or seq != self._preview_seq or not isinstance(payload, bytes):
            return
        self._show_preview_result(result, payload, note_suffix="底图和周边还在补齐。")

    def _on_preview_ready(self, seq: int, result: object, payload: object) -> None:
        if self._disposed or seq != self._preview_seq or not isinstance(payload, bytes):
            return
        self._show_preview_result(result, payload)
        self._retry_missing_surroundings(seq)

    def _show_preview_result(
        self,
        result: object,
        payload: bytes,
        *,
        note_suffix: str = "",
    ) -> None:
        """把一张预览图和它的线路事实放到画布上。"""
        tab = self._map_tab()
        rotation = tab.canvas.map_rotation if tab is not None else 0.0
        note = result.summary() if hasattr(result, "summary") else ""
        warnings_list = getattr(result, "warnings", ())
        if warnings_list:
            extra = "；".join(str(item) for item in warnings_list)
            note = f"{note}。{extra}" if note else extra
        if note_suffix:
            note = f"{note}。{note_suffix}" if note else note_suffix
        settings = self._pane.settings()
        self._pane.show_preview(
            payload,
            note or "预览已更新。",
            getattr(result, "facts", None),
            map_rotation=rotation,
            basemap=settings.basemap,
            overlay=settings.overlay,
            baked_zoom=int(getattr(result, "zoom", 0) or 0),
            allow_network=settings.allow_network,
        )
        if tab is not None and tab.annotations is not None:
            self._pane.canvas.overlay_annotation_pins(list(tab.annotations.document.pins))
            self._pane.canvas.overlay_annotation_lines(list(tab.annotations.document.lines))
            self._pane.name_tree.set_pins(tab.annotations.document.pins)
            self._pane.name_tree.set_lines(tab.annotations.document.lines)

    def _retry_missing_surroundings(self, seq: int) -> None:
        """勾了周边线但事实里没有时，丢掉空缓存再取一次。"""
        if seq != self._preview_seq or self._surroundings_retry_seq == seq:
            return
        settings = self._pane.settings()
        if not settings.fetch_surroundings:
            return
        facts = self._pane.canvas.sheet_facts()
        if facts is None:
            return
        present = {line.key for line in facts.lines}
        surrounding = {
            "highway",
            "national",
            "provincial",
            "county",
            "track",
            "river",
            "stream",
            "railway",
        }
        missing = [key for key in settings.visible_line_keys if key in surrounding and key not in present]
        if not missing:
            return
        # 框选范围内本来就可能没有国道。已经画出其它周边线时，不再整页重取。
        if present.intersection(surrounding):
            return
        self._surroundings_retry_seq = seq
        self._context_cache = None
        self._context_cache_key = None
        self._context_query_bounds = None
        self._start_preview(settings)

    def _on_preview_progress(self, seq: int, message: str) -> None:
        if self._disposed or seq != self._preview_seq:
            return
        self._pane.show_progress(message)

    def _on_preview_failed(self, seq: int, message: str) -> None:
        if self._disposed or seq != self._preview_seq:
            return
        self._pane.show_preview_error(message)

    def _reselect(self) -> None:
        """切回地图页并再次进入框选。"""
        docs = getattr(self._host, "document_area", None)
        if docs is None:
            return
        docs.focus_map_tab(self._node_id, begin_select=True)

    def _default_export_name(self, suffix: str) -> str:
        stem = sanitize_windows_filename(Path(self._display_name).stem, fallback="未命名")
        return f"{stem}-环境图{suffix}"

    def _on_export_done(self, name: str, result: object, payload: object) -> None:
        if not isinstance(payload, bytes):
            return
        node = self._vfs.get(self._node_id)
        parent_id = node.parent_id if node is not None and node.parent_id is not None else ROOT_NODE_ID
        try:
            dto = self._vfs.write_file_resolving_name_conflict(
                parent_id,
                name,
                payload,
                conflict="overwrite",
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        if dto is None:
            QMessageBox.information(self, "提示", "未写入：同名文件已存在，且当前设置为「跳过」。")
            return
        notify_vfs_file_created(self._host, parent_id, dto.id)
        summary = result.summary() if hasattr(result, "summary") else ""
        self._emit_status(f"已导出：{name}", 8000)
        QMessageBox.information(self, "导出完成", f"已生成：{name}\n\n{summary}")

    def _emit_status(self, message: str, timeout_ms: int = _STATUS_TIMEOUT_MS) -> None:
        self._signals.status_message.emit(message, timeout_ms)

    def _drop_preview_worker(self, worker: MapExportWorker) -> None:
        self._preview_workers.pop(id(worker), None)
        board = getattr(self._host, "background_tasks", None)
        if board is not None:
            board.unregister(f"map-export-{id(worker)}")
        if self._export_worker is worker:
            self._export_worker = None
        worker.deleteLater()

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.DeferredDelete:
            self.prepare_destroy()
        return super().event(event)

    def prepare_destroy(self) -> None:
        """关页签前停掉预览和导出线程，并记下偏好。"""
        if self._prepare_destroy_done:
            return
        self._prepare_destroy_done = True
        self._disposed = True
        self._preview_seq += 1
        self._pane.persist_prefs()
        self._pane.canvas.shutdown_basemap()
        for worker in list(self._preview_workers.values()):
            self._shutdown_worker(worker)
        self._preview_workers.clear()
        export_worker = self._export_worker
        self._export_worker = None
        if export_worker is not None:
            self._shutdown_worker(export_worker)

    def _shutdown_worker(self, worker: MapExportWorker) -> None:
        request_worker_cancel(worker)
        for signal in (worker.finished_ok, worker.failed, worker.progress, worker.finished, worker.context_loaded):
            self._disconnect_quietly(signal)
        if worker.isRunning() and not worker.wait(_EXPORT_SHUTDOWN_WAIT_MS):
            logger.warning("出图线程未在限期内结束: node_id={}", self._node_id)
            worker.setParent(None)
            worker.finished.connect(worker.deleteLater)
            return
        worker.deleteLater()

    @staticmethod
    def _disconnect_quietly(signal) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass
