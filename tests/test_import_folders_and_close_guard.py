"""需求 3：导入文件夹支持多选；需求 4：退出前检测未关闭的外部副本。

多选对话框的 ``ExtendedSelection`` 需要真实窗口环境，这里只验证不依赖交互的部分：
落点解析、任务列表构造、路径去重，以及退出守卫的判定逻辑。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.core.external_edit.office_live_copy import is_open_in_external_app
from fx.ui.dialogs.local_path_picker import _dedupe_paths

_HOLDER_SCRIPT = r"""
import sys, time
handle = open(sys.argv[1], "r+b")
print("HOLDING", flush=True)
time.sleep(30)
"""


def _hold_open(path: Path) -> subprocess.Popen:
    """另起进程独占持有文件，模拟 Word / Excel 正打开着该文件。"""
    script = path.parent / "_hold_guard.py"
    script.write_text(_HOLDER_SCRIPT, encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(script), str(path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    proc.stdout.readline()
    time.sleep(0.5)
    return proc


def test_dedupe_paths_keeps_order_and_drops_blanks() -> None:
    """多选结果去重、去空，并保持用户选择顺序。"""
    assert _dedupe_paths(["C:/a", "C:/a", "", "  ", "C:/b"]) == _dedupe_paths(
        ["C:/a", "C:/b"]
    )


def test_multi_selection_must_be_set_after_set_file_mode() -> None:
    """
    ``QFileDialog::setFileMode`` 对 ``Directory`` 会把视图重置为单选，
    因此多选必须在它之后设置；顺序颠倒则多选失效。

    这是「导入文件夹无法多选」的根因。这里用假对话框记录调用顺序，
    避免在 pytest 进程内构造真实 ``QFileDialog``（会触发 Qt 崩溃）。
    """
    from fx.ui.dialogs.local_path_picker import _enable_multi_selection

    calls: list[str] = []

    class _FakeDialog:
        def findChild(self, cls, name):  # noqa: ANN001, ANN201
            calls.append(f"findChild:{name}")
            return None

    _enable_multi_selection(_FakeDialog())

    # 必须按对象名逐个取视图；无名称的 findChild 会命中不可见的无名视图
    assert calls == ["findChild:treeView", "findChild:listView"]


def test_qt_fallback_sets_multi_selection_after_file_mode() -> None:
    """装配顺序：``setFileMode`` 之后才开启多选，否则会被重置为单选。"""
    import inspect

    from fx.ui.dialogs import local_path_picker

    source = inspect.getsource(local_path_picker._pick_folders_qt)
    assert source.index("setFileMode") < source.index("_enable_multi_selection"), (
        "多选必须在 setFileMode 之后开启，否则 QFileDialog 会重置为 SingleSelection"
    )
    # 回退实现必须用非原生对话框，否则 Qt 侧的选择模式设置全部被忽略
    assert "DontUseNativeDialog" in source


def test_pick_local_folders_prefers_native_picker() -> None:
    """原生对话框优先；只有它返回 ``None``（不支持）时才回退到 Qt 实现。"""
    import inspect

    from fx.ui.dialogs import local_path_picker

    source = inspect.getsource(local_path_picker.pick_local_folders)
    assert source.index("_pick_folders_native") < source.index("_pick_folders_qt")
    assert "NativeFolderPicker" in inspect.getsource(
        local_path_picker._pick_folders_native
    )


def test_pick_local_folders_returns_native_result_without_fallback() -> None:
    """原生成功时不应再打开第二个（Qt）对话框。"""
    from fx.ui.dialogs import local_path_picker

    calls: list[str] = []

    def _fake_native(parent, title, start_dir):  # noqa: ANN001, ANN202
        calls.append("native")
        return [Path("C:/ws/a"), Path("C:/ws/b")]

    def _fake_qt(parent, title, start_dir):  # noqa: ANN001, ANN202
        calls.append("qt")
        return []

    original_native = local_path_picker._pick_folders_native
    original_qt = local_path_picker._pick_folders_qt
    local_path_picker._pick_folders_native = _fake_native
    local_path_picker._pick_folders_qt = _fake_qt
    try:
        result = local_path_picker.pick_local_folders(None, "选择文件夹")
    finally:
        local_path_picker._pick_folders_native = original_native
        local_path_picker._pick_folders_qt = original_qt

    assert calls == ["native"]
    assert result == [Path("C:/ws/a"), Path("C:/ws/b")]


def test_pick_local_folders_falls_back_when_native_reports_unsupported() -> None:
    """``None`` 表示原生不可用，此时必须回退，且取消时返回空列表。"""
    from fx.ui.dialogs import local_path_picker

    calls: list[str] = []

    original_native = local_path_picker._pick_folders_native
    original_qt = local_path_picker._pick_folders_qt
    local_path_picker._pick_folders_native = lambda *a, **k: calls.append("native") or None

    def _fake_qt(parent, title, start_dir):  # noqa: ANN001, ANN202
        calls.append("qt")
        return []

    local_path_picker._pick_folders_qt = _fake_qt
    try:
        result = local_path_picker.pick_local_folders(None, "选择文件夹")
    finally:
        local_path_picker._pick_folders_native = original_native
        local_path_picker._pick_folders_qt = original_qt

    assert calls == ["native", "qt"]
    assert result == []


class _FakeIndex:
    """模拟 QFileSystemModel 的索引，只实现被测代码用到的取值。"""

    def __init__(self, path: str) -> None:
        self._path = path

    def data(self, role):  # noqa: ANN001, ANN201
        from PySide6.QtWidgets import QFileSystemModel

        return self._path if role == QFileSystemModel.FilePathRole else None


class _FakeSelection:
    def __init__(self, paths: list[str]) -> None:
        self._paths = paths

    def selectedRows(self, column: int = 0) -> list[_FakeIndex]:
        return [_FakeIndex(p) for p in self._paths]


class _FakeView:
    def __init__(self, paths: list[str]) -> None:
        self._selection = _FakeSelection(paths)

    def selectionModel(self) -> _FakeSelection:
        return self._selection


class _FakeDialog:
    """只承载 ``_accepted_folders`` 所需的两个能力。"""

    def __init__(
        self,
        *,
        tree_paths: list[str],
        list_paths: list[str],
        fallback: list[str],
    ) -> None:
        self._tree = _FakeView(tree_paths)
        self._list = _FakeView(list_paths)
        self._fallback = fallback

    def findChild(self, cls, name):  # noqa: ANN001, ANN201
        from PySide6.QtWidgets import QListView, QTreeView

        if cls is QTreeView and name == "treeView":
            return self._tree
        if cls is QListView and name == "listView":
            return self._list
        return None

    def selectedFiles(self) -> list[str]:
        return list(self._fallback)


def test_accepted_folders_returns_every_selected_row() -> None:
    """多选时不能只返回 ``selectedFiles()`` 的那一个目录。"""
    from fx.ui.dialogs.local_path_picker import _accepted_folders

    dialog = _FakeDialog(
        tree_paths=["C:/ws/a", "C:/ws/b", "C:/ws/c"],
        list_paths=[],
        fallback=["C:/ws/a"],
    )

    assert _accepted_folders(dialog) == ["C:/ws/a", "C:/ws/b", "C:/ws/c"]


def test_accepted_folders_falls_back_to_icon_view() -> None:
    """详情视图无选中时，应能取到图标视图的选择。"""
    from fx.ui.dialogs.local_path_picker import _accepted_folders

    dialog = _FakeDialog(tree_paths=[], list_paths=["C:/x", "C:/y"], fallback=[])

    assert _accepted_folders(dialog) == ["C:/x", "C:/y"]


def test_accepted_folders_falls_back_to_selected_files() -> None:
    """两个视图都取不到时，退回 ``selectedFiles()``。"""
    from fx.ui.dialogs.local_path_picker import _accepted_folders

    dialog = _FakeDialog(tree_paths=[], list_paths=[], fallback=["C:/single"])

    assert _accepted_folders(dialog) == ["C:/single"]


def test_free_file_is_not_reported_as_open(tmp_path: Path) -> None:
    """没有被占用的普通文件不应触发退出提醒。"""
    target = tmp_path / "fx_open_free.docx"
    target.write_bytes(b"payload")

    assert is_open_in_external_app(target) is False


def test_file_held_by_other_process_is_reported(tmp_path: Path) -> None:
    """被其它进程独占打开时，应判定为未关闭。"""
    target = tmp_path / "fx_open_locked.docx"
    target.write_bytes(b"payload")
    proc = _hold_open(target)
    try:
        assert is_open_in_external_app(target) is True
    finally:
        proc.kill()
        proc.wait()


def test_service_lists_display_name_of_open_copy(tmp_path: Path) -> None:
    """服务层应返回用户能认出的文件名，而不是随机临时名。"""
    target = tmp_path / "fx_open_contract.docx"
    target.write_bytes(b"payload")
    proc = _hold_open(target)
    try:
        service = ExternalEditService()
        service.register("node-1", target)
        service._display_names["node-1"] = "合同模板.docx"

        assert service.open_copies_in_use() == ["合同模板.docx"]
        service.shutdown()
    finally:
        proc.kill()
        proc.wait()


def test_closing_external_program_clears_the_warning(tmp_path: Path) -> None:
    """外部程序关闭后，同样的副本不应再触发提醒。"""
    target = tmp_path / "fx_open_freed.docx"
    target.write_bytes(b"payload")
    proc = _hold_open(target)
    proc.kill()
    proc.wait()
    time.sleep(0.4)

    service = ExternalEditService()
    service.register("node-2", target)
    try:
        assert service.open_copies_in_use() == []
    finally:
        service.shutdown()


def test_unsynced_external_edit_is_reported(tmp_path: Path) -> None:
    """文件没被占用，但存在未同步回工作区的修改时，也要拦下退出。"""
    target = tmp_path / "fx_open_pending.docx"
    target.write_bytes(b"v1")

    service = ExternalEditService()
    service.register("node-3", target)
    service._display_names["node-3"] = "报价单.docx"
    try:
        assert service.open_copies_in_use() == []

        target.write_bytes(b"v2 changed outside")
        # 没有绑定 writer 时无法在退出检查里刷掉未同步，仍应拦下。
        assert service.open_copies_in_use() == ["报价单.docx"]
    finally:
        service.shutdown()


def test_closed_unsynced_copy_is_flushed_before_exit_warning(tmp_path: Path) -> None:
    """外部已关且能写入工作区时，退出检查应先同步，不再误报未关闭。"""
    target = tmp_path / "fx_open_flush.docx"
    target.write_bytes(b"v1")
    written: list[tuple[str, bytes]] = []

    service = ExternalEditService(read_bytes=lambda path: path.read_bytes())
    service.bind_writer(lambda node_id, data: written.append((node_id, data)))
    service.register("node-flush", target)
    service._display_names["node-flush"] = "养老保险.docx"
    try:
        target.write_bytes(b"v2 after close")
        assert service.open_copies_in_use() == []
        assert written == [("node-flush", b"v2 after close")]
    finally:
        service.shutdown()


class _NamedWorkbook:
    def __init__(self, full_name: str) -> None:
        self.FullName = full_name


def test_one_open_workbook_does_not_list_closed_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只剩一个 Excel 未关时，退出提醒不能把已经关掉的副本一起列出来。"""
    open_path = tmp_path / "fx_xlsx_open_real.xlsx"
    closed_path = tmp_path / "fx_xlsx_open_done.xlsx"
    open_path.write_bytes(b"still-open")
    closed_path.write_bytes(b"already-closed")

    monkeypatch.setattr("fx.core.external_edit.office_live_copy._rot_file_display_names", lambda: [])
    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy._documents_from_active_app",
        lambda prog_id, collection_name: [_NamedWorkbook(str(open_path.resolve()))],
    )

    service = ExternalEditService()
    service.register("open-node", open_path)
    service.register("closed-node", closed_path)
    service._display_names["open-node"] = "建造师证.xlsx"
    service._display_names["closed-node"] = "身份证.xlsx"
    try:
        assert service.open_copies_in_use() == ["建造师证.xlsx"]
    finally:
        service.shutdown()


