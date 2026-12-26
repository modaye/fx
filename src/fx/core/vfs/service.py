"""虚拟文件树用例服务：CRUD、移动、排序、回收站、本地导入（复制到 data/blobs）。

命名规则、回收站、冲突消解与本地导入的可独立测试实现放在 :mod:`fx.core.vfs` 包；
本模块持有会话与存储端口，是所有调用方的唯一入口，并转出 ``ROOT_NODE_ID`` 等跨层约定。
"""

from __future__ import annotations

import mimetypes
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from sqlmodel import Session

from loguru import logger

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.domain.windows_filename import sanitize_windows_filename, windows_filename_problem
from fx.persistence.repository import NodeRepository
from fx.core.vfs.conflicts import ConflictResolver
from fx.core.vfs.local_import import LocalImporter
from fx.core.vfs.naming import (
    accept_node_name,
    copy_name,
    find_child_by_name,
    same_fs_name,
    unique_name,
)
from fx.core.vfs.recycle_bin import RecycleBinService
from fx.core.vfs.spec import (
    FX_RECYCLE_BIN_MARKER_KEY,
    FX_TRASHED_FROM_PARENT_ID_KEY,
    RECYCLE_BIN_FOLDER_NAME,
    ROOT_NODE_ID,
    ImportCancelled,
    VirtualFsError,
)
from fx.core.events.publisher import EventPublisherPort
from fx.core.events.workspace_types import (
    NodeContentChanged,
    NodeMetaChanged,
    NodeStructureChanged,
    Origin,
    current_origin,
)
from fx.core.workspace.versions import ContentVersions
from fx.core.storage.commit_protocol import BlobCommitJournal
from fx.core.storage.blob_store import StoragePort, hold_workspace_blob_lock
from fx.domain.storage_spec import is_managed_blob_key
from fx.core.vfs.sidecar_hooks import SidecarClonePlan, SidecarFollow, get_sidecar_hooks

_UOW_INFO_KEY = "fx_virtual_fs_uow"


class _SharedUnitOfWork:
    """同一 SQLAlchemy session 上各 VFS 实例共用的单元工作状态。"""

    def __init__(self) -> None:
        self.depth = 0
        self.events: list[object] = []
        self.blobs: list[str] = []
        self.journal_keys: list[str] = []
        self.blob_releases: list[str] = []
        self.forget_ids: list[str] = []


def _unit_of_work_for(session: Session) -> _SharedUnitOfWork:
    """取出或创建挂在该 session 上的单元工作状态。"""
    state = session.info.get(_UOW_INFO_KEY)
    if isinstance(state, _SharedUnitOfWork):
        return state
    state = _SharedUnitOfWork()
    session.info[_UOW_INFO_KEY] = state
    return state


