"""
应用程序状态栏：临时提示、可折叠任务进度汇总与明细对话框。

设计参考 ``py_tplx`` 同类组件：多任务聚合进度条、任务列表 TTL 清理、明细弹窗。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from typing import Callable

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)


@dataclass(slots=True)
class _TaskState:
    """单条后台任务的运行时快照（供状态栏与明细对话框共用）。"""

    task_id: str
    title: str
    current: int = 0
    total: int = 0
    status_text: str = ""
    state: str = "running"
    updated_at: float = field(default_factory=monotonic)


class _TaskItemWidget(QFrame):
    """任务进度对话框中的单行卡片。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_cancel: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_cancel = on_cancel
        self._cancel_btn: QPushButton | None = None
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setProperty("taskItem", True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)

        self._title_label = QLabel("", self)
        self._title_label.setProperty("heading", True)
        top.addWidget(self._title_label)

        top.addStretch()

        self._state_label = QLabel("", self)
        self._state_label.setProperty("secondary", True)
        top.addWidget(self._state_label)

        if on_cancel is not None:
            self._cancel_btn = QPushButton("取消", self)
            self._cancel_btn.setProperty("statusTaskButton", True)
            self._cancel_btn.setVisible(False)
            self._cancel_btn.clicked.connect(self._emit_cancel)
            top.addWidget(self._cancel_btn)

        layout.addLayout(top)

        self._progress = QProgressBar(self)
        self._progress.setTextVisible(True)
        layout.addWidget(self._progress)

        self._status_label = QLabel("", self)
        self._status_label.setWordWrap(True)
        self._status_label.setProperty("secondary", True)
        layout.addWidget(self._status_label)

        self._bound_task_id: str = ""

    def _emit_cancel(self) -> None:
        if self._on_cancel is not None and self._bound_task_id:
            self._on_cancel(self._bound_task_id)

    def update_state(self, task: _TaskState) -> None:
        self._bound_task_id = task.task_id
        self._title_label.setText(task.title)
        self._state_label.setText(_state_label_text(task.state))
        self._status_label.setText(_format_task_status(task))

        if self._cancel_btn is not None:
            self._cancel_btn.setVisible(task.state == "running")

        if task.total > 0:
            self._progress.setRange(0, task.total)
            self._progress.setValue(max(0, min(task.current, task.total)))
            self._progress.setFormat(f"{task.current}/{task.total}")
        else:
            self._progress.setRange(0, 0)
            self._progress.setFormat("")


