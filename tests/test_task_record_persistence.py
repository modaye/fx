"""任务中心历史持久化：跨会话保留、残留 running 收尾、清除与裁剪。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlmodel import Session

from fx.core.vfs.service import ROOT_NODE_ID
from fx.core.workspace.catalog import WorkspaceCatalog
from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.persistence.session import catalog_engine, init_catalog_db
from fx.persistence.task_records import TaskRecordRepository
from fx.ui.generation_task_center import GenerationTaskCenter


class _FakeBatchResult:
    """最小化的批量生成结果替身。"""

    def __init__(
        self,
        *,
        success: int = 1,
        skipped: int = 0,
        failed: int = 0,
        created_node_ids: list[str] | None = None,
        row_details: list[tuple[int, str, str]] | None = None,
    ) -> None:
        self.success = success
        self.skipped = skipped
        self.failed = failed
        self.cancelled = False
        self.created_node_ids = created_node_ids or []
        self.errors: list[tuple[int, str]] = []
        self.row_details = row_details or []


@pytest.fixture
def repository(tmp_path: Path) -> Iterator[TaskRecordRepository]:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    repository = TaskRecordRepository(session)
    try:
        yield repository
    finally:
        repository.close()
        session.close()
        engine.dispose()


def test_completed_task_survives_restart(repository: TaskRecordRepository) -> None:
    """完成的任务应写入数据库，新实例能原样读回。"""
    center = GenerationTaskCenter(repository=repository)
    center.on_task_started("t1", "批量生成 Word", "数据表.xlsx", 3)
    center.on_task_finished(
        "t1",
        _FakeBatchResult(
            success=2,
            skipped=1,
            created_node_ids=["n1", "n2"],
            row_details=[(0, "成功", "A.docx"), (1, "成功", "B.docx"), (2, "跳过", "已存在")],
        ),
    )

    restored = GenerationTaskCenter(repository=repository).records_newest_first()

    assert len(restored) == 1
    rec = restored[0]
    assert rec.task_id == "t1"
    assert rec.title == "批量生成 Word"
    assert "成功 2" in rec.summary
    assert rec.row_details == [(0, "成功", "A.docx"), (1, "成功", "B.docx"), (2, "跳过", "已存在")]
    assert rec.row_detail_output_node_ids == ["n1", "n2", None]
    assert rec.output_local_paths is None


def test_local_output_paths_survive_restart(repository: TaskRecordRepository) -> None:
    """本机结果路径要随任务记录一起留下，下次打开还能选中。"""
    from fx.features.certificates.domain.scan_result import CertScanTaskResult

    center = GenerationTaskCenter(repository=repository)
    center.on_task_started("local", "证件有效期扫描", "证件", 1)
    center.on_task_finished(
        "local",
        CertScanTaskResult(
            report_display_path=r"D:\证件扫描结果\有效期.xlsx",
            report_local_path=Path(r"D:\证件扫描结果\有效期.xlsx"),
        ),
    )

    restored = GenerationTaskCenter(repository=repository).get_record("local")

    assert restored is not None
    assert restored.output_local_paths == [r"D:\证件扫描结果\有效期.xlsx"]
    assert restored.task_kind == "cert_scan"


def test_restart_turns_stale_running_into_failed(repository: TaskRecordRepository) -> None:
    """上次异常退出残留的 running 状态应被收尾为失败，而不是永远显示进行中。"""
    GenerationTaskCenter(repository=repository).on_task_started("t2", "未完成任务", "x.xlsx", 5)

    restored = GenerationTaskCenter(repository=repository).records_newest_first()

    assert restored[0].state == "failed"
    assert restored[0].summary


def test_stale_running_fix_is_persisted(repository: TaskRecordRepository) -> None:
    """收尾结果要回写数据库，否则再次启动仍会重复收尾。"""
    GenerationTaskCenter(repository=repository).on_task_started("t3", "未完成任务", "x.xlsx", 1)
    GenerationTaskCenter(repository=repository)  # 第一次收尾并回写

    again = GenerationTaskCenter(repository=repository).records_newest_first()

    assert again[0].state == "failed"


def test_clear_finished_removes_history(repository: TaskRecordRepository) -> None:
    """「清除已结束任务」需同时清库，重启后不再出现。"""
    center = GenerationTaskCenter(repository=repository)
    center.on_task_started("t4", "任务", "d.xlsx", 1)
    center.on_task_finished("t4", _FakeBatchResult())

    center.clear_finished()

    assert GenerationTaskCenter(repository=repository).records_newest_first() == []


def test_trim_keeps_newest_records(repository: TaskRecordRepository) -> None:
    """超出上限时只保留最新的记录，数据库同步裁剪。"""
    center = GenerationTaskCenter(repository=repository)
    center.MAX_RECORDS = 2
    for i in range(4):
        center.on_task_started(f"k{i}", f"任务{i}", "d.xlsx", 1)
        center.on_task_finished(f"k{i}", _FakeBatchResult())

    restored = GenerationTaskCenter(repository=repository).records_newest_first()

    assert len(restored) <= 2


def test_center_without_repository_stays_in_memory() -> None:
    """未配置仓库时功能照旧可用，只是不落盘。"""
    center = GenerationTaskCenter()
    center.on_task_started("t5", "任务", "d.xlsx", 1)
    center.on_task_finished("t5", _FakeBatchResult())

    assert len(center.records_newest_first()) == 1


def test_running_task_is_persisted_at_start(repository: TaskRecordRepository) -> None:
    """任务一开始就落盘，进程崩溃后仍能知道它曾存在。"""
    GenerationTaskCenter(repository=repository).on_task_started("t6", "进行中", "d.xlsx", 9)

    rows = repository.load_all(10)

    assert any(r.task_id == "t6" and r.state == "running" for r in rows)


def test_malformed_json_fields_do_not_break_loading(repository: TaskRecordRepository) -> None:
    """数据库里的坏 JSON 不能让整个历史列表加载失败。"""
    repository.save(
        BatchGenerationTaskRecord(
            task_id="bad",
            title="坏数据",
            data_source_name="x",
            state="completed",
            started_at=datetime.now() - timedelta(days=1),
            summary="s",
        )
    )
    from fx.persistence.tables import TaskRecordRow

    row = repository._session.get(TaskRecordRow, "bad")
    assert row is not None
    row.row_details = "{not json"
    repository._session.add(row)
    repository._session.commit()

    records = repository.load_all(10)

    assert len(records) == 1
    assert records[0].row_details is None


def _task_record(task_id: str) -> BatchGenerationTaskRecord:
    """构造一条可落盘的已完成任务记录。"""
    return BatchGenerationTaskRecord(
        task_id=task_id,
        title="独立会话",
        data_source_name="d.xlsx",
        state="completed",
        started_at=datetime.now(),
        summary="ok",
    )


def test_task_save_does_not_commit_open_vfs_unit_of_work(tmp_path: Path) -> None:
    """T-task-session：任务记录提交不得带走主 session 上未结束的 VFS 单元工作。"""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    vfs = catalog.vfs()
    repository = catalog.task_record_repository()
    try:
        assert repository._session is not catalog.session
        with pytest.raises(RuntimeError, match="rollback-uow"):
            with vfs.unit_of_work():
                vfs.create_file(ROOT_NODE_ID, "pending.txt", b"pending")
                repository.save(_task_record("task-session"))
                raise RuntimeError("rollback-uow")
        names = [child.name for child in vfs.list_children(ROOT_NODE_ID)]
        assert "pending.txt" not in names
        repository.save(_task_record("task-session"))
        assert any(item.task_id == "task-session" for item in repository.load_all(10))
    finally:
        catalog.close()

    reopened = WorkspaceCatalog(root)
    try:
        restored = reopened.task_record_repository().load_all(10)
        assert any(item.task_id == "task-session" for item in restored)
        names = [child.name for child in reopened.vfs().list_children(ROOT_NODE_ID)]
        assert "pending.txt" not in names
    finally:
        reopened.close()


def test_task_rollback_does_not_drop_uncommitted_vfs_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-task-session：任务记录 rollback 不得丢掉主 session 上尚未提交的 VFS 写入。"""
    root = tmp_path / "ws"
    root.mkdir()
    (root / "data").mkdir()
    init_catalog_db(root)
    catalog = WorkspaceCatalog(root)
    vfs = catalog.vfs()
    repository = catalog.task_record_repository()

    def _fail_commit() -> None:
        raise RuntimeError("task commit failed")

    try:
        with vfs.unit_of_work():
            vfs.create_file(ROOT_NODE_ID, "kept.txt", b"kept")
            monkeypatch.setattr(repository._session, "commit", _fail_commit)
            repository.save(_task_record("task-rollback"))
        names = [child.name for child in vfs.list_children(ROOT_NODE_ID)]
        assert "kept.txt" in names
        kept = vfs.find_child_file_by_name(ROOT_NODE_ID, "kept.txt")
        assert kept is not None
        assert vfs.read_file_bytes(kept.id) == b"kept"
    finally:
        catalog.close()
