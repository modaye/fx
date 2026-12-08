"""SQLModel 表定义：全局工作空间注册表 + 每工作空间目录树。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Column, UniqueConstraint
from sqlalchemy.types import JSON, Text
from sqlmodel import Field, SQLModel


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class WorkspaceRow(SQLModel, table=True):
    """
    全局注册表中的工作空间元数据。

    每个工作空间在磁盘上有独立目录：包含 catalog.db 与 data/。
    """

    __tablename__ = "workspace"

    id: str = Field(primary_key=True, max_length=64)
    name: str = Field(index=True, max_length=256)
    root_path: str = Field(unique=True, sa_column_kwargs={"nullable": False})
    created_at: datetime = Field(default_factory=_utc_now)
    last_opened_at: datetime | None = Field(default=None)
    """最近一次被打开的时间。切换列表按它倒序；空值表示尚未记录。"""


class VfsNodeRow(SQLModel, table=True):
    """
    单工作空间内的虚拟节点。

    - 同一父节点下 ``name`` 唯一（与计划 P0 一致）。
    - 文件夹节点的 ``storage_key`` 为空；文件节点指向 data/blobs 下相对键。
    """

    __tablename__ = "vfs_node"
    __table_args__ = (UniqueConstraint("parent_id", "name", name="uq_vfs_parent_name"),)

    id: str = Field(primary_key=True, max_length=64)
    parent_id: str | None = Field(
        default=None,
        foreign_key="vfs_node.id",
        index=True,
    )
    name: str = Field(max_length=512, index=True)
    kind: str = Field(max_length=32, index=True)
    order_index: int = Field(default=0, ge=0)
    storage_key: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    mime_type: str | None = Field(default=None, max_length=256)
    size_bytes: int | None = Field(default=None)
    extra: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    created_at: datetime = Field(default_factory=_utc_now)
    updated_at: datetime = Field(default_factory=_utc_now)

    def extra_json_parsed(self) -> dict[str, Any]:
        if isinstance(self.extra, dict):
            return self.extra
        if isinstance(self.extra, str):
            return json.loads(self.extra)
        return {}


class TaskRecordRow(SQLModel, table=True):
    """
    工作空间内的任务中心历史记录（跨会话保留）。

    只保留最近若干条（见 ``GenerationTaskCenter.MAX_RECORDS``），由调用方在写入后裁剪。
    ``row_details`` / ``row_detail_output_node_ids`` 以 JSON 数组存 ``Text``，
    避免依赖数据库对嵌套结构的支持差异；读取时做容错解析。
    """

    __tablename__ = "task_record"

    task_id: str = Field(primary_key=True, max_length=128)
    title: str = Field(default="", max_length=512)
    task_kind: str = Field(default="batch_generate", max_length=64, index=True)
    data_source_name: str = Field(default="", max_length=1024)
    state: str = Field(default="completed", max_length=32, index=True)
    started_at: datetime = Field(index=True)
    finished_at: datetime | None = Field(default=None)
    total_rows: int = Field(default=0)
    current: int = Field(default=0)
    status_message: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    summary: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    error_detail: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    row_details: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    row_detail_output_node_ids: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    output_anchor_node_id: str | None = Field(default=None, max_length=64)
    output_display_path: str = Field(default="", sa_column=Column(Text, nullable=False, default=""))
    output_local_paths: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    """本机结果文件路径的 JSON 数组。老库没有这一列时由仓库补上。"""
    created_at: datetime = Field(default_factory=_utc_now)