class _TaskProgressDialog(QDialog):
    """展示进行中 / 失败 / 已完成任务的滚动列表（已完成默认折叠）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("任务进度")
        self.resize(520, 360)
        self._completed_expanded = False
        self._completed_count = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self._summary_label = QLabel("暂无任务", self)
        self._summary_label.setProperty("secondary", True)
        layout.addWidget(self._summary_label)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        layout.addWidget(self._scroll)

        self._content = QWidget(self._scroll)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(8)

        self._active_container = QWidget(self._content)
        self._active_layout = QVBoxLayout(self._active_container)
        self._active_layout.setContentsMargins(0, 0, 0, 0)
        self._active_layout.setSpacing(8)
        self._content_layout.addWidget(self._active_container)

        self._completed_toggle = QPushButton(self)
        self._completed_toggle.setFlat(True)
        self._completed_toggle.setProperty("statusTaskButton", True)
        self._completed_toggle.clicked.connect(self._toggle_completed_section)
        self._content_layout.addWidget(self._completed_toggle)

        self._completed_container = QWidget(self._content)
        self._completed_layout = QVBoxLayout(self._completed_container)
        self._completed_layout.setContentsMargins(0, 0, 0, 0)
        self._completed_layout.setSpacing(8)
        self._content_layout.addWidget(self._completed_container)

        self._content_layout.addStretch()
        self._scroll.setWidget(self._content)

        self._cancel_cb: Callable[[str], None] | None = None

    def sync_tasks(
        self,
        tasks: list[_TaskState],
        active_count: int,
        *,
        on_cancel: Callable[[str], None] | None = None,
    ) -> None:
        self._cancel_cb = on_cancel
        running_tasks = [t for t in tasks if t.state == "running"]
        failed_tasks = [t for t in tasks if t.state == "failed"]
        completed_tasks = [t for t in tasks if t.state == "completed"]

        if len(completed_tasks) != self._completed_count:
            self._completed_expanded = False
            self._completed_count = len(completed_tasks)

        self._summary_label.setText(
            f"活跃任务: {active_count}    "
            f"失败任务: {len(failed_tasks)}    "
            f"最近任务: {len(tasks)}"
        )

        self._rebuild_section(self._active_layout, running_tasks + failed_tasks)
        self._rebuild_section(self._completed_layout, completed_tasks)

        has_completed = bool(completed_tasks)
        self._completed_toggle.setVisible(has_completed)
        self._completed_container.setVisible(has_completed and self._completed_expanded)
        if has_completed:
            action_text = "收起" if self._completed_expanded else "展开"
            self._completed_toggle.setText(
                f"已完成 {len(completed_tasks)} 项，点击{action_text}"
            )

    def _toggle_completed_section(self) -> None:
        self._completed_expanded = not self._completed_expanded
        self._completed_container.setVisible(self._completed_expanded)
        action_text = "收起" if self._completed_expanded else "展开"
        self._completed_toggle.setText(
            f"已完成 {self._completed_count} 项，点击{action_text}"
        )

    def _rebuild_section(self, vlayout: QVBoxLayout, tasks: list[_TaskState]) -> None:
        while vlayout.count():
            item = vlayout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        for task in tasks:
            on_cancel = (
                self._cancel_cb
                if self._cancel_cb is not None and task.state == "running"
                else None
            )
            card = _TaskItemWidget(self._content, on_cancel=on_cancel)
            card.update_state(task)
            vlayout.addWidget(card)
        vlayout.addStretch()


def _state_label_text(state: str) -> str:
    return {
        "running": "进行中",
        "completed": "已完成",
        "failed": "失败",
    }.get(state, state)


def _format_task_status(task: _TaskState) -> str:
    status_text = task.status_text.strip()
    if task.total > 0:
        progress_text = f"{task.current}/{task.total}"
        if status_text:
            return f"{status_text} · {progress_text}"
        return progress_text
    return status_text or _state_label_text(task.state)


class AppStatusBar(QStatusBar):
    """
    扩展状态栏：

    - 左侧 ``showMessage``：短暂信息（与 ``show_info`` 相同语义）；
    - 右侧常驻：「任务」托盘（左侧为打开明细对话框的按钮，右侧为汇总进度条）；
    - ``start_task`` / ``update_task`` / ``finish_task`` / ``fail_task``：供**后台型**耗时操作接入
      （用户可继续操作界面；与主窗口上工作空间备份的**阻塞型**模态进度框区分）。
    """

    task_cancel_requested = Signal(str)
    """请求取消指定 ``task_id`` 的后台任务（由任务进度对话框中的「取消」触发）。"""

    COMPLETED_TASK_TTL = 30.0
    FAILED_TASK_TTL = 180.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tasks: dict[str, _TaskState] = {}
        self._task_order: list[str] = []
        self._task_dialog: _TaskProgressDialog | None = None

        self._task_button = QPushButton("任务 0", self)
        self._task_button.setFlat(True)
        self._task_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._task_button.setProperty("statusTaskButton", True)
        self._task_button.clicked.connect(self._show_task_dialog)

        self._summary_progress = QProgressBar(self)
        self._summary_progress.setFixedWidth(220)
        self._summary_progress.setFixedHeight(12)
        self._summary_progress.setTextVisible(False)

        # 单一常驻容器：避免多个 addPermanentWidget(stretch) 挤压「任务」按钮导致不可见。
        self._tasks_tray = QWidget(self)
        tray_lay = QHBoxLayout(self._tasks_tray)
        tray_lay.setContentsMargins(0, 0, 0, 0)
        tray_lay.setSpacing(10)
        tray_lay.addWidget(self._task_button, 0)
        tray_lay.addStretch(1)
        tray_lay.addWidget(self._summary_progress, 0, Qt.AlignmentFlag.AlignVCenter)
        tray_lay.addStretch(1)
        self.addPermanentWidget(self._tasks_tray, 0)

        self._tasks_tray.hide()
        self._task_button.hide()
        self._summary_progress.hide()
        self.showMessage("就绪")

        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.setInterval(10_000)
        self._cleanup_timer.timeout.connect(self._cleanup_finished_tasks)
        self._cleanup_timer.start()

    def show_info(self, msg: str, timeout: int = 5000) -> None:
        """在左侧显示临时提示（毫秒超时，0 表示常驻至下一条覆盖）。"""
        self.showMessage(msg, timeout)

    def set_workspace_path(self, path: str) -> None:
        """保留 API 兼容；不在状态栏展示工作空间路径。"""
        del path

    def start_task(
        self,
        task_id: str,
        title: str,
        total: int = 0,
        current: int = 0,
        status_text: str = "",
    ) -> None:
        """登记或重置为进行中任务 ``total<=0`` 时在汇总条上显示为不确定进度。"""
        task = self._tasks.get(task_id)
        if task is None:
            task = _TaskState(task_id=task_id, title=title)
            self._tasks[task_id] = task
            self._task_order.append(task_id)
        task.title = title
        task.total = max(0, total)
        task.current = max(0, current)
        task.status_text = status_text
        task.state = "running"
        task.updated_at = monotonic()
        self._trim_tasks()
        self._refresh_task_widgets()

    def update_task(
        self,
        task_id: str,
        *,
        current: int | None = None,
        total: int | None = None,
        status_text: str | None = None,
        state: str | None = None,
    ) -> None:
        """增量更新；若任务尚不存在则以 ``task_id`` 为标题自动创建。"""
        task = self._tasks.get(task_id)
        if task is None:
            task = _TaskState(task_id=task_id, title=task_id)
            self._tasks[task_id] = task
            self._task_order.append(task_id)
        if current is not None:
            task.current = max(0, current)
        if total is not None:
            task.total = max(0, total)
        if status_text is not None:
            task.status_text = status_text
        if state is not None:
            task.state = state
        task.updated_at = monotonic()
        self._trim_tasks()
        self._refresh_task_widgets()

    def finish_task(
        self,
        task_id: str,
        status_text: str = "已完成",
        current: int | None = None,
        total: int | None = None,
    ) -> None:
        """标记完成并刷新展示（完成后按 TTL 自动清理）。"""
        self.update_task(
            task_id,
            current=current,
            total=total,
            status_text=status_text,
            state="completed",
        )

    def fail_task(self, task_id: str, status_text: str) -> None:
        """标记失败。"""
        self.update_task(task_id, status_text=status_text, state="failed")

    def _active_tasks(self) -> list[_TaskState]:
        return [t for t in self._ordered_tasks() if t.state == "running"]

    def _ordered_tasks(self) -> list[_TaskState]:
        return [self._tasks[tid] for tid in self._task_order if tid in self._tasks]

    def _trim_tasks(self) -> None:
        max_items = 12
        while len(self._task_order) > max_items:
            old_id = self._task_order.pop(0)
            self._tasks.pop(old_id, None)

    def _refresh_task_widgets(self) -> None:
        active_tasks = self._active_tasks()
        total_tasks = len(self._tasks)
        if active_tasks:
            self._task_button.setText(f"任务 {len(active_tasks)}")
            self._task_button.setToolTip("查看任务进度")
            self._tasks_tray.show()
            self._task_button.show()
            self._summary_progress.show()
        elif total_tasks:
            self._task_button.setText("任务 0")
            self._task_button.setToolTip("查看最近任务")
            self._tasks_tray.show()
            self._task_button.show()
            self._summary_progress.hide()
        else:
            self._tasks_tray.hide()
            self._task_button.hide()
            self._summary_progress.hide()

        determinate = [t for t in active_tasks if t.total > 0]
        indeterminate_count = sum(1 for t in active_tasks if t.total <= 0)
        if active_tasks:
            # 任一进行中任务未知总量时，汇总条使用不确定样式（0–0），避免与有总量任务混算误导。
            if indeterminate_count > 0:
                self._summary_progress.setRange(0, 0)
            else:
                total = sum(t.total for t in determinate)
                current = sum(min(t.current, t.total) for t in determinate)
                self._summary_progress.setRange(0, max(1, total))
                self._summary_progress.setValue(current)

        if self._task_dialog is not None:
            self._task_dialog.sync_tasks(
                self._ordered_tasks(),
                len(active_tasks),
                on_cancel=lambda tid: self.task_cancel_requested.emit(tid),
            )

    def _show_task_dialog(self) -> None:
        if self._task_dialog is None:
            self._task_dialog = _TaskProgressDialog(self)
        self._task_dialog.sync_tasks(
            self._ordered_tasks(),
            len(self._active_tasks()),
            on_cancel=lambda tid: self.task_cancel_requested.emit(tid),
        )
        self._task_dialog.show()
        self._task_dialog.raise_()
        self._task_dialog.activateWindow()

    def _cleanup_finished_tasks(self) -> None:
        now = monotonic()
        removed = False
        keep_ids: list[str] = []
        for task_id in self._task_order:
            task = self._tasks.get(task_id)
            if task is None:
                continue
            age = now - task.updated_at
            if task.state == "completed" and age > self.COMPLETED_TASK_TTL:
                self._tasks.pop(task_id, None)
                removed = True
                continue
            if task.state == "failed" and age > self.FAILED_TASK_TTL:
                self._tasks.pop(task_id, None)
                removed = True
                continue
            keep_ids.append(task_id)
        if removed:
            self._task_order = keep_ids
            self._refresh_task_widgets()


__all__ = ["AppStatusBar"]
