"""架构依赖边界与运行时门禁。

静态检查用 AST 导入图锁住分层方向。运行时检查覆盖工作区状态机、
任务终态、损坏日志恢复、旁路同提交、旧代次拒写和关窗后的工作线程。
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QThread
from sqlmodel import Session

from fx.core.storage.blob_store import StoragePort
from fx.core.storage.commit_protocol import BlobCommitJournal
from fx.core.tasks.runtime import TaskRuntime, TaskState
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsError, VirtualFsService
from fx.core.workspace.catalog import WorkspaceCatalog, open_workspace_vfs
from fx.core.workspace.context import WorkspaceState
from fx.core.workspace.registry import AppPaths, WorkspaceRegistryService
from fx.core.workspace.session import WorkspaceSession
from fx.features.map.infrastructure.map_annotations.model import AnnotationDocument, PinAnnotation
from fx.features.map.infrastructure.map_annotations.sidecar import (
    load_annotations_for_map,
    write_sidecar_annotations,
)
from fx.persistence.session import registry_engine
from fx.presentation.adapters.qt_task_runtime import BackgroundTaskBoard
from fx.presentation.adapters.qt_task_worker import TaskBoundMixin
from fx.presentation.adapters.qt_worker_lifecycle import stop_qthread

SRC = Path(__file__).resolve().parents[1] / "src" / "fx"
FEATURES = SRC / "features"
_FORBIDDEN_DOMAIN = ("PySide6", "sqlmodel", "sqlalchemy", "fx.ui", "fx.presentation")
_CORE_FORBIDDEN = (
    "PySide6",
    "fx.ui",
    "fx.presentation",
    "fx.features",
    "fx.services",
)


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SRC).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return "fx" if not parts else "fx." + ".".join(parts)


def _resolve_from(module_name: str, node: ast.ImportFrom) -> str | None:
    """把相对导入收成绝对模块名，避免 ``from ..infrastructure`` 漏检。"""
    if node.level == 0:
        return node.module
    package_parts = module_name.split(".")
    if module_name != "fx" and not module_name.endswith(".__init__"):
        # 模块自身不是包时，相对导入从父包算起。
        package_parts = package_parts[:-1]
    if node.level > 1:
        trim = node.level - 1
        if trim >= len(package_parts):
            return node.module
        package_parts = package_parts[:-trim]
    if node.module:
        package_parts.append(node.module)
    return ".".join(package_parts) if package_parts else node.module


def _imports(path: Path) -> list[str]:
    """收集文件里的绝对导入，含相对导入展开后的模块名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module_name = _module_name(path)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_from(module_name, node)
            if resolved:
                found.append(resolved)
            if resolved:
                found.extend(f"{resolved}.{alias.name}" for alias in node.names if alias.name != "*")
    return found


def _existing_modules() -> dict[str, Path]:
    found: dict[str, Path] = {}
    for path in SRC.rglob("*.py"):
        found[_module_name(path)] = path
    return found


def test_domain_modules_do_not_depend_on_qt_or_orm() -> None:
    offenders: list[str] = []
    domain_roots = [SRC / "domain", *FEATURES.glob("*/domain")]
    for root in domain_roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            if "_sys.modules[__name__]" in path.read_text(encoding="utf-8"):
                continue
            for module in _imports(path):
                if module.startswith(_FORBIDDEN_DOMAIN):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def _is_other_feature_internal(module: str, owner: str) -> bool:
    """其他 Feature 只允许公开 Application API 与面板装配入口。"""
    if module == "fx.features.composition" or module.startswith("fx.features.composition."):
        return False
    if not module.startswith("fx.features."):
        return False
    parts = module.split(".")
    if len(parts) < 3:
        return False
    other = parts[2]
    if other in {owner, "composition"}:
        return False
    layer = parts[3] if len(parts) > 3 else ""
    if layer in {"", "application"}:
        return False
    if layer == "presentation" and len(parts) > 4 and parts[4] == "factory":
        return False
    return True


