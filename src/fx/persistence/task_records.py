"""任务中心记录的持久化：读写工作空间 ``catalog.db`` 中的 ``task_record`` 表。

界面层只与 :class:`~fx.ui.generation_task_center.GenerationTaskCenter` 打交道；
本模块负责把内存记录落盘并在下次启动时读回，便于用户跨会话找回
「批量生成的文档」与「校验发现的损坏文档」。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from loguru import logger
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from fx.domain.generation_tasks import BatchGenerationTaskRecord
from fx.persistence.tables import TaskRecordRow

__all__ = ["TaskRecordRepository"]


def _dumps(value: Any) -> str | None:
    """把可序列化结构转成 JSON 文本；失败时返回 ``None`` 而不是中断保存。"""
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        logger.warning("任务记录字段无法序列化，已跳过: {!r}", type(value).__name__)
        return None


def _loads_rows(raw: str | None) -> list[tuple[int, str, str]] | None:
    """读回逐行结果；格式不符时返回 ``None``（旧记录兼容）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    out: list[tuple[int, str, str]] = []
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            continue
        try:
            out.append((int(item[0]), str(item[1]), str(item[2])))
        except (TypeError, ValueError):
            continue
    return out


def _loads_ids(raw: str | None) -> list[str | None] | None:
    """读回与逐行结果对齐的节点 id 列表。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    return [None if v is None else str(v) for v in data]


def _loads_paths(raw: str | None) -> list[str] | None:
    """读回本机结果路径；格式不符时返回 ``None``。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    paths = [str(item) for item in data if str(item).strip()]
    return paths or None


