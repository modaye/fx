"""任务取消板、导入落点和求解按钮文案。"""

from __future__ import annotations

import ast
from pathlib import Path

from fx.domain.goal_seek import GoalSeekPreset, MatchedGoalSeek
from fx.core.vfs.service import ROOT_NODE_ID
from fx.presentation.adapters.qt_task_runtime import DOCX2PDF_SLOT, BackgroundTaskBoard
from fx.ui.local_import_controller import import_target_folder_id
from fx.ui.tabs.spreadsheet_goal_seek import goal_seek_button_label


class _Node:
    def __init__(self, *, folder: bool) -> None:
        self.is_folder = folder


class _Vfs:
    def __init__(self, nodes: dict[str, _Node]) -> None:
        self._nodes = nodes

    def get(self, node_id: str) -> _Node | None:
        return self._nodes.get(node_id)


class _Index:
    def __init__(self, node_id: str | None, *, sheet: bool = False) -> None:
        self.node_id = node_id
        self.sheet = sheet


class _Model:
    def excel_sheet_from_index(self, index: _Index) -> object | None:
        return object() if index.sheet else None

    def node_id_from_index(self, index: _Index) -> str | None:
        return index.node_id


class _Worker:
    def __init__(self, *, running: bool = True) -> None:
        self.running = running
        self.deleted = False

    def isRunning(self) -> bool:
        return self.running

    def requestInterruption(self) -> None:
        self.running = False

    def wait(self, _milliseconds: int) -> bool:
        return not self.running

    def terminate(self) -> None:
        self.running = False

    def deleteLater(self) -> None:
        self.deleted = True


class _StatusBar:
    def __init__(self) -> None:
        self.failed: list[tuple[str, str]] = []

    def fail_task(self, task_id: str, message: str) -> None:
        self.failed.append((task_id, message))


def test_import_target_uses_first_selected_folder() -> None:
    vfs = _Vfs({"file": _Node(folder=False), "dir": _Node(folder=True)})
    model = _Model()
    selected = [_Index("file"), _Index(None, sheet=True), _Index("dir")]
    assert import_target_folder_id(vfs, model, selected) == "dir"


def test_import_target_falls_back_to_root() -> None:
    vfs = _Vfs({"file": _Node(folder=False)})
    assert import_target_folder_id(vfs, _Model(), [_Index("file")]) == ROOT_NODE_ID
    assert import_target_folder_id(None, _Model(), []) == ROOT_NODE_ID


def test_unknown_task_cancel_is_not_claimed() -> None:
    board = BackgroundTaskBoard()
    assert board.cancel("batch-docx-1") is False


def test_exclusive_slot_cancel_stops_worker_and_clears_registration() -> None:
    board = BackgroundTaskBoard()
    cleaned: list[str] = []
    slot = board.install(DOCX2PDF_SLOT, cooperative_ms=0, terminate_wait_ms=10, on_aborted=lambda: cleaned.append("abort"))
    status = _StatusBar()
    worker = _Worker()
    slot.occupy(
        task_id="docx2pdf-1",
        worker=worker,  # type: ignore[arg-type]
        cleanup=lambda: cleaned.append("files"),
        status_bar=status,
    )
    assert slot.is_running()
    assert board.cancel("docx2pdf-1") is True
    assert worker.deleted
    assert "abort" in cleaned
    assert "files" in cleaned
    assert status.failed == [("docx2pdf-1", "已取消")]
    assert board.cancel("docx2pdf-1") is False


def test_goal_seek_button_uses_preset_label() -> None:
    matched = MatchedGoalSeek(
        preset=GoalSeekPreset("id", "封网后", "a", "b"),
        goal_header="目标",
        var_header="变量",
    )
    assert goal_seek_button_label(matched) == "封网后(变量)求解"
    blank = MatchedGoalSeek(
        preset=GoalSeekPreset("id", "  ", "a", "b"),
        goal_header="目标",
        var_header="变量",
    )
    assert goal_seek_button_label(blank) == "(变量)求解"


def test_main_window_private_attributes_are_defined() -> None:
    """菜单如果连到已删除的方法，启动时才会炸。这里在不打开窗口的情况下先拦住。"""
    source = Path(__file__).resolve().parents[1] / "src" / "fx" / "ui" / "main_window.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    window = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
    methods: set[str] = set()
    assigned: set[str] = set()
    for item in window.body:
        if isinstance(item, ast.FunctionDef):
            methods.add(item.name)
            for child in ast.walk(item):
                if (
                    isinstance(child, ast.Attribute)
                    and isinstance(child.value, ast.Name)
                    and child.value.id == "self"
                    and isinstance(child.ctx, ast.Store)
                ):
                    assigned.add(child.attr)
    missing: list[str] = []
    for item in window.body:
        if not isinstance(item, ast.FunctionDef):
            continue
        for child in ast.walk(item):
            if not isinstance(child, ast.Attribute) or not isinstance(child.ctx, ast.Load):
                continue
            if not isinstance(child.value, ast.Name) or child.value.id != "self":
                continue
            if not child.attr.startswith("_"):
                continue
            if child.attr in methods or child.attr in assigned:
                continue
            missing.append(f"{item.name}:{child.lineno} self.{child.attr}")
    assert missing == []


def test_staticmethods_are_not_instance_slots() -> None:
    """被标成 staticmethod 后又拿 self 用，按钮的 bool 会灌进 self，一点就崩。"""
    root = Path(__file__).resolve().parents[1] / "src" / "fx" / "ui"
    bad: list[str] = []
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or not node.args.args:
                continue
            if node.args.args[0].arg != "self":
                continue
            for deco in node.decorator_list:
                name = deco.id if isinstance(deco, ast.Name) else getattr(deco, "attr", "")
                if name == "staticmethod":
                    bad.append(f"{path.name}:{node.lineno} {node.name}")
    assert bad == []
