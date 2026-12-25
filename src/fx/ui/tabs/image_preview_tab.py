"""常见图片的内置预览页签。

数据流：

1. 主线程从虚拟文件系统读出字节（会话不能进工作线程）；
2. :class:`~fx.ui.workers.image_preview_worker.ImageDecodeWorker` 在后台解码第一帧；
3. 主线程把像素装进 :class:`~fx.ui.widgets.image_preview_view.ImagePreviewView`；
4. 另存时再在后台编码，主线程把新文件写到同一文件夹，不覆盖原图。
"""

from __future__ import annotations

from pathlib import PurePath

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from loguru import logger

from fx.core.document.image.codec import (
    DEFAULT_IMAGE_CODEC,
    ImageCodec,
    ImageFacts,
    ImageFormat,
    RenderedFrame,
)
from fx.core.vfs.naming import unique_name
from fx.core.vfs.spec import VirtualFsError
from fx.core.vfs.service import VirtualFsService
from fx.presentation.ports.host import HostShell
from fx.ui.signals import AppSignals
from fx.ui.preview_toolbar_styles import TOOLBAR_BUTTON_STYLE
from fx.ui.widgets.busy_indicator import BusyLoadingPanel
from fx.ui.widgets.image_preview_view import ImagePreviewView, image_from_rgba
from fx.presentation.adapters.qt_task_runtime import attach_task_worker
from fx.presentation.adapters.qt_worker_lifecycle import release_qthread
from fx.ui.workers.image_preview_worker import ImageConvertWorker, ImageDecodeWorker

#: 状态栏提示的显示时长（毫秒）。
_STATUS_TIMEOUT_MS = 4000

#: 多帧文件另存时只写当前这一帧，按钮上说明这件事。
_SAVE_TIP = "在同一文件夹生成一张新图，不改原图。动图和多页 TIFF 只保存当前显示的第一帧。"


def _toolbar_button(parent: QWidget, text: str, tip: str, object_name: str) -> QPushButton:
    """预览工具条上的一颗按钮，样式与 PDF 预览一致。"""
    button = QPushButton(text, parent)
    button.setObjectName(object_name)
    button.setToolTip(tip)
    button.setStyleSheet(TOOLBAR_BUTTON_STYLE)
    return button


