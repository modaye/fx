"""比较对话框里的双栏页面预览：联动滚动，并按选中变更高亮。"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from fx.features.document_ops.infrastructure.word_compare import WordPreview, WordPreviewBox, WordPreviewPage

_PAGE_GAP = 12
_DIM = {
    "removed": QColor(176, 0, 32, 36),
    "added": QColor(21, 101, 192, 36),
}
_ACTIVE = {
    "removed": QColor(176, 0, 32, 110),
    "added": QColor(21, 101, 192, 110),
}
_OUTLINE = {
    "removed": QColor(176, 0, 32, 220),
    "added": QColor(21, 101, 192, 220),
}


class _PageCanvas(QWidget):
    """把一侧的页面竖排画出来，并叠上变更高亮。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pages: list[tuple[int, QPixmap]] = []
        self._boxes: list[WordPreviewBox] = []
        self._active: int | None = None
        self._scale = 1.0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

    def set_pages(self, pages: list[tuple[int, QPixmap]], scale: float = 1.0) -> None:
        """设置原始页图；``scale`` 用于把页图与高亮缩放到可视宽度。"""
        self._scale = max(scale, 0.05)
        self._pages = []
        for number, pixmap in pages:
            if abs(self._scale - 1.0) < 1e-3:
                self._pages.append((number, pixmap))
            else:
                width = max(1, int(round(pixmap.width() * self._scale)))
                height = max(1, int(round(pixmap.height() * self._scale)))
                self._pages.append(
                    (
                        number,
                        pixmap.scaled(
                            width,
                            height,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        ),
                    )
                )
        self._relayout()

    def set_marks(self, boxes: list[WordPreviewBox], active: int | None) -> None:
        self._boxes = boxes
        self._active = active
        self.update()

    @property
    def scale(self) -> float:
        """当前相对原始渲染像素的缩放。"""
        return self._scale

    def page_top(self, page: int) -> int | None:
        y = 0
        for number, pixmap in self._pages:
            if number == page:
                return y
            y += pixmap.height() + _PAGE_GAP
        return None

    def _relayout(self) -> None:
        width = max((pixmap.width() for _, pixmap in self._pages), default=0)
        height = sum(pixmap.height() + _PAGE_GAP for _, pixmap in self._pages)
        self.setMinimumSize(width, max(height, 1))
        self.resize(width, max(height, 1))
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        try:
            painter.fillRect(event.rect(), QColor("#e6e6e6"))
            y = 0
            page_y: dict[int, int] = {}
            for number, pixmap in self._pages:
                page_y[number] = y
                painter.drawPixmap(0, y, pixmap)
                y += pixmap.height() + _PAGE_GAP
            scale = self._scale
            for box in self._boxes:
                if box.page not in page_y:
                    continue
                active = box.change_index == self._active
                palette = _ACTIVE if active else _DIM
                color = palette.get(box.kind, QColor(255, 193, 7, 70))
                rect = QRectF(
                    box.x * scale,
                    page_y[box.page] + box.y * scale,
                    max(box.w * scale, 1.0),
                    max(box.h * scale, 1.0),
                )
                painter.fillRect(rect, color)
                if active:
                    pen = QPen(_OUTLINE.get(box.kind, QColor(255, 193, 7, 220)))
                    pen.setWidth(2)
                    painter.setPen(pen)
                    painter.drawRect(rect)
        finally:
            painter.end()