class TaskRecordRepository:
    """
    任务记录的存取门面。

    使用独立 ``Session`` 读写 ``task_record``，提交和回滚都不会碰到
    :class:`~fx.core.workspace.catalog.WorkspaceCatalog` 的主会话。
    调用方负责在关闭工作区时调用 :meth:`close`。
    """

    def __init__(self, session: Session) -> None:
        bind = session.get_bind()
        self._session = Session(bind)
        self._schema_ready = False

    def close(self) -> None:
        """关闭本仓储自己的会话。可重复调用。"""
        self._session.close()

    def ensure_schema(self) -> None:
        """惰性建表；老工作空间的 ``catalog.db`` 里可能还没有这张表。"""
        if self._schema_ready:
            return
        try:
            engine = self._session.get_bind()
            TaskRecordRow.__table__.create(engine, checkfirst=True)
            self._ensure_output_local_paths_column(engine)
            self._schema_ready = True
        except Exception:  # noqa: BLE001
            logger.warning("任务记录表创建失败，任务历史将只在本次会话内可见", exc_info=True)

    @staticmethod
    def _ensure_output_local_paths_column(engine: Any) -> None:
        """老工作空间的任务表没有本机路径列时补上一列。"""
        try:
            columns = {column["name"] for column in inspect(engine).get_columns("task_record")}
        except Exception:  # noqa: BLE001
            logger.warning("读取任务表结构失败，跳过本机路径列迁移", exc_info=True)
            return
        if "output_local_paths" in columns:
            return
        try:
            with engine.begin() as connection:
                connection.execute(text("ALTER TABLE task_record ADD COLUMN output_local_paths TEXT"))
        except Exception:  # noqa: BLE001
            logger.warning("补充任务表本机路径列失败", exc_info=True)

    def load_all(self, limit: int) -> list[BatchGenerationTaskRecord]:
        """按开始时间倒序读取最多 ``limit`` 条记录；任何异常都退回空列表。"""
        self.ensure_schema()
        try:
            statement = (
                select(TaskRecordRow)
                .order_by(TaskRecordRow.started_at.desc())  # type: ignore[attr-defined]
                .limit(max(1, limit))
            )
            rows = list(self._session.exec(statement))
        except Exception:  # noqa: BLE001
            logger.warning("读取任务历史失败，本次以空历史启动", exc_info=True)
            return []
        records: list[BatchGenerationTaskRecord] = []
        for row in rows:
            record = self._to_record(row)
            if record is not None:
                records.append(record)
        return records

    def save(self, record: BatchGenerationTaskRecord) -> None:
        """插入或更新一条记录。失败只记日志，不影响生成任务本身。"""
        self.ensure_schema()
        try:
            existing = self._session.get(TaskRecordRow, record.task_id)
            row = existing if existing is not None else TaskRecordRow(
                task_id=record.task_id,
                started_at=record.started_at,
            )
            self._apply(record, row)
            self._session.add(row)
            self._session.commit()
        except Exception:  # noqa: BLE001
            logger.warning("保存任务记录失败: task_id={}", record.task_id, exc_info=True)
            self._session.rollback()

    def delete(self, task_ids: list[str]) -> None:
        """删除指定记录（用于「清除已结束任务」）。"""
        if not task_ids:
            return
        self.ensure_schema()
        try:
            for task_id in task_ids:
                row = self._session.get(TaskRecordRow, task_id)
                if row is not None:
                    self._session.delete(row)
            self._session.commit()
        except Exception:  # noqa: BLE001
            logger.warning("删除任务记录失败", exc_info=True)
            self._session.rollback()

    def prune(self, keep_ids: set[str]) -> None:
        """只保留 ``keep_ids`` 中的记录，其余删除（对应记录条数上限）。"""
        self.ensure_schema()
        try:
            rows = list(self._session.exec(select(TaskRecordRow)))
            removed = False
            for row in rows:
                if row.task_id not in keep_ids:
                    self._session.delete(row)
                    removed = True
            if removed:
                self._session.commit()
        except Exception:  # noqa: BLE001
            logger.warning("裁剪任务历史失败", exc_info=True)
            self._session.rollback()

    def clear_finished(self) -> None:
        """删除所有非 ``running`` 状态的历史记录。"""
        self.ensure_schema()
        try:
            rows = list(self._session.exec(select(TaskRecordRow)))
            removed = False
            for row in rows:
                if row.state != "running":
                    self._session.delete(row)
                    removed = True
            if removed:
                self._session.commit()
        except Exception:  # noqa: BLE001
            logger.warning("清除已结束任务记录失败", exc_info=True)
            self._session.rollback()

    @staticmethod
    def _apply(record: BatchGenerationTaskRecord, row: TaskRecordRow) -> None:
        """把内存记录写入表行。"""
        row.title = record.title
        row.task_kind = record.task_kind
        row.data_source_name = record.data_source_name
        row.state = record.state
        row.started_at = record.started_at
        row.finished_at = record.finished_at
        row.total_rows = record.total_rows
        row.current = record.current
        row.status_message = record.status_message
        row.summary = record.summary
        row.error_detail = record.error_detail
        row.row_details = _dumps(record.row_details)
        row.row_detail_output_node_ids = _dumps(record.row_detail_output_node_ids)
        row.output_anchor_node_id = record.output_anchor_node_id
        row.output_display_path = record.output_display_path
        row.output_local_paths = _dumps(record.output_local_paths)

    @staticmethod
    def _to_record(row: TaskRecordRow) -> BatchGenerationTaskRecord | None:
        """把表行还原为领域对象；时间或必填字段异常时跳过该条。"""
        try:
            started = row.started_at
            if isinstance(started, str):
                started = datetime.fromisoformat(started)
            return BatchGenerationTaskRecord(
                task_id=row.task_id,
                title=row.title,
                data_source_name=row.data_source_name,
                state=row.state,
                started_at=started,
                finished_at=row.finished_at,
                total_rows=row.total_rows,
                current=row.current,
                status_message=row.status_message,
                summary=row.summary,
                error_detail=row.error_detail,
                row_details=_loads_rows(row.row_details),
                row_detail_output_node_ids=_loads_ids(row.row_detail_output_node_ids),
                output_anchor_node_id=row.output_anchor_node_id,
                output_display_path=row.output_display_path,
                output_local_paths=_loads_paths(getattr(row, "output_local_paths", None)),
                task_kind=row.task_kind,
            )
        except Exception:  # noqa: BLE001
            logger.warning("任务记录解析失败，已跳过: task_id={}", getattr(row, "task_id", "?"))
            return None