class ImagePreviewTab(QWidget):
    """
    虚拟文件节点上的图片预览。

    支持 PNG、JPEG、WebP、BMP、GIF、TIFF、ICO。画布用 ``QGraphicsView``：
    左键拖动平移，滚轮围绕光标缩放。工具条可以把当前图另存成上述格式之一。
    """

    def __init__(
        self,
        node_id: str,
        vfs: VirtualFsService,
        host: HostShell,
        codec: ImageCodec | None = None,
    ) -> None:
        super().__init__(None)
        self._node_id = node_id
        self._vfs = vfs
        self._host = host
        self._codec = codec or DEFAULT_IMAGE_CODEC
        self._signals: AppSignals = host.signals
        self._source: bytes | None = None
        self._facts: ImageFacts | None = None
        self._load_error = ""
        self._display_name = "图片"
        self._load_seq = 0
        self._convert_seq = 0
        self._disposed = False
        self._decode_worker: ImageDecodeWorker | None = None
        self._convert_worker: ImageConvertWorker | None = None

        node = self._vfs.get(self._node_id)
        if node is not None:
            self._display_name = node.name

        self._setup_ui()
        QTimer.singleShot(0, self._begin_load)

    @property
    def is_ready(self) -> bool:
        """第一帧已经画在画布上。"""
        return self._facts is not None and self._source is not None and self._view.has_image()

    @property
    def load_error(self) -> str:
        """最近一次打开失败的说明。成功时为空字符串。"""
        return self._load_error

    @property
    def facts(self) -> ImageFacts | None:
        """当前图的尺寸和帧数。还没打开时为 ``None``。"""
        return self._facts

    @property
    def view(self) -> ImagePreviewView:
        """预览画布。测试和外部工具条用它做缩放、平移。"""
        return self._view

    def save_copy(self) -> None:
        """按当前所选格式，在同一文件夹写入一张新图片。"""
        if self._disposed or not self.is_ready or self._source is None:
            return
        if self._convert_worker is not None:
            return
        target = self._selected_format()
        if target is None:
            self._report("请选择要转换成的格式。")
            return
        node = self._vfs.get(self._node_id)
        if node is None or not node.parent_id:
            self._report("找不到原图所在的文件夹，无法保存副本。")
            return
        parent_id = node.parent_id
        desired = self._codec.converted_name(self._display_name, target)
        self._save_button.setEnabled(False)
        self._info.setText(f"正在转换为 {target.label}…")
        self._convert_seq += 1
        seq = self._convert_seq
        worker = ImageConvertWorker(self._source, target, self._codec, self)
        self._convert_worker = worker
        worker.finished_ok.connect(
            lambda payload, s=seq, parent=parent_id, name=desired: self._on_converted(payload, s, parent, name)
        )
        worker.failed.connect(lambda message, s=seq: self._on_convert_failed(message, s))
        worker.finished.connect(lambda w=worker: self._on_convert_worker_finished(w))
        attach_task_worker(self, worker, name="转换图片", workspace_bound=True)
        worker.start()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(6)

        self._zoom_out_button = _toolbar_button(self, "缩小", "缩小", "imagePreviewZoomOut")
        self._zoom_out_button.clicked.connect(self._zoom_out)
        toolbar.addWidget(self._zoom_out_button)

        self._zoom_label = QLabel("—", self)
        self._zoom_label.setObjectName("imagePreviewZoomLabel")
        self._zoom_label.setMinimumWidth(52)
        self._zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._zoom_label.setStyleSheet("color: #616161; font-size: 12px;")
        toolbar.addWidget(self._zoom_label)

        self._zoom_in_button = _toolbar_button(self, "放大", "放大", "imagePreviewZoomIn")
        self._zoom_in_button.clicked.connect(self._zoom_in)
        toolbar.addWidget(self._zoom_in_button)

        self._fit_button = _toolbar_button(self, "适合窗口", "整张图放进窗口", "imagePreviewFit")
        self._fit_button.clicked.connect(self._fit)
        toolbar.addWidget(self._fit_button)

        self._actual_button = _toolbar_button(self, "实际大小", "一个图片像素对应一个屏幕像素", "imagePreviewActual")
        self._actual_button.clicked.connect(self._actual_size)
        toolbar.addWidget(self._actual_button)

        toolbar.addSpacing(12)
        convert_label = QLabel("转换为", self)
        convert_label.setStyleSheet("color: #616161; font-size: 12px;")
        toolbar.addWidget(convert_label)

        self._format_combo = QComboBox(self)
        self._format_combo.setObjectName("imagePreviewFormat")
        self._format_combo.setMinimumWidth(140)
        toolbar.addWidget(self._format_combo)

        self._save_button = _toolbar_button(self, "保存副本", _SAVE_TIP, "imagePreviewSaveCopy")
        self._save_button.clicked.connect(self.save_copy)
        toolbar.addWidget(self._save_button)

        toolbar.addStretch(1)

        self._open_button = _toolbar_button(
            self,
            "使用关联应用打开",
            "用系统默认程序打开原图",
            "imagePreviewOpenExternal",
        )
        self._open_button.clicked.connect(self._open_external)
        toolbar.addWidget(self._open_button)
        layout.addLayout(toolbar)

        self._stack = QStackedWidget(self)
        self._busy = BusyLoadingPanel(
            self._stack,
            title="正在打开图片",
            subtitle="大图可能需要几秒钟。",
            show_bar=True,
        )
        self._view = ImagePreviewView(self._stack)
        self._view.setObjectName("imagePreviewView")
        self._view.zoom_changed.connect(self._on_zoom_changed)
        self._stack.addWidget(self._busy)
        self._stack.addWidget(self._view)
        self._stack.setCurrentWidget(self._busy)
        layout.addWidget(self._stack, 1)

        self._info = QLabel("", self)
        self._info.setObjectName("imagePreviewInfo")
        self._info.setStyleSheet("color: #616161; font-size: 12px;")
        self._info.setWordWrap(True)
        layout.addWidget(self._info)

        self._set_actions_enabled(False)

    def _begin_load(self) -> None:
        if self._disposed:
            return
        self._load_seq += 1
        seq = self._load_seq
        try:
            data = self._vfs.read_file_bytes(self._node_id)
        except Exception as exc:  # noqa: BLE001
            self._on_decode_failed(f"无法读取图片：{exc}", seq)
            return
        if not data:
            self._on_decode_failed("图片是空的。", seq)
            return
        self._source = data
        worker = ImageDecodeWorker(data, self._codec, self)
        self._decode_worker = worker
        worker.finished_ok.connect(lambda frame, s=seq: self._on_decoded(frame, s))
        worker.failed.connect(lambda message, s=seq: self._on_decode_failed(message, s))
        worker.finished.connect(lambda w=worker: self._on_decode_worker_finished(w))
        attach_task_worker(self, worker, name="解码图片", workspace_bound=True)
        worker.start()

    def _on_decoded(self, frame: object, seq: int) -> None:
        if seq != self._load_seq or self._disposed or not isinstance(frame, RenderedFrame):
            return
        image = image_from_rgba(frame.facts.width, frame.facts.height, frame.rgba)
        if image.isNull():
            self._on_decode_failed("无法显示这张图片。", seq)
            return
        self._facts = frame.facts
        self._load_error = ""
        self._fill_formats()
        self._view.set_image(image)
        self._stack.setCurrentWidget(self._view)
        self._set_actions_enabled(True)
        self._refresh_status()
        self._signals.status_message.emit(f"已预览图片: {self._display_name}", _STATUS_TIMEOUT_MS)

    def _on_decode_failed(self, message: str, seq: int) -> None:
        if seq != self._load_seq or self._disposed:
            return
        self._load_error = message
        self._facts = None
        self._view.set_placeholder(message)
        self._stack.setCurrentWidget(self._view)
        self._set_actions_enabled(False)
        self._report(message)

    def _on_decode_worker_finished(self, worker: ImageDecodeWorker) -> None:
        if worker is self._decode_worker:
            self._decode_worker = None

    def _fill_formats(self) -> None:
        if self._format_combo.count() > 0:
            return
        for fmt in self._codec.catalog.conversion_formats():
            self._format_combo.addItem(fmt.menu_label, fmt.key)
        suggested = self._codec.suggested_target(self._display_name)
        index = self._format_combo.findData(suggested.key)
        if index >= 0:
            self._format_combo.setCurrentIndex(index)

    def _selected_format(self) -> ImageFormat | None:
        key = self._format_combo.currentData()
        if not isinstance(key, str):
            return None
        return self._codec.catalog.find(key)

    def _on_converted(self, payload: object, seq: int, parent_id: str, desired: str) -> None:
        if seq != self._convert_seq or self._disposed:
            return
        worker = self._convert_worker
        if worker is not None and worker.is_cancel_requested():
            self._save_button.setEnabled(self.is_ready)
            self._refresh_status()
            return
        if not isinstance(payload, (bytes, bytearray)) or not payload:
            self._on_convert_failed("转换后没有得到任何字节。", seq)
            return
        try:
            name = unique_name(self._vfs, parent_id, desired)
            created = self._vfs.create_file(parent_id, name, bytes(payload))
        except VirtualFsError as exc:
            self._report(str(exc))
            self._save_button.setEnabled(self.is_ready)
            self._refresh_status()
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("保存图片副本失败")
            self._report(f"无法保存副本：{exc}")
            self._save_button.setEnabled(self.is_ready)
            self._refresh_status()
            return
        self._host.on_tree_node_created(parent_id, created.id)
        self._refresh_status()
        self._save_button.setEnabled(True)
        self._signals.status_message.emit(f"已保存副本：{created.name}", _STATUS_TIMEOUT_MS)

    def _on_convert_failed(self, message: str, seq: int) -> None:
        if seq != self._convert_seq or self._disposed:
            return
        self._report(message)
        self._save_button.setEnabled(self.is_ready)
        self._refresh_status()

    def _on_convert_worker_finished(self, worker: ImageConvertWorker) -> None:
        if worker is self._convert_worker:
            self._convert_worker = None

    def _zoom_in(self) -> None:
        self._view.zoom_in()

    def _zoom_out(self) -> None:
        self._view.zoom_out()

    def _fit(self) -> None:
        self._view.fit_view()

    def _actual_size(self) -> None:
        self._view.actual_size()

    def _on_zoom_changed(self, scale: float) -> None:
        if scale <= 0:
            self._zoom_label.setText("—")
            return
        self._zoom_label.setText(f"{round(scale * 100)}%")

    def _refresh_status(self) -> None:
        facts = self._facts
        if facts is None:
            return
        kind = facts.source_format or "图片"
        text = f"{facts.width}×{facts.height} · {kind}"
        if facts.frame_count > 1:
            text += f" · 共 {facts.frame_count} 帧，显示第 1 帧"
        suffix = PurePath(self._display_name).suffix
        if suffix:
            text += f" · {self._display_name}"
        self._info.setText(text)

    def _open_external(self) -> None:
        self._host.open_node_with_system_default(
            self._node_id,
            filename=self._display_name,
            prefix="fx_image_",
        )

    def _report(self, text: str) -> None:
        self._info.setText(text)
        self._signals.status_message.emit(text, _STATUS_TIMEOUT_MS)

    def _set_actions_enabled(self, ready: bool) -> None:
        for button in (
            self._zoom_in_button,
            self._zoom_out_button,
            self._fit_button,
            self._actual_button,
            self._save_button,
        ):
            button.setEnabled(ready)
        self._format_combo.setEnabled(ready)

    def prepare_destroy(self) -> None:
        """``deleteLater`` 关页时停掉解码和转换线程。可重复调用。"""
        if self._disposed:
            return
        self._disposed = True
        self._load_seq += 1
        self._convert_seq += 1
        decode = self._decode_worker
        convert = self._convert_worker
        self._decode_worker = None
        self._convert_worker = None
        for worker in (decode, convert):
            if worker is None:
                continue
            release_qthread(
                worker,
                wait_ms=5000,
                disconnect=(worker.finished_ok, worker.failed),
            )

    def closeEvent(self, event) -> None:  # noqa: N802
        self.prepare_destroy()
        super().closeEvent(event)


__all__ = ["ImagePreviewTab"]