def test_features_do_not_import_other_feature_internals() -> None:
    offenders: list[str] = []
    for feature_dir in FEATURES.iterdir():
        if not feature_dir.is_dir():
            continue
        owner = feature_dir.name
        for path in feature_dir.rglob("*.py"):
            for module in _imports(path):
                if module == "fx.services" or module.startswith("fx.services."):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
                    continue
                if _is_other_feature_internal(module, owner):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_vfs_and_workspace_do_not_import_qt_adapters() -> None:
    offenders: list[str] = []
    for folder in (SRC / "core" / "vfs", SRC / "core" / "workspace", SRC / "core" / "tasks"):
        for path in folder.rglob("*.py"):
            for module in _imports(path):
                if module.startswith(("PySide6", "fx.ui", "fx.presentation")):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_does_not_import_legacy_services() -> None:
    """Core 不得反向依赖旧 ``fx.services`` 工具箱。"""
    offenders: list[str] = []
    core = SRC / "core"
    for path in core.rglob("*.py"):
        for module in _imports(path):
            if module == "fx.services" or module.startswith("fx.services."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_core_does_not_depend_on_presentation_features_or_legacy_services() -> None:
    """Core 不得依赖 Presentation、Feature 或旧 services。"""
    offenders: list[str] = []
    core = SRC / "core"
    for path in core.rglob("*.py"):
        for module in _imports(path):
            if module.startswith(_CORE_FORBIDDEN) or module in {"fx.features", "fx.services", "fx.ui", "fx.presentation"}:
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_features_ui_and_presentation_do_not_import_legacy_services() -> None:
    """Feature、界面与 Presentation 不得再导入旧 ``fx.services``。"""
    offenders: list[str] = []
    roots = [SRC / "features", SRC / "ui", SRC / "presentation"]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module == "fx.services" or module.startswith("fx.services."):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []
    assert not (SRC / "services").exists()


def test_core_does_not_import_features() -> None:
    offenders: list[str] = []
    core = SRC / "core"
    for path in core.rglob("*.py"):
        for module in _imports(path):
            if module == "fx.features" or module.startswith("fx.features."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_application_does_not_import_ui() -> None:
    offenders: list[str] = []
    roots = [SRC / "core", *FEATURES.glob("*/application")]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module.startswith(("fx.ui", "fx.presentation", "PySide6")):
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_application_does_not_import_infrastructure() -> None:
    """Feature Application 不得导入本层或跨层 Infrastructure。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/application/**/*.py"):
        for module in _imports(path):
            if ".infrastructure" in module or module.endswith(".infrastructure"):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_application_transitive_imports_exclude_qt_and_infrastructure() -> None:
    """导入 Map Application API / DTO 时，不得连带加载 Qt、Drawing 或 Infrastructure。"""
    import subprocess
    import sys

    script = """
import sys
import fx.features.map.application.api
import fx.features.map.application.dtos
bad = sorted(
    name
    for name in sys.modules
    if name.startswith("PySide6")
    or name.startswith("fx.features.map.drawing")
    or name.startswith("fx.features.map.infrastructure")
)
print("\\n".join(bad))
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )
    offenders = [line for line in completed.stdout.splitlines() if line.strip()]
    api = FEATURES / "map" / "application" / "api.py"
    text = api.read_text(encoding="utf-8")
    assert "fx.features.map.drawing.map_renderer" not in text
    assert "fx.features.map.application.dtos" in text
    assert offenders == []


def test_core_modules_have_no_import_cycles() -> None:
    modules = {
        name: path
        for name, path in _existing_modules().items()
        if name == "fx.core" or name.startswith("fx.core.")
    }
    graph: dict[str, set[str]] = {name: set() for name in modules}
    for name, path in modules.items():
        for imported in _imports(path):
            current = imported
            while current:
                if current in modules and current != name:
                    graph[name].add(current)
                    break
                if "." not in current:
                    break
                current = current.rsplit(".", 1)[0]

    visiting: set[str] = set()
    visited: set[str] = set()
    stack: list[str] = []
    cycles: list[str] = []

    def walk(node: str) -> None:
        visiting.add(node)
        stack.append(node)
        for nxt in sorted(graph[node]):
            if nxt in visiting:
                start = stack.index(nxt)
                cycles.append(" -> ".join([*stack[start:], nxt]))
            elif nxt not in visited:
                walk(nxt)
        stack.pop()
        visiting.remove(node)
        visited.add(node)

    for name in sorted(graph):
        if name not in visited:
            walk(name)
    assert cycles == []


def test_ui_and_presentation_do_not_import_feature_infrastructure() -> None:
    offenders: list[str] = []
    roots = [SRC / "ui", SRC / "presentation", *FEATURES.glob("*/presentation")]
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*.py"):
            for module in _imports(path):
                if module.startswith("fx.features.") and ".infrastructure" in module:
                    offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_feature_presentation_does_not_depend_on_feature_infrastructure() -> None:
    """Feature Presentation 经 Application API 进入用例，不直接依赖 Infrastructure。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/presentation/**/*.py"):
        for module in _imports(path):
            if module.startswith("fx.features.") and ".infrastructure" in module:
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []


def test_vfs_service_does_not_use_orm_rows() -> None:
    text = (SRC / "core" / "vfs" / "service.py").read_text(encoding="utf-8")
    assert "VfsNodeRow" not in text
    assert "fx.persistence.tables" not in text


def test_map_application_api_imports_domain_models() -> None:
    text = (FEATURES / "map" / "application" / "api.py").read_text(encoding="utf-8")
    assert "fx.features.map.domain.annotations" in text
    assert "fx.features.map.domain.document" in text
    assert "fx.features.map.domain.context" in text
    assert "fx.features.map.infrastructure.map_annotations.model" not in text
    assert "fx.features.map.infrastructure.ovital.model" not in text
    assert "fx.features.map.drawing.map_renderer" not in text
    assert "fx.features.map.application.dtos" in text


def test_qsettings_is_only_constructed_in_adapter() -> None:
    allowed = SRC / "presentation" / "adapters" / "qt_settings.py"
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        if path == allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if "QSettings(" in text:
            offenders.append(str(path.relative_to(SRC)))
        for module in _imports(path):
            if module == "PySide6.QtCore":
                tree = ast.parse(text, filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module == "PySide6.QtCore":
                        if any(alias.name == "QSettings" for alias in node.names):
                            offenders.append(f"{path.relative_to(SRC)} imports QSettings")
    assert offenders == []


_FEATURE_HOST_IMPLEMENTATIONS = (
    "fx.ui.host_shell",
    "fx.ui.worker_lifecycle",
    "fx.ui.user_preferences",
    "fx.ui.background_tasks",
    "fx.ui.task_worker",
    "fx.ui.signals",
    "fx.ui.components.status_bar",
    "fx.ui.generation_task_center",
    "fx.services",
)


def test_feature_presentation_does_not_import_host_implementations() -> None:
    """Feature Presentation 经 Host Port / Task Adapter / SettingsStore 使用宿主能力。"""
    offenders: list[str] = []
    for path in FEATURES.glob("*/presentation/**/*.py"):
        for module in _imports(path):
            if module == "fx.services" or module.startswith("fx.services."):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
                continue
            if module in _FEATURE_HOST_IMPLEMENTATIONS or any(
                module.startswith(prefix + ".") for prefix in _FEATURE_HOST_IMPLEMENTATIONS
            ):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert offenders == []
    assert not (SRC / "services").exists()
    for leftover in (
        SRC / "ui" / "host_shell.py",
        SRC / "ui" / "task_worker.py",
        SRC / "ui" / "worker_lifecycle.py",
        SRC / "ui" / "background_tasks.py",
        SRC / "ui" / "tabs" / "ovital_map_preview_tab.py",
        SRC / "ui" / "tabs" / "ovital_map_export_tab.py",
    ):
        assert not leftover.exists(), leftover


def test_map_renderer_does_not_import_ui_widgets() -> None:
    renderer = FEATURES / "map" / "drawing" / "map_renderer.py"
    text = renderer.read_text(encoding="utf-8")
    assert "fx.ui.widgets" not in text
    fetcher = FEATURES / "map" / "infrastructure" / "map_export" / "tile_fetcher.py"
    assert "fx.ui.widgets" not in fetcher.read_text(encoding="utf-8")


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[WorkspaceRegistryService]:
    """隔离的工作空间登记表，供运行时门禁使用。"""
    app_paths = AppPaths(tmp_path / "appdata")
    service = WorkspaceRegistryService(app_paths)
    service.ensure_schema()
    try:
        yield service
    finally:
        registry_engine(app_paths.app_data_dir).dispose()


def _close_for_reopen(session: WorkspaceSession) -> None:
    """按状态机顺序把已打开会话收到 CLOSED。"""
    session.begin_quiesce()
    session.close()
    assert session.state is WorkspaceState.CLOSED


def test_quiescing_rejects_new_workspace_tasks(registry: WorkspaceRegistryService) -> None:
    """``QUIESCING`` 拒绝新的 workspace-scoped 任务。"""
    created = registry.create_workspace("静默门禁")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    try:
        task_id, _token = runtime.start("打开中任务", workspace=context, binds_workspace=True)
        runtime.finish(task_id, TaskState.SUCCEEDED)
        session.begin_quiesce()
        assert session.state is WorkspaceState.QUIESCING
        with pytest.raises(RuntimeError, match="拒绝新"):
            runtime.start("静默中新任务", workspace=context, binds_workspace=True)
    finally:
        session.close()


def test_draining_rejects_writes(registry: WorkspaceRegistryService) -> None:
    """``DRAINING`` 拒绝写入。"""
    created = registry.create_workspace("排空门禁")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    guard = session.write_guard_for(context)
    observed: list[WorkspaceState] = []
    real_close = WorkspaceCatalog.close

    def _spy_close(self: WorkspaceCatalog) -> None:
        observed.append(session.state)
        with pytest.raises(VirtualFsError, match="不允许写入"):
            guard()
        with pytest.raises(VirtualFsError, match="不允许写入"):
            session.require_vfs().create_file(ROOT_NODE_ID, "drain.txt", b"no")
        real_close(self)

    session.begin_quiesce()
    catalog = session.require_catalog()
    catalog.close = _spy_close.__get__(catalog, WorkspaceCatalog)  # type: ignore[method-assign]
    session.close()
    assert observed == [WorkspaceState.DRAINING]


def test_illegal_task_transitions_fail() -> None:
    """非法状态迁移必须失败，终态不可再取消或改写。"""
    runtime = TaskRuntime()
    handle = runtime.start_handle("非法迁移")
    with pytest.raises(ValueError, match="不是终态"):
        runtime.complete(handle.task_id, TaskState.RUNNING)
    runtime.finish(handle.task_id, TaskState.SUCCEEDED)
    with pytest.raises(RuntimeError, match="终态"):
        runtime.request_cancel(handle.task_id)
    runtime.complete(handle.task_id, TaskState.FAILED)
    result = runtime.result_of(handle.task_id)
    assert result is not None
    assert result.state is TaskState.SUCCEEDED


def test_cancelled_task_cannot_commit(registry: WorkspaceRegistryService) -> None:
    """取消后的任务不得再通过写守卫提交结果。"""
    created = registry.create_workspace("取消拒写")
    session = WorkspaceSession(registry)
    session.open(created.id)
    context = session.context
    assert context is not None
    runtime = TaskRuntime()
    runtime.bind_workspace_session(session)
    handle = runtime.start_handle("导入", workspace=context, binds_workspace=True)

    class _Worker(TaskBoundMixin):
        def isInterruptionRequested(self) -> bool:
            return False

    worker = _Worker()
    worker.bind_task(handle.context, runtime)
    guarded = worker.guarded_vfs_open({"write_guard": session.write_guard_for(context)})
    vfs = session.require_vfs()
    vfs._write_guard = guarded["write_guard"]  # type: ignore[assignment]
    guarded["write_guard"]()
    vfs.create_file(ROOT_NODE_ID, "before-cancel.txt", b"ok")
    handle.cancel()
    with pytest.raises(VirtualFsError, match="取消"):
        guarded["write_guard"]()
    with pytest.raises(VirtualFsError, match="取消"):
        vfs.create_file(ROOT_NODE_ID, "after-cancel.txt", b"no")
    runtime.finish(handle.task_id, TaskState.CANCELLED)
    session.close()


def test_task_end_state_matches_real_result() -> None:
    """结束状态与真实结果一致：成功、失败、取消分别落终态。"""
    board = BackgroundTaskBoard()
    running = {"ok": True, "bad": True, "stop": True}
    board.track("ok", name="成功", cancellable=True, workspace_bound=False, running=lambda: running["ok"])
    board.track("bad", name="失败", cancellable=True, workspace_bound=False, running=lambda: running["bad"])
    board.track("stop", name="取消", cancellable=True, workspace_bound=False, running=lambda: running["stop"])
    board.note_outcome("bad", TaskState.FAILED, error="失败了")
    board.request_cancel("stop")
    running["ok"] = False
    running["bad"] = False
    running["stop"] = False
    board.untrack("ok")
    board.untrack("bad")
    board.untrack("stop")
    assert board.runtime.result_of("ok") is not None
    assert board.runtime.result_of("ok").state is TaskState.SUCCEEDED
    assert board.runtime.result_of("bad") is not None
    assert board.runtime.result_of("bad").state is TaskState.FAILED
    assert board.runtime.result_of("stop") is not None
    assert board.runtime.result_of("stop").state is TaskState.CANCELLED


def test_damaged_blob_journal_still_opens_and_recovers(registry: WorkspaceRegistryService) -> None:
    """损坏日志仍能打开工作区并完成恢复。"""
    summary = registry.create_workspace("损坏日志")
    root = Path(summary.root_path)
    storage = StoragePort(root)
    key = storage.write_blob(b"gate-truncated-journal")
    BlobCommitJournal(root).record_prepared(key)
    journal_path = root / "data" / "blob_commit_journal.jsonl"
    with journal_path.open("a", encoding="utf-8") as handle:
        handle.write('{"state": "prepared", "blob_key":\n')
        handle.write("{not-json\n")
        handle.write('{"state": "committed"')

    session = WorkspaceSession(registry)
    try:
        catalog = session.open(summary.id)
        assert session.state is WorkspaceState.OPEN
        assert not storage.exists(key)
        assert catalog.vfs().recover_blob_commits() == 0
        assert BlobCommitJournal(root).pending_keys() == set()
    finally:
        session.close()


def _ovobj_bytes() -> bytes:
    return b"OviO" + b"\x00" * 16


def test_sidecar_succeeds_or_fails_with_main_node(
    vfs_fixture: tuple[VirtualFsService, Session, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """主节点与旁路同成功或同失败。"""
    vfs, session, _root = vfs_fixture
    folder = vfs.create_folder(ROOT_NODE_ID, "地图")
    ovobj = vfs.create_file(folder.id, "现场.ovobj", _ovobj_bytes())
    sidecar = write_sidecar_annotations(
        vfs,
        ovobj,
        AnnotationDocument(
            pins=[PinAnnotation(id="p1", symbol_key="office", lon=105.84, lat=32.43, label="项目部")]
        ),
    )

    def boom() -> None:
        raise RuntimeError("commit failed")

    monkeypatch.setattr(session, "commit", boom)
    with pytest.raises(RuntimeError, match="commit failed"):
        vfs.delete_subtree(ovobj.id)
    monkeypatch.undo()
    session.rollback()
    assert vfs.get(ovobj.id) is not None
    assert vfs.get(sidecar.id) is not None
    restored = load_annotations_for_map(vfs, vfs.get(ovobj.id), b"")  # type: ignore[arg-type]
    assert restored.pins[0].label == "项目部"

    vfs.delete_subtree(ovobj.id)
    assert vfs.get(ovobj.id) is None
    assert vfs.get(sidecar.id) is None


def test_old_generation_task_cannot_write_new_workspace(registry: WorkspaceRegistryService) -> None:
    """旧 generation 任务不能写新工作区。"""
    first = registry.create_workspace("甲")
    second = registry.create_workspace("乙")
    session = WorkspaceSession(registry)
    session.open(first.id)
    stale = session.context
    assert stale is not None
    catalog = session.require_catalog()
    stale_kwargs = catalog.worker_open_kwargs()
    _close_for_reopen(session)
    session.open(second.id)
    try:
        guard = session.write_guard_for(stale)
        with pytest.raises(VirtualFsError, match="拒绝旧任务写入"):
            guard()
        stale_root = Path(registry.get(first.id).root_path)
        with open_workspace_vfs(
            stale_root,
            versions=stale_kwargs["versions"],  # type: ignore[arg-type]
            events=stale_kwargs["events"],  # type: ignore[arg-type]
            workspace_id=str(stale_kwargs["workspace_id"]),
            workspace_generation=int(stale_kwargs["workspace_generation"]),  # type: ignore[arg-type]
            write_guard=session.write_guard_for(stale),
        ) as stale_vfs:
            with pytest.raises(VirtualFsError, match="拒绝旧任务写入"):
                stale_vfs.create_file(ROOT_NODE_ID, "stale.txt", b"no")
        session.require_vfs().create_file(ROOT_NODE_ID, "fresh.txt", b"ok")
    finally:
        session.close()


class _HoldUntilCancelled(QThread, TaskBoundMixin):
    """关窗路径上的协作线程：收到取消后才结束。"""

    def run(self) -> None:  # type: ignore[override]
        while not self.is_cancel_requested():
            self.msleep(10)
        self.note_cancelled()


def test_window_close_path_leaves_no_worker_threads(qtbot) -> None:  # noqa: ARG001
    """关窗使用的排空路径结束后，不得留下工作线程，终态为取消。"""
    board = BackgroundTaskBoard()
    worker = _HoldUntilCancelled()
    handle = board.attach_worker(
        worker,
        task_id="close-gate",
        name="关窗任务",
        cancellable=True,
        workspace_bound=False,
    )
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)

    running = board.shutdown.blocking_tasks()
    assert running
    board.shutdown.request_cancel_all(tuple(running))
    for task in running:
        if task.cancellable:
            board.cancel(task.task_id)
            stop_qthread(worker, cooperative_ms=2000, runtime=board.runtime, task_id=task.task_id)
    qtbot.waitUntil(lambda: not worker.isRunning(), timeout=3000)
    board.complete_worker("close-gate", worker)
    board.snapshot()

    leftover = [item for item in (worker,) if item.isRunning()]
    assert leftover == []
    assert board.runtime.snapshot() == ()
    result = board.runtime.result_of(handle.task_id)
    assert result is not None
    assert result.state is TaskState.CANCELLED
    assert handle.token.is_cancelled


def test_main_window_close_leaves_no_worker_threads(tmp_path: Path, qtbot, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实主窗口关窗后没有遗留工作线程。Linux 上若宿主无法导入则跳过。"""
    try:
        from fx.ui.main_window import MainWindow
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"MainWindow 在当前平台无法导入: {exc}")

    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)

    app_paths = AppPaths(tmp_path / "appdata")
    registry = WorkspaceRegistryService(app_paths)
    registry.ensure_schema()
    workspace_id = registry.ensure_active_workspace("关窗空间")
    window = MainWindow(app_paths, workspace_id)
    qtbot.addWidget(window)
    worker = _HoldUntilCancelled()
    window.background_tasks.attach_worker(
        worker,
        task_id="main-close",
        name="主窗口关窗任务",
        cancellable=True,
        workspace_bound=False,
    )
    worker.start()
    qtbot.waitUntil(worker.isRunning, timeout=2000)
    try:
        window.close()
        qtbot.waitUntil(lambda: not worker.isRunning(), timeout=5000)
        leftover = [child for child in window.findChildren(QThread) if child.isRunning()]
        leftover.extend(item for item in (worker,) if item.isRunning())
        assert leftover == []
        result = window.background_tasks.runtime.result_of("main-close")
        if result is not None:
            assert result.state is TaskState.CANCELLED
    finally:
        if worker.isRunning():
            stop_qthread(worker, cooperative_ms=1000, allow_terminate=True)
        window.workspace.close()
        registry_engine(app_paths.app_data_dir).dispose()


def test_cancelling_success_is_recorded_as_cancelled() -> None:
    """取消中的任务即使报告成功，终态仍是取消。"""
    runtime = TaskRuntime()
    handle = runtime.start_handle("取消后成功")
    handle.cancel()
    runtime.complete(handle.task_id, TaskState.SUCCEEDED)
    result = runtime.result_of(handle.task_id)
    assert result is not None
    assert result.state is TaskState.CANCELLED

