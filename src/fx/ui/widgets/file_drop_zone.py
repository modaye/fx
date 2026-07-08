"""文件拖放区：虚线边框、云上传图标，支持点击与拖拽添加。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QMouseEvent, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

def local_paths_from_mime(mime) -> list[Path]:
    """从 ``QMimeData`` 解析本机文件路径（仅保留存在的路径）。"""
    if mime is None or not mime.hasUrls():
        return []
    out: list[Path] = []
    for url in mime.urls():
        if not url.isLocalFile():
            continue
        p = Path(url.toLocalFile())
        try:
            p = p.resolve()
        except OSError:
            continue
        if p.is_file():
            out.append(p)
    return out


def _upload_icon_pixmap(size: int = 56) -> QPixmap:
    """渲染包内上传图标 SVG 为位图。"""
    icon_path = Path(__file__).resolve().parent.parent.parent / "resources" / "icons" / "upload-fill.svg"
    renderer = QSvgRenderer(str(icon_path))
    pix = QPixmap(QSize(size, size))
    pix.fill(Qt.GlobalColor.transparent)
    if renderer.isValid():
        from PySide6.QtGui import QPainter

        painter = QPainter(pix)
        renderer.render(painter)
        painter.end()
    return pix


class FileDropZone(QFrame):
    """
    可点击 / 可拖放的文件上传区域。

    外观由 ``style.qss`` 中 ``#fileDropZone`` 规则控制；拖拽悬停时设置动态属性 ``dragHover``。
    """

    clicked = Signal()
    files_dropped = Signal(list)

    def __init__(
        self,
        prompt: str,
        *,
        subtitle: str | None = None,
        accept_path: Callable[[Path], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._prompt = prompt
        self._subtitle = subtitle
        self._accept_path = accept_path or (lambda _p: True)
        self._drag_hover = False
        self._enabled = True

        self.setObjectName("fileDropZone")
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(148)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 28, 24, 28)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon = QLabel(self)
        self._icon.setPixmap(_upload_icon_pixmap(56))
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self._icon, alignment=Qt.AlignmentFlag.AlignHCenter)

        self._prompt_label = QLabel(prompt, self)
        self._prompt_label.setObjectName("fileDropZonePrompt")
        self._prompt_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._prompt_label.setWordWrap(True)
        self._prompt_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self._prompt_label)

        self._subtitle_label: QLabel | None = None
        if subtitle:
            self._subtitle_label = QLabel(subtitle, self)
            self._subtitle_label.setObjectName("fileDropZoneSubtitle")
            self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._subtitle_label.setWordWrap(True)
            self._subtitle_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(self._subtitle_label)

    def set_prompt(self, text: str) -> None:
        self._prompt = text
        self._prompt_label.setText(text)

    def set_subtitle(self, text: str | None) -> None:
        self._subtitle = text
        if text:
            if self._subtitle_label is None:
                self._subtitle_label = QLabel(text, self)
                self._subtitle_label.setObjectName("fileDropZoneSubtitle")
                self._subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._subtitle_label.setWordWrap(True)
                self._subtitle_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self.layout().addWidget(self._subtitle_label)
            else:
                self._subtitle_label.setText(text)
                self._subtitle_label.show()
        elif self._subtitle_label is not None:
            self._subtitle_label.hide()

    def set_zone_enabled(self, enabled: bool) -> None:
        """启用 / 禁用拖放与点击（与 ``QWidget.setEnabled`` 区分，避免子控件联动异常）。"""
        self._enabled = enabled
        self.setAcceptDrops(enabled)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ForbiddenCursor
        )
        self.setProperty("disabledZone", not enabled)
        self._repolish()

    def _repolish(self) -> None:
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def _set_drag_hover(self, hover: bool) -> None:
        if self._drag_hover == hover:
            return
        self._drag_hover = hover
        self.setProperty("dragHover", hover)
        self._repolish()

    def _filter_paths(self, paths: Iterable[Path]) -> list[Path]:
        out: list[Path] = []
        seen: set[Path] = set()
        for raw in paths:
            try:
                p = raw.resolve()
            except OSError:
                continue
            if not p.is_file() or p in seen or not self._accept_path(p):
                continue
            seen.add(p)
            out.append(p)
        return out

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # type: ignore[override]
        if self._enabled and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if not self._enabled:
            event.ignore()
            return
        if self._filter_paths(local_paths_from_mime(event.mimeData())):
            event.acceptProposedAction()
            self._set_drag_hover(True)
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        if not self._enabled:
            event.ignore()
            return
        if self._filter_paths(local_paths_from_mime(event.mimeData())):
            event.acceptProposedAction()
            self._set_drag_hover(True)
            return
        event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        del event
        self._set_drag_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drag_hover(False)
        if not self._enabled:
            event.ignore()
            return
        paths = self._filter_paths(local_paths_from_mime(event.mimeData()))
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        event.ignore()


__all__ = ["FileDropZone", "local_paths_from_mime"]