class WordPreviewView(QWidget):
    """左右两栏滚动预览，垂直滚动联动，宽度自适应。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._boxes: tuple[WordPreviewBox, ...] = ()
        self._raw_left: list[tuple[int, QPixmap]] = []
        self._raw_right: list[tuple[int, QPixmap]] = []
        self._syncing = False
        self._notes: tuple[str, ...] = ()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(8)
        self._left_scroll, self._left_canvas = self._column("原文", columns)
        self._right_scroll, self._right_canvas = self._column("改稿", columns)
        root.addLayout(columns, stretch=1)

        self._empty = QLabel("没有需要预览的页面", self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.hide()
        root.addWidget(self._empty)

        self._notes_label = QLabel(self)
        self._notes_label.setWordWrap(True)
        self._notes_label.setStyleSheet("color: #666;")
        self._notes_label.hide()
        root.addWidget(self._notes_label)

        self._left_scroll.verticalScrollBar().valueChanged.connect(
            lambda value: self._mirror_scroll(self._left_scroll, self._right_scroll, value)
        )
        self._right_scroll.verticalScrollBar().valueChanged.connect(
            lambda value: self._mirror_scroll(self._right_scroll, self._left_scroll, value)
        )
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(80)
        self._resize_timer.timeout.connect(self._apply_fit_width)

    def _column(self, title: str, parent_layout: QHBoxLayout):
        box = QWidget(self)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        label = QLabel(title, box)
        label.setStyleSheet("font-weight: 600;")
        canvas = _PageCanvas(box)
        scroll = QScrollArea(box)
        scroll.setWidget(canvas)
        scroll.setWidgetResizable(False)
        scroll.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        lay.addWidget(label)
        lay.addWidget(scroll, stretch=1)
        parent_layout.addWidget(box, stretch=1)
        return scroll, canvas

    def show_preview(self, preview: WordPreview) -> None:
        """载入预览页与高亮；空页时显示说明。"""
        self._raw_left = _pixmaps(preview.pages, "left")
        self._raw_right = _pixmaps(preview.pages, "right")
        self._boxes = preview.boxes
        self._notes = preview.notes
        has_pages = bool(self._raw_left or self._raw_right)
        self._empty.setVisible(not has_pages)
        self._left_scroll.parentWidget().setVisible(has_pages)
        self._right_scroll.parentWidget().setVisible(has_pages)
        if preview.notes:
            self._notes_label.setText("预览说明：\n" + "\n".join(f"· {note}" for note in preview.notes))
            self._notes_label.show()
        else:
            self._notes_label.hide()
        self._apply_fit_width()
        self._left_canvas.set_marks([box for box in preview.boxes if box.side == "left"], None)
        self._right_canvas.set_marks([box for box in preview.boxes if box.side == "right"], None)

    def focus_change(self, index: int) -> None:
        self._left_canvas.set_marks(
            [box for box in self._boxes if box.side == "left"],
            index,
        )
        self._right_canvas.set_marks(
            [box for box in self._boxes if box.side == "right"],
            index,
        )
        self._scroll_to(self._left_scroll, self._left_canvas, index, "left")
        self._scroll_to(self._right_scroll, self._right_canvas, index, "right")

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._resize_timer.start()

    def _apply_fit_width(self) -> None:
        left_scale = _fit_scale(self._raw_left, self._left_scroll.viewport().width())
        right_scale = _fit_scale(self._raw_right, self._right_scroll.viewport().width())
        # 两侧用同一缩放，便于对照。
        scale = min(left_scale, right_scale) if (self._raw_left and self._raw_right) else max(
            left_scale, right_scale
        )
        self._left_canvas.set_pages(self._raw_left, scale)
        self._right_canvas.set_pages(self._raw_right, scale)

    def _mirror_scroll(self, source: QScrollArea, target: QScrollArea, value: int) -> None:
        if self._syncing:
            return
        src_bar = source.verticalScrollBar()
        dst_bar = target.verticalScrollBar()
        src_max = max(src_bar.maximum(), 1)
        dst_max = dst_bar.maximum()
        self._syncing = True
        try:
            dst_bar.setValue(int(round(value * dst_max / src_max)))
        finally:
            self._syncing = False

    def _scroll_to(
        self,
        scroll: QScrollArea,
        canvas: _PageCanvas,
        index: int,
        side: str,
    ) -> None:
        boxes = [
            box
            for box in self._boxes
            if box.side == side and box.change_index == index
        ]
        if not boxes:
            return
        top = canvas.page_top(boxes[0].page)
        if top is None:
            return
        y = int(top + boxes[0].y * canvas.scale)
        scroll.ensureVisible(0, y, 0, 80)


def _fit_scale(pages: list[tuple[int, QPixmap]], viewport_width: int) -> float:
    if not pages or viewport_width <= 8:
        return 1.0
    page_width = max(pixmap.width() for _, pixmap in pages)
    if page_width <= 0:
        return 1.0
    return min(1.0, (viewport_width - 8) / page_width)


def _pixmaps(pages: tuple[WordPreviewPage, ...], side: str) -> list[tuple[int, QPixmap]]:
    out: list[tuple[int, QPixmap]] = []
    for page in pages:
        if page.side != side:
            continue
        image = QImage.fromData(page.png, "PNG")
        if image.isNull():
            continue
        out.append((page.page, QPixmap.fromImage(image)))
    return out


__all__ = ["WordPreviewView"]