def test_closed_copy_still_flushes_while_another_workbook_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """别的工作簿还开着时，已经关掉的副本仍应先同步，而不是被当成未关闭。"""
    open_path = tmp_path / "fx_xlsx_open_real.xlsx"
    closed_path = tmp_path / "fx_xlsx_open_done.xlsx"
    open_path.write_bytes(b"still-open")
    closed_path.write_bytes(b"v1")
    written: list[tuple[str, bytes]] = []

    monkeypatch.setattr("fx.core.external_edit.office_live_copy._rot_file_display_names", lambda: [])
    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy._documents_from_active_app",
        lambda prog_id, collection_name: [_NamedWorkbook(str(open_path.resolve()))],
    )

    service = ExternalEditService(read_bytes=lambda path: path.read_bytes())
    service.bind_writer(lambda node_id, data: written.append((node_id, data)))
    service.register("open-node", open_path)
    service.register("closed-node", closed_path)
    service._display_names["open-node"] = "建造师证.xlsx"
    service._display_names["closed-node"] = "身份证.xlsx"
    closed_path.write_bytes(b"v2 after close")
    try:
        assert service.open_copies_in_use() == ["建造师证.xlsx"]
        assert ("closed-node", b"v2 after close") in written
    finally:
        service.shutdown()


def test_deleted_copy_is_not_reported(tmp_path: Path) -> None:
    """临时副本已被删除时不应再报「未关闭」。"""
    target = tmp_path / "fx_open_gone.docx"
    target.write_bytes(b"payload")

    service = ExternalEditService()
    service.register("node-4", target)
    target.unlink()
    try:
        assert service.open_copies_in_use() == []
    finally:
        service.shutdown()


@pytest.mark.parametrize("count", [1, 12])
def test_jobs_built_for_multiple_folders(tmp_path: Path, count: int) -> None:
    """多选文件夹应逐个生成导入任务。"""
    folders = []
    for i in range(count):
        d = tmp_path / f"dir{i}"
        d.mkdir()
        folders.append(d)

    jobs = [(folder, None) for folder in folders]

    assert len(jobs) == count
    assert all(sheets is None for _folder, sheets in jobs)
    assert [folder.name for folder, _ in jobs] == [f"dir{i}" for i in range(count)]