class VirtualFsService:
    """
    协调元数据（SQLModel）与字节（StoragePort）。

    ``versions`` 与 ``events`` 由 :class:`~fx.core.workspace.catalog.WorkspaceCatalog`
    注入，整个工作区共享：每次 ``catalog.vfs()`` 都会新建一个本类实例，
    代次若挂在实例上，另一个页签读到的代次就对不上，去重会失效。
    """

    def __init__(
        self,
        session: Session,
        storage: StoragePort,
        *,
        versions: ContentVersions | None = None,
        events: EventPublisherPort | None = None,
        workspace_id: str | None = None,
        workspace_generation: int | None = None,
        write_guard: Callable[[], None] | None = None,
    ) -> None:
        self._session = session
        self._storage = storage
        self._versions = versions
        self._events = events
        self._workspace_id = workspace_id
        self._workspace_generation = workspace_generation
        self._write_guard = write_guard
        self._journal = BlobCommitJournal(storage.workspace_root)
        self._repo = NodeRepository(session)
        self._bin = RecycleBinService(self)
        self._conflicts = ConflictResolver(self)
        self._importer = LocalImporter(self)
        self._applying_sidecar = False
        """正在落实旁路计划。此时不再二次规划，避免钩子重入。"""
        _unit_of_work_for(session)

    @property
    def _uow(self) -> _SharedUnitOfWork:
        return _unit_of_work_for(self._session)

    @property
    def _uow_depth(self) -> int:
        """单元工作嵌套层数。大于 0 时写入只 flush，由最外层统一提交。"""
        return self._uow.depth

    @_uow_depth.setter
    def _uow_depth(self, value: int) -> None:
        self._uow.depth = value

    @property
    def _uow_events(self) -> list[object]:
        """单元工作内攒下的待发事件。提交成功后才投递。"""
        return self._uow.events

    @_uow_events.setter
    def _uow_events(self, value: list[object]) -> None:
        self._uow.events = value

    @property
    def _uow_blobs(self) -> list[str]:
        """单元工作内新写入的 blob 键。回滚后按引用计数回收。"""
        return self._uow.blobs

    @_uow_blobs.setter
    def _uow_blobs(self, value: list[str]) -> None:
        self._uow.blobs = value

    @property
    def _uow_journal_keys(self) -> list[str]:
        """单元工作里已经 prepared、尚未随外层提交标记 committed 的 blob 键。"""
        return self._uow.journal_keys

    @_uow_journal_keys.setter
    def _uow_journal_keys(self, value: list[str]) -> None:
        self._uow.journal_keys = value

    @property
    def _uow_blob_releases(self) -> list[str]:
        """单元工作内删掉的节点所引用的 blob。提交成功后才按引用计数回收。"""
        return self._uow.blob_releases

    @_uow_blob_releases.setter
    def _uow_blob_releases(self, value: list[str]) -> None:
        self._uow.blob_releases = value

    @property
    def _uow_forget_ids(self) -> list[str]:
        """单元工作内删除的节点 id。提交成功后才丢掉内容代次。"""
        return self._uow.forget_ids

    @_uow_forget_ids.setter
    def _uow_forget_ids(self, value: list[str]) -> None:
        self._uow.forget_ids = value

    # -- 变更发布 --
    #
    # 发布点一律放在写库成功之后：commit 抛异常会走 rollback 分支并 raise，
    # 永远到不了发布那一行，因此回滚不会产生事件。

    def _publish_content(self, node_id: str) -> None:
        """
        文件字节变了。

        代次推进与是否发事件分开：只要注入了 ``ContentVersions`` 就 bump，
        这样 ``events is None`` 时 ``read_snapshot`` 也不会命中旧字节。
        """
        generation = 0
        if self._versions is not None:
            generation = self._versions.bump(node_id)
        if self._events is None:
            return
        self._queue_event(NodeContentChanged(node_id, generation, current_origin()))

    def _publish_meta(self, node_id: str, keys: Iterable[str] = ()) -> None:
        """元数据变了。``keys`` 为空表示整份都当作变了。"""
        if self._events is None:
            return
        self._queue_event(NodeMetaChanged(node_id, frozenset(keys), current_origin()))

    def _publish_structure(
        self,
        parent_ids: Iterable[str],
        node_ids: Iterable[str],
        kind: str,
    ) -> None:
        """节点增删改移。带受影响父节点，树可以只刷新这些行。"""
        if self._events is None:
            return
        self._queue_event(
            NodeStructureChanged(
                frozenset(parent_ids),
                frozenset(node_ids),
                kind,
                current_origin(),
            )
        )

    # -- 单元工作 --

    @contextmanager
    def unit_of_work(self) -> Iterator[None]:
        """
        把这一段里的多次写入合成一次提交。

        批量生成几百个文件时，逐个 ``create_file`` 各提交一次，每次一次 fsync，
        总耗时里有相当一部分花在这里。事务里只做数据库改动，blob 仍然逐份原子落盘。

        进入时开启事务，退出时统一提交；中途抛异常整体回滚，已落盘的 blob
        在回滚后按引用计数清理。进程若在回收前退出，打开工作区时的孤儿扫描会再收一次。

        事件在提交之后才发：回滚不会让订阅方看到不存在的变更。
        """
        if self._uow_depth:
            # 嵌套调用并入外层事务，但用保存点隔离：内层失败即使被外层接住，也不能提交内层写入。
            with self._nested_unit_of_work():
                yield
            return

        self._ensure_writable()
        # 从首次 blob 写入一直持锁到提交后回收，堵住另一套 session 在窗口里删文件。
        with self._hold_blob_lock():
            self._uow_depth = 1
            pending_events = self._uow_events
            pending_events.clear()
            self._uow_blobs.clear()
            self._uow_journal_keys.clear()
            self._uow_blob_releases.clear()
            self._uow_forget_ids.clear()
            try:
                yield
            except BaseException:
                self._session.rollback()
                self._uow_depth = 0
                self._uow_events = []
                self._uow_journal_keys = []
                self._uow_blob_releases = []
                self._uow_forget_ids = []
                self._reclaim_uow_blobs()
                raise
            self._uow_depth = 0
            try:
                # 整段写入在这里一次性提交。失败时回滚，并且不发任何事件。
                self._session.commit()
            except BaseException:
                self._session.rollback()
                self._uow_events = []
                self._uow_journal_keys = []
                self._uow_blob_releases = []
                self._uow_forget_ids = []
                self._reclaim_uow_blobs()
                raise
            self._commit_uow_journal()
            self._uow_blobs.clear()
            try:
                self._flush_uow_deletes()
            except Exception:  # noqa: BLE001
                logger.exception("提交后回收 blob 失败，写入已经生效")
            events = list(pending_events)
            self._uow_events = []
            for event in events:
                self._publish_now(event)

    def _ensure_writable(self) -> None:
        """写入前确认这次打开仍然有效。"""
        if self._write_guard is not None:
            self._write_guard()

    def _hold_blob_lock(self) -> AbstractContextManager[None]:
        """工作区级 blob 锁：写入、提交与按引用计数删除必须串行。"""
        return hold_workspace_blob_lock(self._storage.workspace_root)

    def _flush_if_needed(self) -> None:
        """单元工作内只 flush 不提交，退出时统一提交。非单元工作的 commit 失败必须先 rollback。"""
        self._ensure_writable()
        if self._uow_depth:
            self._session.flush()
            return
        try:
            self._session.commit()
        except BaseException:
            self._session.rollback()
            raise

    def _refresh_node(self, node_id: str) -> None:
        """单元工作内不能 ``refresh``：那会立刻查库，事务还没提交。"""
        if self._uow_depth:
            self._session.flush()
            return
        self._repo.refresh_node(node_id)

    def _queue_event(self, event: object) -> None:
        """单元工作内先攒着，提交成功后再发。"""
        if self._uow_depth:
            self._uow_events.append(event)
            return
        self._publish_now(event)

    def _publish_now(self, event: object) -> None:
        """提交成功后发布。通知失败只记日志，不能让已经落库的写入看起来失败。"""
        if self._events is None:
            return
        try:
            self._events.publish(event)
        except Exception:  # noqa: BLE001
            logger.exception("提交后发布事件失败，写入已经生效")

    @contextmanager
    def _nested_unit_of_work(self) -> Iterator[None]:
        """
        在外层单元工作里开保存点。

        内层成功则释放保存点；内层失败则回到保存点，并丢掉这一层记下的事件与 blob 回收计划。
        """
        event_mark = len(self._uow_events)
        blob_mark = len(self._uow_blobs)
        journal_mark = len(self._uow_journal_keys)
        release_mark = len(self._uow_blob_releases)
        forget_mark = len(self._uow_forget_ids)
        nested = self._session.begin_nested()
        self._uow_depth += 1
        try:
            try:
                yield
            except BaseException:
                nested.rollback()
                leftover_blobs = self._uow_blobs[blob_mark:]
                self._uow_events = self._uow_events[:event_mark]
                self._uow_blobs = self._uow_blobs[:blob_mark]
                self._uow_journal_keys = self._uow_journal_keys[:journal_mark]
                self._uow_blob_releases = self._uow_blob_releases[:release_mark]
                self._uow_forget_ids = self._uow_forget_ids[:forget_mark]
                for key in leftover_blobs:
                    self._release_blob_if_unused(key)
                raise
            nested.commit()
        finally:
            self._uow_depth -= 1

    def _run_coordinated(self, action: Callable[[], Any]) -> Any:
        """主节点与旁路的变更放进同一次提交。已在单元工作内时并入外层。"""
        if self._uow_depth:
            return action()
        with self.unit_of_work():
            return action()

    def _should_plan_sidecar(self, node_id: str) -> bool:
        """处理旁路节点本身时不再规划旁路，避免钩子重入。"""
        if self._applying_sidecar:
            return False
        node = self._repo.get(node_id)
        return node is None or not get_sidecar_hooks().is_hidden_sidecar(node)

    def _apply_sidecar_follows(self, follows: tuple[SidecarFollow, ...]) -> None:
        """按计划改旁路名称和父目录。调用期间关闭二次规划。"""
        if not follows:
            return
        previous = self._applying_sidecar
        self._applying_sidecar = True
        try:
            for item in follows:
                current = self._repo.get(item.node_id)
                if current is None:
                    continue
                if item.name and item.name != current.name:
                    self.rename(item.node_id, item.name)
                if item.parent_id:
                    latest = self._repo.get(item.node_id)
                    if latest is not None and latest.parent_id != item.parent_id:
                        self.move(item.node_id, item.parent_id)
        finally:
            self._applying_sidecar = previous

    def _apply_sidecar_clone(self, cloned_id: str, plan: SidecarClonePlan) -> None:
        """按计划复制旁路，并把副本挂到新的主文件上。"""
        previous = self._applying_sidecar
        self._applying_sidecar = True
        try:
            cloned = self._repo.get(cloned_id)
            if cloned is None or cloned.parent_id is None:
                return
            copy_id: str | None = None
            if plan.source_sidecar_id and plan.sidecar_name:
                source = self._repo.get(plan.source_sidecar_id)
                if source is not None and source.is_file:
                    payload = self.read_file_bytes(source.id)
                    copy = self.create_file(
                        cloned.parent_id,
                        plan.sidecar_name,
                        payload,
                        extra=dict(plan.sidecar_extra),
                    )
                    copy_id = copy.id
            patch = dict(plan.owner_extra_patch)
            if copy_id is not None and plan.owner_link_key:
                patch[plan.owner_link_key] = copy_id
            if patch:
                self.merge_node_extra(cloned_id, patch)
        finally:
            self._applying_sidecar = previous

    def _flush_uow_deletes(self) -> None:
        """提交成功后回收已删除节点的 blob 和内容代次。"""
        keys = list(dict.fromkeys(self._uow_blob_releases))
        forgotten = list(dict.fromkeys(self._uow_forget_ids))
        self._uow_blob_releases = []
        self._uow_forget_ids = []
        for key in keys:
            try:
                self._release_blob_if_unused(key)
            except Exception:  # noqa: BLE001
                logger.exception("提交后回收 blob 失败: {}", key)
        if self._versions is None:
            return
        for node_id in forgotten:
            self._versions.forget(node_id)

    # -- 查询 --
    def get(self, node_id: str) -> NodeDTO | None:
        return self._repo.get(node_id)

    def node_display_path(self, node_id: str) -> str | None:
        """从工作空间根到该节点的名称路径，用 `` / `` 连接。节点不存在时返回 ``None``。"""
        parts: list[str] = []
        cur = self.get(node_id)
        if cur is None:
            return None
        guard = 0
        while cur is not None and guard < 64:
            if cur.id != ROOT_NODE_ID:
                parts.append(cur.name)
            parent_id = cur.parent_id
            if not parent_id:
                break
            cur = self.get(parent_id)
            guard += 1
        parts.reverse()
        return " / ".join(parts) if parts else None

    def list_children(self, parent_id: str | None) -> list[NodeDTO]:
        return self._repo.list_children(parent_id)

    def child_name_exists(self, parent_id: str | None, name: str, *, exclude_id: str | None = None) -> bool:
        """同一父级下是否已存在同名子节点（``exclude_id`` 用于改名/移动时排除自身）。"""
        return self._repo.child_name_exists(parent_id, name, exclude_id=exclude_id)

    def list_children_ordered(self, parent_id: str) -> list[NodeDTO]:
        """与目录树展示一致的直接子节点列表（含根下回收站置末规则）。"""
        return self._bin.order_for_ui(parent_id)

    def ordered_child_ids(self, parent_id: str) -> list[str]:
        """
        与目录树模型一致的直接子节点 id 顺序。

        根目录下若存在系统「回收站」文件夹且尚未排在末尾，则移至末尾；
        与 :meth:`fx.ui.tree_model.VfsTreeModel` 内缓存规则一致，供删除/移动等计算行号使用。
        """
        return [n.id for n in self.list_children_ordered(parent_id)]

    def folder_has_children(self, parent_id: str) -> bool:
        """父文件夹是否含直接子节点（轻量查询）。"""
        return self._repo.folder_has_children(parent_id)

    def child_counts_for_parents(self, parent_ids: list[str]) -> dict[str, int]:
        """各父 id 的直接子节点个数（树展开时批量预取子文件夹是否有箭头）。"""
        return self._repo.child_counts_for_parents(parent_ids)

    def root_id(self) -> str:
        return ROOT_NODE_ID

    def subtree_node_ids(self, root_id: str) -> frozenset[str]:
        """返回子树内全部节点 id（含 ``root_id`` 自身），用于视图层清理缓存。"""
        return frozenset(self._repo.collect_descendant_ids(root_id))

    def list_all_nodes(self) -> list[NodeDTO]:
        """工作空间全部节点（单次 SQL）；供全局筛选等批量遍历场景。"""
        return self._repo.list_all_nodes()

    def node_depth(self, node_id: str) -> int:
        """节点到虚拟根的距离（根的直接子为 1）。"""
        d = 0
        cur: str | None = node_id
        while cur and cur != ROOT_NODE_ID:
            n = self.get(cur)
            if n is None:
                break
            cur = n.parent_id
            d += 1
        return d

    # -- 新建 --
    def _next_order(self, parent_id: str | None) -> int:
        children = self._repo.list_children(parent_id)
        if not children:
            return 0
        return max(c.order_index for c in children) + 1

    def create_folder(self, parent_id: str, name: str) -> NodeDTO:
        # 根下已有回收站时，创建与置末必须同一次提交，避免置末失败留下半成功节点。
        if parent_id == ROOT_NODE_ID and not self._uow_depth:
            with self.unit_of_work():
                return self.create_folder(parent_id, name)
        name = accept_node_name(name)
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")
        self._reject_reference_directory_parent(parent)
        if self._repo.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        node_id = str(uuid.uuid4())
        self._repo.create_node(
            node_id=node_id,
            parent_id=parent_id,
            name=name,
            kind=NodeKind.FOLDER.value,
            order_index=self._next_order(parent_id),
            storage_key=None,
            mime_type="inode/directory",
            size_bytes=None,
            extra={},
        )
        self._flush_if_needed()
        self._refresh_node(node_id)
        if parent_id == ROOT_NODE_ID:
            self._bin.pin_last_under_root()
        node = self._repo.get(node_id)
        self._publish_structure((parent_id,), (node_id,), "created")
        return node  # type: ignore[return-value]

    def create_file(
        self,
        parent_id: str,
        name: str,
        data: bytes | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        if not self._uow_depth:
            with self._hold_blob_lock():
                if parent_id == ROOT_NODE_ID:
                    with self.unit_of_work():
                        return self.create_file(parent_id, name, data, extra=extra)
                return self._create_file_committed(parent_id, name, data, extra=extra)
        return self._create_file_committed(parent_id, name, data, extra=extra)

    def _create_file_committed(
        self,
        parent_id: str,
        name: str,
        data: bytes | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> NodeDTO:
        """新建文件的落库实现。调用方负责根下单元工作与 blob 锁。"""
        name = accept_node_name(name)
        parent = self._repo.get(parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("父节点不存在或不是文件夹")
        self._reject_reference_directory_parent(parent)
        if self._repo.child_name_exists(parent_id, name):
            raise VirtualFsError("同级已存在同名节点")
        if data is None:
            data = b""
        # 内容寻址：同样字节只落一份，复制节点和批量生成不再重复占空间。
        self._ensure_writable()
        blob = self._storage.write_blob(data)
        self._note_blob_prepared(blob)
        self._remember_uow_blob(blob)
        mime, _ = mimetypes.guess_type(name)
        extra_data = dict(extra) if extra else {}
        node_id = str(uuid.uuid4())
        try:
            self._repo.create_node(
                node_id=node_id,
                parent_id=parent_id,
                name=name,
                kind=NodeKind.FILE.value,
                order_index=self._next_order(parent_id),
                storage_key=blob,
                mime_type=mime or "application/octet-stream",
                size_bytes=len(data),
                extra=extra_data,
            )
            self._flush_if_needed()
        except Exception:
            if not self._uow_depth:
                self._session.rollback()
                # 这次新建没有落库，按新键写的字节如果没有别人引用，可以清掉。
                self._release_blob_if_unused(blob)
            raise
        self._refresh_node(node_id)
        if parent_id == ROOT_NODE_ID:
            self._bin.pin_last_under_root()
        node = self._repo.get(node_id)
        self._note_blob_committed(blob)
        self._publish_content(node_id)
        self._publish_structure((parent_id,), (node_id,), "created")
        return node  # type: ignore[return-value]

    def create_folder_resolving_name_conflict(
        self,
        parent_id: str,
        name: str,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        """创建文件夹并按 ``conflict`` 处理重名（策略见 :mod:`fx.core.vfs.conflicts`）。"""
        return self._conflicts.create_folder(parent_id, name, conflict)

    def write_file_resolving_name_conflict(
        self,
        parent_id: str,
        desired_name: str,
        data: bytes,
        *,
        extra: dict[str, Any] | None = None,
        conflict: str = "auto_rename",
    ) -> NodeDTO | None:
        """在目录下写入文件并按 ``conflict`` 处理重名（策略见 :mod:`fx.core.vfs.conflicts`）。"""
        return self._conflicts.write_file(parent_id, desired_name, data, extra=extra, conflict=conflict)

    def find_child_folder_by_name(self, parent_id: str, folder_name: str) -> NodeDTO | None:
        """在文件夹下按名称查找**文件夹**节点（仅直接子级）。"""
        return find_child_by_name(self.list_children(parent_id), folder_name, folder=True)

    def find_child_file_by_name(self, parent_id: str, filename: str) -> NodeDTO | None:
        """在文件夹下按文件名查找**文件**节点（不含子目录递归）。"""
        return find_child_by_name(self.list_children(parent_id), filename, folder=False)

    def ensure_folder(self, parent_id: str, name: str) -> NodeDTO:
        """若已存在同名文件夹则返回之，否则创建。"""
        name = name.strip()
        if not name:
            raise VirtualFsError("文件夹名为空")
        for ch in self.list_children(parent_id):
            if not same_fs_name(ch.name, name):
                continue
            if ch.is_folder:
                return ch
            raise VirtualFsError(f"已存在同名文件: {name}")
        return self.create_folder(parent_id, name)

    def ensure_folder_chain(self, parent_id: str, segments: list[str]) -> str:
        """逐级创建或进入子文件夹，返回最后一级文件夹的节点 id。"""
        cur = parent_id
        for seg in segments:
            cur = self.ensure_folder(cur, seg).id
        return cur

    # -- 重命名 --
    def rename(self, node_id: str, new_name: str) -> NodeDTO:
        return self._run_coordinated(lambda: self._rename_with_sidecar(node_id, new_name))

    def _rename_with_sidecar(self, node_id: str, new_name: str) -> NodeDTO:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止重命名根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能重命名系统回收站")
        current = self._repo.get(node_id)
        if current is None:
            raise VirtualFsError("节点不存在")
        new_name = accept_node_name(new_name)
        if self._repo.child_name_exists(current.parent_id, new_name, exclude_id=node_id):
            raise VirtualFsError("同级已存在同名节点")
        self._repo.rename(node_id, new_name)
        self._flush_if_needed()
        self._refresh_node(node_id)
        if self._should_plan_sidecar(node_id):
            self._apply_sidecar_follows(get_sidecar_hooks().plan_rename(self, node_id))
        node = self._repo.get(node_id)
        self._publish_meta(node_id, ("name",))
        self._publish_structure((current.parent_id,), (node_id,), "renamed")
        return node  # type: ignore[return-value]

    # -- 删除子树（硬删除：删 DB 行与 blob） --
    def delete_subtree(self, node_id: str) -> None:
        self._run_coordinated(lambda: self._delete_subtree_with_sidecar(node_id))

    def _delete_subtree_with_sidecar(self, node_id: str) -> None:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止删除根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能删除系统回收站")
        nodes = {item.id: item for item in self._repo.list_all_nodes()}
        if node_id not in nodes:
            raise VirtualFsError("节点不存在")
        subset = set(self._repo.collect_descendant_ids(node_id))
        hooks = get_sidecar_hooks()
        if self._should_plan_sidecar(node_id):
            for current_id in list(subset):
                current = nodes.get(current_id)
                if current is None or hooks.is_hidden_sidecar(current):
                    continue
                subset.update(hooks.plan_delete(self, current_id))
            nodes = {item.id: item for item in self._repo.list_all_nodes()}
        blob_keys = [
            nodes[lid].storage_key
            for lid in subset
            if lid in nodes and nodes[lid].is_file and nodes[lid].storage_key
        ]
        remaining = set(subset)
        while remaining:
            parents_of = {nodes[i].parent_id for i in remaining if i in nodes}
            has_child = {pid for pid in parents_of if pid in remaining}
            leaves = [i for i in remaining if i not in has_child]
            if not leaves:
                break
            self._repo.delete_nodes([lid for lid in leaves if lid in nodes])
            remaining.difference_update(leaves)
        try:
            self._flush_if_needed()
        except Exception:
            if not self._uow_depth:
                self._session.rollback()
            raise
        # blob 与代次必须等提交成功后再动，否则回滚后主节点还在、字节已经没了。
        if self._uow_depth:
            self._uow_blob_releases.extend(key for key in blob_keys if key)
            self._uow_forget_ids.extend(subset)
        else:
            for key in blob_keys:
                if key:
                    self._release_blob_if_unused(key)
            for deleted_id in subset:
                if self._versions is not None:
                    self._versions.forget(deleted_id)
        # 只把「被删子树之外」的父节点交给树，子树内部的父节点自己也已经没了。
        parent_ids = {
            nodes[i].parent_id
            for i in subset
            if i in nodes and nodes[i].parent_id and nodes[i].parent_id not in subset
        }
        self._publish_structure(parent_ids, subset, "deleted")

    # -- 移动 --
    def is_descendant(self, ancestor_id: str, node_id: str) -> bool:
        """``node_id`` 沿父链上溯是否会经过 ``ancestor_id``（用于阻止移入自身子树）。"""
        nodes = {item.id: item for item in self._repo.list_all_nodes()}
        cur: str | None = node_id
        seen = 0
        while cur is not None and seen < 65536:
            if cur == ancestor_id:
                return True
            item = nodes.get(cur)
            if item is None:
                break
            cur = item.parent_id
            seen += 1
        return False

    def move(self, node_id: str, new_parent_id: str) -> NodeDTO:
        return self._run_coordinated(lambda: self._move_with_sidecar(node_id, new_parent_id))

    def _move_with_sidecar(self, node_id: str, new_parent_id: str) -> NodeDTO:
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止移动根节点")
        if self.is_recycle_bin_root_folder(node_id):
            raise VirtualFsError("不能移动系统回收站")
        parent = self._repo.get(new_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点不存在或不是文件夹")
        self._reject_reference_directory_parent(parent)
        current = self._repo.get(node_id)
        if current is None:
            raise VirtualFsError("节点不存在")
        old_parent_id = current.parent_id
        if self.is_descendant(node_id, new_parent_id):
            raise VirtualFsError("不能把节点移动到其子孙之下")
        if self._repo.child_name_exists(new_parent_id, current.name, exclude_id=node_id):
            raise VirtualFsError("目标目录下已存在同名节点")
        self._repo.relocate(node_id, new_parent_id, self._next_order(new_parent_id))
        self._flush_if_needed()
        self._refresh_node(node_id)
        if old_parent_id == ROOT_NODE_ID or new_parent_id == ROOT_NODE_ID:
            self._bin.pin_last_under_root()
        if self._should_plan_sidecar(node_id):
            self._apply_sidecar_follows(get_sidecar_hooks().plan_move(self, node_id))
        node = self._repo.get(node_id)
        self._publish_structure((old_parent_id, new_parent_id), (node_id,), "moved")
        return node  # type: ignore[return-value]

    # -- 回收站（策略实现在 :class:`fx.core.vfs.recycle_bin.RecycleBinService`） --
    def find_recycle_bin_folder(self) -> NodeDTO | None:
        """根下标记为回收站的文件夹；不存在时返回 ``None``。"""
        return self._bin.find_folder()

    def is_recycle_bin_root_folder(self, node_id: str) -> bool:
        """是否为根下标记为「回收站」的系统文件夹（不可重命名/移动/硬删）。"""
        return self._bin.is_system_folder(node_id)

    def ensure_recycle_bin_folder(self) -> NodeDTO:
        """保证根下存在带标记的回收站文件夹，必要时自动取唯一名称。"""
        return self._run_coordinated(self._bin.ensure_folder)

    def move_node_to_recycle_bin(self, node_id: str) -> NodeDTO:
        """软删除：把节点（连子树）移入根下回收站，必要时先改名为唯一名称。"""
        return self._run_coordinated(lambda: self._bin.move_to_trash(node_id))

    def restore_node_from_recycle_bin(self, node_id: str) -> NodeDTO:
        """把回收站中的项移回原父节点；原位置不可用时还原到工作区根下。"""
        return self._run_coordinated(lambda: self._bin.restore_from_trash(node_id))

    def apply_order_indices(self, ordered_ids: list[str]) -> None:
        """按给定顺序把 ``order_index`` 重写为 ``0..n``；不校验集合，也不触发回收站置末。"""
        for idx, nid in enumerate(ordered_ids):
            self._repo.set_order_index(nid, idx)
        self._flush_if_needed()

    def reorder_within_parent(self, parent_id: str | None, ordered_ids: list[str]) -> None:
        """在同一父节点下按给定顺序重写 ``order_index``。"""
        if parent_id == ROOT_NODE_ID and not self._uow_depth:
            with self.unit_of_work():
                self.reorder_within_parent(parent_id, ordered_ids)
            return
        children = self._repo.list_children(parent_id)
        id_set = {c.id for c in children}
        if set(ordered_ids) != id_set:
            raise VirtualFsError("排序列表必须与当前子节点集合一致")
        self.apply_order_indices(ordered_ids)
        if parent_id == ROOT_NODE_ID:
            self._bin.pin_last_under_root()

    # -- 文件内容 --
    def read_file_bytes(self, node_id: str) -> bytes:
        node = self._repo.get(node_id)
        if node is None or not node.is_file:
            raise VirtualFsError("不是可读文件节点")
        if not node.storage_key:
            raise VirtualFsError("文件缺少 storage_key")
        self._require_managed_blob_key(node.storage_key)
        return self._storage.read_bytes(node.storage_key)

    def write_file_bytes(self, node_id: str, data: bytes) -> None:
        with self._hold_blob_lock():
            self._write_file_bytes_locked(node_id, data)

    def _write_file_bytes_locked(self, node_id: str, data: bytes) -> None:
        """在 blob 锁内写入文件字节。相同内容不得回收仍被本节点引用的 blob。"""
        node = self._repo.get(node_id)
        if node is None or not node.is_file:
            raise VirtualFsError("不是可写文件节点")
        if not node.storage_key:
            raise VirtualFsError("文件缺少 storage_key")
        self._require_managed_blob_key(node.storage_key)
        previous_key = node.storage_key
        # 内容寻址后 blob 可能被多个节点共用，不能原地覆写，否则会把别人那份改掉。
        # 先按新内容算出新键，落好新字节，再改行上的 storage_key。
        self._ensure_writable()
        blob = self._storage.write_blob(data)
        self._note_blob_prepared(blob)
        self._remember_uow_blob(blob)
        updated = self._repo.update_file_storage(node_id, blob, len(data))
        if updated is None:
            self._release_blob_if_unused(blob)
            raise VirtualFsError("节点不存在")
        try:
            self._flush_if_needed()
        except Exception:
            if not self._uow_depth:
                self._session.rollback()
                self._release_blob_if_unused(blob)
            raise
        self._note_blob_committed(blob)
        # 单元工作未提交前不能删旧 blob，否则回滚后节点仍指向已删除的字节。
        if self._uow_depth:
            if previous_key:
                self._uow_blob_releases.append(previous_key)
        elif previous_key and previous_key != blob:
            # 提交后当前节点已指向新键；计数包含当前节点，避免相同内容误删。
            try:
                self._release_blob_if_unused(previous_key)
            except Exception:  # noqa: BLE001
                logger.exception("提交后回收旧 blob 失败，写入已经生效")
        self._publish_content(node_id)

    def assert_write_context(self, workspace_id: str, generation: int) -> None:
        """任务携带的工作区身份必须与本次打开一致，否则拒绝写入。"""
        if self._workspace_id is None or self._workspace_generation is None:
            return
        if self._workspace_id != workspace_id or self._workspace_generation != generation:
            raise VirtualFsError("工作区已重新打开，拒绝旧任务写入")

    def _note_blob_prepared(self, storage_key: str) -> None:
        if not storage_key:
            return
        self._journal.record_prepared(storage_key)
        if self._uow_depth:
            self._uow_journal_keys.append(storage_key)

    def _note_blob_committed(self, storage_key: str) -> None:
        """单元工作内先记下，等外层提交成功后再标 committed。"""
        if not storage_key or self._uow_depth:
            return
        self._mark_journal_committed(storage_key)

    def _commit_uow_journal(self) -> None:
        keys = list(dict.fromkeys(self._uow_journal_keys))
        self._uow_journal_keys = []
        for key in keys:
            self._mark_journal_committed(key)

    def _mark_journal_committed(self, storage_key: str) -> None:
        """SQLite 已提交后补记 journal。失败只告警，保留 prepared 供下次恢复。"""
        try:
            self._journal.record_committed(storage_key)
        except OSError as exc:
            logger.warning(
                "blob 已提交但 journal 标记失败，将在下次打开时恢复: {} ({})",
                storage_key,
                exc,
            )

    def _remember_uow_blob(self, storage_key: str) -> None:
        """单元工作中记下新 blob，失败时才能在回滚后回收。"""
        if self._uow_depth and storage_key:
            self._uow_blobs.append(storage_key)

    def _reclaim_uow_blobs(self) -> None:
        """回滚后删除本次单元工作写下、且已无节点引用的 blob。"""
        keys = list(dict.fromkeys(self._uow_blobs))
        self._uow_blobs = []
        for key in keys:
            self._release_blob_if_unused(key)

    def reclaim_orphan_blobs(self) -> int:
        """
        删除磁盘上没有任何节点引用的 blob。

        可重复执行。只处理 ``data/blobs`` 下的普通文件，不碰临时写入中的 ``.part``。

        Returns:
            实际删除的文件数。
        """
        with self._hold_blob_lock():
            self.recover_blob_commits()
            referenced = {
                node.storage_key
                for node in self._repo.list_all_nodes()
                if node.storage_key
            }
            removed = 0
            root = self._storage.blobs_root
            if not root.is_dir():
                return 0
            for path in root.rglob("*"):
                if not path.is_file() or path.name.endswith(".part") or path.name.startswith(".fx-tmp-"):
                    continue
                rel = path.relative_to(self._storage_root()).as_posix()
                if rel in referenced:
                    continue
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("删除孤儿 blob 失败: {} ({})", path, exc)
                    continue
                removed += 1
            return removed

    def recover_blob_commits(self) -> int:
        """
        处理日志里尚未提交的 blob。

        仍被节点引用的键只补记恢复；没有引用的键按孤儿删除。可重复执行。
        单行损坏不会阻断打开；处理完成后压缩日志，只保留仍 pending 的键。
        """
        with self._hold_blob_lock():
            removed = 0
            for key in sorted(self._journal.pending_keys()):
                if not is_managed_blob_key(key):
                    continue
                users = self._repo.count_storage_key_users(key)
                if users == 0 and self._storage.exists(key):
                    self._release_blob_if_unused(key)
                    removed += 1
                self._journal.record_recovered(key)
            self._journal.compact()
            return removed

    def _storage_root(self) -> Path:
        return self._storage.workspace_root

    def _require_managed_blob_key(self, storage_key: str) -> None:
        """节点上的 storage_key 必须是本存储端口管理的 blob 键。"""
        if not is_managed_blob_key(storage_key):
            raise VirtualFsError(f"文件 storage_key 不是托管 blob 键: {storage_key}")

    def _release_blob_if_unused(self, storage_key: str, *, exclude_id: str | None = None) -> None:
        """没有任何节点再引用这个 blob 时才删文件。共用同一份内容时不能删。"""
        if not storage_key:
            return
        if not is_managed_blob_key(storage_key):
            logger.warning("拒绝按非托管键回收文件: {}", storage_key)
            return
        with self._hold_blob_lock():
            if self._repo.count_storage_key_users(storage_key, exclude_id=exclude_id) > 0:
                return
            try:
                self._storage.remove_file(storage_key)
            except OSError as exc:
                logger.warning("删除未再引用的 blob 失败: {} ({})", storage_key, exc)

    def _reject_reference_directory_parent(self, parent: NodeDTO) -> None:
        """引用目录的子项是算出来的，不能往里面新建、导入或移入真实节点。"""
        from fx.domain.reference_directory import spec_from_extra

        if spec_from_extra(parent.extra) is not None:
            raise VirtualFsError("引用目录只显示匹配结果，不能在其中新建、导入或移入内容")

    def merge_node_extra(self, node_id: str, patch: dict[str, Any]) -> NodeDTO:
        """合并写入节点的 ``extra`` JSON（用于列配置等 UI 状态）。"""
        if node_id == ROOT_NODE_ID:
            raise VirtualFsError("禁止修改根节点元数据")
        updated = self._repo.merge_extra(node_id, patch)
        if updated is None:
            raise VirtualFsError("节点不存在")
        self._flush_if_needed()
        self._refresh_node(node_id)
        node = self._repo.get(node_id)
        self._publish_meta(node_id, patch.keys())
        return node  # type: ignore[return-value]

    def suggest_unique_file_name(self, parent_id: str, desired: str) -> str:
        """在指定文件夹下生成不与现有子节点冲突的文件名。"""
        return unique_name(self._repo, parent_id, desired)

    def clone_node_to_parent(self, node_id: str, target_parent_id: str, *, new_name: str | None = None) -> NodeDTO:
        """
        复制文件或文件夹子树到目标目录。

        ``new_name`` 为空时按 ``copy`` 命名规则生成副本名；文件内容与 ``extra`` 元数据一并复制。
        主文件与旁路副本放进同一次单元工作。
        """
        return self._run_coordinated(
            lambda: self._clone_node_to_parent_with_sidecar(node_id, target_parent_id, new_name=new_name)
        )

    def _clone_node_to_parent_with_sidecar(
        self,
        node_id: str,
        target_parent_id: str,
        *,
        new_name: str | None = None,
    ) -> NodeDTO:
        node = self._repo.get(node_id)
        if node is None:
            raise VirtualFsError("节点不存在")
        parent = self._repo.get(target_parent_id)
        if parent is None or not parent.is_folder:
            raise VirtualFsError("目标父节点无效")
        self._reject_reference_directory_parent(parent)
        name = (new_name or "").strip() or copy_name(self._repo, target_parent_id, node.name)
        if windows_filename_problem(name):
            name = sanitize_windows_filename(name)
            if self._repo.child_name_exists(target_parent_id, name):
                name = unique_name(self._repo, target_parent_id, name)
        if node.is_file:
            data = self.read_file_bytes(node_id)
            extra = get_sidecar_hooks().prepare_clone_extra(dict(node.extra))
            cloned = self.create_file(target_parent_id, name, data, extra=extra)
            if self._should_plan_sidecar(node_id):
                self._apply_sidecar_clone(
                    cloned.id,
                    get_sidecar_hooks().plan_clone(self, node_id, cloned.id),
                )
            cloned_node = self._repo.get(cloned.id)
            return cloned_node if cloned_node is not None else cloned
        folder = self.create_folder(target_parent_id, name)
        hooks = get_sidecar_hooks()
        for child in self.list_children(node_id):
            if hooks.is_hidden_sidecar(child):
                continue
            self.clone_node_to_parent(child.id, folder.id, new_name=child.name)
        hooks.relink_cloned_folder(self, folder.id)
        return folder

    # -- 从本地路径导入（复制到工作空间内；不保留外部引用） --
    def import_local_path(
        self,
        source: Path,
        target_parent_id: str,
        *,
        file_extra: dict[str, Any] | None = None,
        on_file_imported: Callable[[str], None] | None = None,
        on_file_read_error: Callable[[Path, Exception], str] | None = None,
        conflict: str = "auto_rename",
        cancel_check: Callable[[], bool] | None = None,
    ) -> NodeDTO | None:
        """把本地文件或目录树复制到 ``target_parent_id`` 下（实现见 :mod:`fx.core.vfs.local_import`）。"""
        parent = self._repo.get(target_parent_id)
        if parent is not None:
            self._reject_reference_directory_parent(parent)
        return self._importer.import_path(
            source,
            target_parent_id,
            file_extra=file_extra,
            on_file_imported=on_file_imported,
            on_file_read_error=on_file_read_error,
            conflict=conflict,
            cancel_check=cancel_check,
        )


# ``ROOT_NODE_ID`` 等约定定义在 :mod:`fx.core.vfs.spec`，此处按 VFS 用例入口的公开 API 转出。
__all__ = [
    "FX_RECYCLE_BIN_MARKER_KEY",
    "FX_TRASHED_FROM_PARENT_ID_KEY",
    "RECYCLE_BIN_FOLDER_NAME",
    "ROOT_NODE_ID",
    "ImportCancelled",
    "VirtualFsError",
    "VirtualFsService",
]
