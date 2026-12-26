"""工作空间注册、导入导出与切换（复制策略）。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

from sqlmodel import select

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.domain.storage_spec import is_managed_blob_key
from fx.paths import get_app_data_dir
from fx.core.settings.portable_app_settings import (
    SNAPSHOT_DIR_NAME,
    PortableAppSettings,
    apply_portable_files,
    detach_snapshot_from_workspace,
    snapshot_members,
)
from fx.core.workspace.template_library import TEMPLATE_LIBRARY_SNAPSHOT_DIR, TemplateLibraryService
from fx.persistence.session import (
    catalog_db_path,
    init_catalog_db,
    init_registry_db,
    registry_db_path,
    registry_session,
)
from fx.persistence.tables import WorkspaceRow

# 工作空间备份专用扩展名（内容仍为标准 ZIP，便于与任意 .zip 区分并强制校验元数据）。
WORKSPACE_ARCHIVE_EXTENSION = ".tplx"
WORKSPACE_ARCHIVE_FILE_FILTER = "FX 工作空间备份 (*.tplx);;ZIP 档案 (*.zip)"

MAX_ARCHIVE_MEMBERS = 100_000
"""导入备份允许的 ZIP 成员上限，含目录项。"""

MAX_ARCHIVE_MEMBER_BYTES = 2 * 1024 * 1024 * 1024
"""导入备份允许的单个成员解压后大小上限。"""

MAX_ARCHIVE_TOTAL_BYTES = 8 * 1024 * 1024 * 1024
"""导入备份允许的解压后总大小上限。"""

MAX_ARCHIVE_COMPRESSION_RATIO = 100
"""导入备份允许的单成员压缩率上限（解压大小 / 压缩大小）。"""

_MIN_COMPRESSION_RATIO_BYTES = 1024
"""小于该解压大小的成员不做压缩率检查，避免空文件或极小文件误伤。"""

_EXTRACT_CHUNK_BYTES = 1 << 20
"""解压时按块累计实际写出字节，避免只信任 ZIP 头里的声明大小。"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_summary(row: WorkspaceRow) -> WorkspaceSummaryDTO:
    return WorkspaceSummaryDTO(
        id=row.id,
        name=row.name,
        root_path=row.root_path,
        created_at=row.created_at,
        last_opened_at=row.last_opened_at,
    )


@dataclass(frozen=True, slots=True)
class AppPaths:
    """
    应用数据目录布局。

    典型用法：由 :func:`fx.paths.get_app_data_dir` 得到
    「当前工作目录 / .fx」后传入本结构。
    """

    app_data_dir: Path

    @property
    def registry_path(self) -> Path:
        return registry_db_path(self.app_data_dir)

    @property
    def active_marker(self) -> Path:
        return self.app_data_dir / "active_workspace.json"


class WorkspaceRegistryService:
    """全局工作空间 CRUD 与磁盘目录创建。"""

    def __init__(self, app_paths: AppPaths) -> None:
        self._app_paths = app_paths
        self._schema_ready = False

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        init_registry_db(self._app_paths.app_data_dir)
        self._schema_ready = True

    def list_workspaces(self) -> list[WorkspaceSummaryDTO]:
        self.ensure_schema()
        with registry_session(self._app_paths.app_data_dir) as session:
            rows = list(session.scalars(select(WorkspaceRow).order_by(WorkspaceRow.created_at)))
            return [_to_summary(r) for r in rows]

    def create_workspace(self, display_name: str) -> WorkspaceSummaryDTO:
        self.ensure_schema()
        wid = str(uuid.uuid4())
        root = self._app_paths.app_data_dir / "workspaces" / wid
        root.mkdir(parents=True, exist_ok=True)
        (root / "data").mkdir(parents=True, exist_ok=True)
        init_catalog_db(root)
        created_at = _utc_now()
        with registry_session(self._app_paths.app_data_dir) as session:
            row = WorkspaceRow(
                id=wid,
                name=display_name,
                root_path=str(root.resolve()),
                created_at=created_at,
                last_opened_at=created_at,
            )
            session.add(row)
            session.commit()
            session.refresh(row)
            return _to_summary(row)

    def mark_opened(self, workspace_id: str) -> None:
        """记下这个工作空间刚刚被打开，供切换列表按最近使用排序。"""
        self.ensure_schema()
        opened_at = _utc_now()
        with registry_session(self._app_paths.app_data_dir) as session:
            row = session.get(WorkspaceRow, workspace_id)
            if row is None:
                return
            row.last_opened_at = opened_at
            session.add(row)
            session.commit()

    def get(self, workspace_id: str) -> WorkspaceSummaryDTO | None:
        self.ensure_schema()
        with registry_session(self._app_paths.app_data_dir) as session:
            row = session.get(WorkspaceRow, workspace_id)
            return _to_summary(row) if row is not None else None

    def delete_workspace(self, workspace_id: str) -> Path | None:
        """删除注册表记录并返回磁盘根路径（由调用方负责删目录）。"""
        with registry_session(self._app_paths.app_data_dir) as session:
            row = session.get(WorkspaceRow, workspace_id)
            if row is None:
                return None
            root = Path(row.root_path)
            session.delete(row)
            session.commit()
            return root

    def ensure_active_workspace(self, default_name: str) -> str:
        """
        确保注册表可用并返回应打开的工作空间 id；无可用项时创建默认工作空间。

        活动标记缺失、损坏或指向已删除项时，回退到仍登记的第一项并重写标记。
        """
        self.ensure_schema()
        active = self.load_active_workspace_id()
        items = self.list_workspaces()
        if active and any(item.id == active for item in items):
            return active
        if items:
            self.save_active_workspace_id(items[0].id)
            return items[0].id
        created = self.create_workspace(default_name)
        self.save_active_workspace_id(created.id)
        return created.id

    def save_active_workspace_id(self, workspace_id: str | None) -> None:
        """把活动工作区标记写成完整 JSON：先落临时文件并刷盘，再原子替换。"""
        self._app_paths.app_data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"workspace_id": workspace_id, "updated_at": _utc_now().isoformat()}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(
            dir=self._app_paths.app_data_dir,
            prefix=".active-workspace-",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._app_paths.active_marker)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    def load_active_workspace_id(self) -> str | None:
        """
        读取活动工作区 id。

        文件缺失、无法解码或 JSON 损坏时返回 ``None``，不把启动路径直接打断。
        调用方若还能列出工作区，应回退到仍存在的一项并重写标记。
        """
        path = self._app_paths.active_marker
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        workspace_id = data.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id:
            return None
        return workspace_id


def assert_importable_workspace_extract(extracted_root: Path) -> None:
    """
    校验解压后的工作空间根目录是否含 FX catalog 元数据。

    缺少 ``catalog.db`` 的归档视为不兼容（拒绝导入）。
    """
    if not catalog_db_path(extracted_root).is_file():
        msg = (
            "不是有效的 FX 工作空间备份：解压后缺少 catalog.db。\n"
            f"请使用「{WORKSPACE_ARCHIVE_EXTENSION}」或本应用导出的 ZIP 格式备份。"
        )
        raise ValueError(msg)


def _workspace_member_path(root: Path, relative_key: str) -> Path:
    """把 catalog 里的相对键解析到工作区根之下，拒绝越界路径。"""
    raw = relative_key.replace("\\", "/")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError(f"工作区文件键非法: {relative_key}")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"工作区文件键非法: {relative_key}")
    target = root.joinpath(*parts).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(f"工作区文件键非法: {relative_key}") from exc
    return target


def _storage_keys_from_catalog_db(catalog_db: Path) -> list[str]:
    """读取 catalog 快照里文件节点引用的 ``storage_key``。"""
    connection = sqlite3.connect(catalog_db)
    try:
        try:
            rows = connection.execute(
                "SELECT DISTINCT storage_key FROM vfs_node "
                "WHERE storage_key IS NOT NULL AND TRIM(storage_key) != ''"
            ).fetchall()
        except sqlite3.Error as exc:
            raise ValueError(f"无法读取 catalog 中的文件引用: {catalog_db}") from exc
    finally:
        connection.close()
    return [str(row[0]) for row in rows if row[0]]


def assert_extracted_workspace_consistent(extracted_root: Path) -> None:
    """
    导入前核对解压结果：catalog 必须通过完整性检查，且引用的 blob 都在。

    ``assert_importable_workspace_extract`` 只确认文件存在；这里继续拒绝坏库和缺文件备份。
    """
    catalog_db = catalog_db_path(extracted_root)
    connection = sqlite3.connect(catalog_db)
    try:
        try:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as exc:
            raise ValueError("不是有效的 FX 工作空间备份：catalog.db 损坏或无法打开。") from exc
    finally:
        connection.close()
    if row is None or str(row[0]).lower() != "ok":
        detail = row[0] if row is not None else "empty"
        raise ValueError(f"不是有效的 FX 工作空间备份：catalog.db 完整性检查失败（{detail}）。")
    missing: list[str] = []
    unmanaged: list[str] = []
    for key in _storage_keys_from_catalog_db(catalog_db):
        if not is_managed_blob_key(key):
            unmanaged.append(key)
            continue
        blob_path = _workspace_member_path(extracted_root, key)
        if not blob_path.is_file():
            missing.append(key)
    if unmanaged:
        preview = ", ".join(unmanaged[:5])
        extra = "" if len(unmanaged) <= 5 else f" 等 {len(unmanaged)} 项"
        raise ValueError(f"备份含有非托管 blob 键：{preview}{extra}")
    if missing:
        preview = ", ".join(missing[:5])
        extra = "" if len(missing) <= 5 else f" 等 {len(missing)} 项"
        raise ValueError(f"备份缺少库中引用的 blob：{preview}{extra}")


def _zip_arcname_for_workspace_member(workspace_name: str, relative: Path) -> str:
    """ZIP 内成员名：与历史 ``shutil.make_archive(..., base_dir=workspace_name)`` 布局一致。"""
    return f"{workspace_name}/{relative.as_posix()}"


def _is_under_workspace_fx_cache(relative: Path) -> bool:
    """批量 Word 等使用的本机缓存目录，不参与工作空间备份。"""
    return bool(relative.parts) and relative.parts[0] == ".fx-cache"


def _is_template_library_snapshot(relative: Path) -> bool:
    """工作空间根下如果残留模板库快照，打包时改用当前模板库，避免把旧快照再打进去。"""
    return bool(relative.parts) and relative.parts[0] == TEMPLATE_LIBRARY_SNAPSHOT_DIR


def _is_portable_settings_snapshot(relative: Path) -> bool:
    """工作空间根下如果残留应用配置快照，打包时改用本次传入的快照。"""
    return bool(relative.parts) and relative.parts[0] == SNAPSHOT_DIR_NAME


_LIVE_CATALOG_NAMES = frozenset({"catalog.db", "catalog.db-wal", "catalog.db-shm"})
"""活库文件不能按普通文件分别拷贝；导出时改用 SQLite backup 快照。"""

_WORKSPACE_BLOB_DIR_PARTS = ("data", "blobs")
"""工作区 blob 目录。导出时按快照 catalog 的引用复制，不按活目录扫尾。"""


def _snapshot_catalog_db(source_db: Path, dest_db: Path) -> None:
    """用 SQLite backup API 写出一份可独立打开的 catalog 快照。"""
    dest_db.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(source_db)
    try:
        destination = sqlite3.connect(dest_db)
        try:
            source.backup(destination)
            destination.commit()
        finally:
            destination.close()
    finally:
        source.close()


def _is_under_workspace_blobs(relative: Path) -> bool:
    """判断相对路径是否落在 ``data/blobs`` 下。"""
    return relative.parts[:2] == _WORKSPACE_BLOB_DIR_PARTS


def _copy_snapshot_referenced_blobs(root: Path, staging_root: Path, catalog_db: Path) -> None:
    """
    按快照 catalog 的 ``storage_key`` 复制 blob。

    快照之后若仍被引用的文件已经不在，导出失败，避免打出缺文件的备份。
    """
    resolved_root = root.resolve()
    for key in _storage_keys_from_catalog_db(catalog_db):
        if not is_managed_blob_key(key):
            raise ValueError(f"导出失败：快照 catalog 含有非托管 blob 键: {key}")
        source = _workspace_member_path(resolved_root, key)
        if not source.is_file():
            raise FileNotFoundError(f"导出失败：快照 catalog 引用的文件缺失: {key}")
        relative = source.relative_to(resolved_root)
        target = staging_root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def _stage_workspace_for_export(root: Path, staging_root: Path) -> None:
    """
    把工作空间收成可打包的目录。

    ``catalog.db`` 走一致性快照，不复制活库的 ``-wal`` / ``-shm``。
    blob 以快照库中的 ``storage_key`` 为准复制；缺文件则失败。
    其余非 blob 文件仍按相对路径复制，并继续排除缓存与残留快照目录。
    """
    staging_root.mkdir(parents=True, exist_ok=True)
    source_db = catalog_db_path(root)
    snapshot_db = catalog_db_path(staging_root)
    if source_db.is_file():
        _snapshot_catalog_db(source_db, snapshot_db)
        _copy_snapshot_referenced_blobs(root, staging_root, snapshot_db)
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if (
            _is_under_workspace_fx_cache(rel)
            or _is_template_library_snapshot(rel)
            or _is_portable_settings_snapshot(rel)
            or _is_under_workspace_blobs(rel)
        ):
            continue
        if path.is_dir():
            continue
        if rel.parts and rel.parts[0] in _LIVE_CATALOG_NAMES and len(rel.parts) == 1:
            continue
        target = staging_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def export_workspace_to_zip(
    workspace_root: Path,
    archive_path: Path,
    *,
    template_library_root: Path | None = None,
    portable_settings: PortableAppSettings | None = None,
) -> None:
    """
    将工作空间目录打包为 ZIP 并写入 ``archive_path``。

    推荐使用 ``WORKSPACE_ARCHIVE_EXTENSION`` 扩展名；若目标为 ``.zip`` 亦兼容。
    打包时排除根目录下的 ``.fx-cache``（含批量 Word 中间文件），避免备份膨胀与无关数据。
    同时写入当前模板库快照，导入时再合并回应用的模板库。
    打开中的 WAL catalog 先做成 SQLite 快照再打包，避免把 ``catalog.db``、
    ``-wal``、``-shm`` 拆开复制。blob 按快照库中的引用复制，缺文件则失败。
    覆盖已有备份时先写同目录临时文件，成功后再替换，避免先删掉上一份。
    归档顶层布局保持 ``<工作区目录名>/...``，以便旧导入路径继续可用。

    ``portable_settings`` 不为空时，把应用级设置（证件规则、生成文档规则等）
    一并写入备份。这些数据不在工作空间目录里，必须由调用方先采集再传入。
    """
    archive_path = archive_path.resolve()
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    suf = archive_path.suffix.lower()
    if suf not in (".zip", WORKSPACE_ARCHIVE_EXTENSION):
        archive_path = archive_path.with_suffix(WORKSPACE_ARCHIVE_EXTENSION)

    root = workspace_root.resolve()
    base_name = root.name
    staging_zip = archive_path.parent / f"_fx_ws_export_{uuid.uuid4().hex}.zip"
    try:
        with tempfile.TemporaryDirectory() as staging:
            staging_root = Path(staging) / base_name
            _stage_workspace_for_export(root, staging_root)
            with zipfile.ZipFile(staging_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for path in staging_root.rglob("*"):
                    rel = path.relative_to(staging_root)
                    if path.is_dir():
                        continue
                    zf.write(path, arcname=_zip_arcname_for_workspace_member(base_name, rel))
                _write_template_library_snapshot(
                    zf,
                    base_name,
                    template_library_root if template_library_root is not None else get_app_data_dir() / "template_library",
                )
                if portable_settings is not None:
                    _write_portable_settings_snapshot(zf, base_name, portable_settings)
        os.replace(staging_zip, archive_path)
    finally:
        if staging_zip.exists():
            try:
                staging_zip.unlink()
            except OSError:
                pass


def _write_template_library_snapshot(archive: zipfile.ZipFile, workspace_name: str, library_root: Path) -> None:
    """把模板库快照写进备份。库为空或不存在时不增加成员。"""
    if not library_root.is_dir():
        return
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "library"
        if not TemplateLibraryService(library_root).write_snapshot(snapshot):
            return
        for path in snapshot.rglob("*"):
            if not path.is_file():
                continue
            relative = Path(TEMPLATE_LIBRARY_SNAPSHOT_DIR) / path.relative_to(snapshot)
            archive.write(path, arcname=_zip_arcname_for_workspace_member(workspace_name, relative))


def _write_portable_settings_snapshot(
    archive: zipfile.ZipFile,
    workspace_name: str,
    snapshot: PortableAppSettings,
) -> None:
    """把应用级配置快照写进备份。即使当前没有任何自定义项，也写入清单。"""
    for relative, payload in snapshot_members(snapshot):
        archive.writestr(
            _zip_arcname_for_workspace_member(workspace_name, Path(SNAPSHOT_DIR_NAME) / relative),
            payload,
        )


def _safe_extract_target(extract_root: Path, member_name: str) -> Path:
    """
    把 ZIP 成员解析到解压根之下。

    绝对路径、盘符和 ``..`` 一律拒绝，避免成员落到 ``extract_root`` 外面。
    """
    raw = member_name.replace("\\", "/")
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError(f"备份成员路径非法: {member_name}")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError(f"备份成员路径非法: {member_name}")
    target = extract_root.joinpath(*parts).resolve()
    try:
        target.relative_to(extract_root.resolve())
    except ValueError as exc:
        raise ValueError(f"备份成员路径非法: {member_name}") from exc
    return target


def _reject_if_archive_limits_exceeded(infos: list[zipfile.ZipInfo]) -> None:
    """按 ZIP 头声明值检查成员数、单文件大小、总大小和压缩率。"""
    if len(infos) > MAX_ARCHIVE_MEMBERS:
        raise ValueError(f"备份成员数量超过上限（{MAX_ARCHIVE_MEMBERS}）")
    total = 0
    for info in infos:
        if info.is_dir() or info.filename.endswith("/"):
            continue
        if info.file_size > MAX_ARCHIVE_MEMBER_BYTES:
            raise ValueError(f"备份成员大小超过上限: {info.filename}")
        total += info.file_size
        if total > MAX_ARCHIVE_TOTAL_BYTES:
            raise ValueError("备份解压总大小超过上限")
        if (
            info.file_size >= _MIN_COMPRESSION_RATIO_BYTES
            and info.compress_size > 0
            and (info.file_size / info.compress_size) > MAX_ARCHIVE_COMPRESSION_RATIO
        ):
            raise ValueError(f"备份成员压缩率超过上限: {info.filename}")


@dataclass
class _ExtractBudget:
    """累计实际解压字节，防止 ZIP 头少报大小绕过上限。"""

    total_written: int = 0

    def add(self, member_name: str, member_written: int, chunk_size: int) -> int:
        """记下新写出的字节，超限则拒绝。返回该成员累计大小。"""
        member_written += chunk_size
        self.total_written += chunk_size
        if member_written > MAX_ARCHIVE_MEMBER_BYTES:
            raise ValueError(f"备份成员大小超过上限: {member_name}")
        if self.total_written > MAX_ARCHIVE_TOTAL_BYTES:
            raise ValueError("备份解压总大小超过上限")
        return member_written


def _copy_zip_member_with_budget(
    source: BinaryIO,
    destination: BinaryIO,
    *,
    member_name: str,
    budget: _ExtractBudget,
) -> None:
    """按块解压单个成员，并按实际写出字节再次执行大小上限。"""
    written_member = 0
    while True:
        chunk = source.read(_EXTRACT_CHUNK_BYTES)
        if not chunk:
            break
        written_member = budget.add(member_name, written_member, len(chunk))
        destination.write(chunk)


def _extract_workspace_zip(zip_path: Path, extract_root: Path) -> None:
    """逐个校验成员路径后再解压，不使用未校验的 ``extractall()``。"""
    extract_root = extract_root.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        _reject_if_archive_limits_exceeded(infos)
        budget = _ExtractBudget()
        for info in infos:
            target = _safe_extract_target(extract_root, info.filename)
            if info.is_dir() or info.filename.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as source, target.open("wb") as destination:
                _copy_zip_member_with_budget(
                    source,
                    destination,
                    member_name=info.filename,
                    budget=budget,
                )


def _unregister_imported_workspace(app_data_dir: Path, workspace_id: str) -> None:
    """导入失败时撤掉已经写入的注册表记录。"""
    with registry_session(app_data_dir) as session:
        row = session.get(WorkspaceRow, workspace_id)
        if row is None:
            return
        session.delete(row)
        session.commit()


def import_workspace_from_zip(
    app_data_dir: Path,
    zip_path: Path,
    display_name: str,
    *,
    template_library_root: Path | None = None,
    portable_settings_out: list[PortableAppSettings] | None = None,
) -> WorkspaceSummaryDTO:
    """
    从 ZIP 归档（``.tplx`` 或 ``.zip``）导入为新工作空间：解压到新 uuid 目录并注册。

    归档须为有效 ZIP，且解压后单一顶层目录内必须存在 ``catalog.db``。
    每个成员必须落在解压根之下，并受成员数量、大小和压缩率上限约束。
    解压后 catalog 须通过完整性检查，库中引用的 blob 必须齐全。
    备份里的模板库会合并进应用模板库，不留在新工作空间目录中。
    模板库合并与应用配置写回只在新工作空间注册成功之后进行。
    ``dest`` 创建后若后续失败，删除该目录并撤回注册，模板库和本机配置保持原样。

    备份里若有应用级配置快照：传入 ``portable_settings_out`` 时放进该列表，
    由界面线程写回 QSettings 与配置文件。未传入时只写回 JSON 文件，
    避免 Core 依赖界面偏好。没有这份快照的旧备份不改本机配置。
    """
    zip_path = zip_path.resolve()
    if not zip_path.is_file():
        raise FileNotFoundError(f"找不到备份文件: {zip_path}")
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("不是有效的 ZIP 归档（工作空间备份须为 ZIP 格式）")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        _extract_workspace_zip(zip_path, tmp_path)
        children = list(tmp_path.iterdir())
        if len(children) != 1 or not children[0].is_dir():
            raise ValueError("zip 格式无效：期望单一顶层目录")
        extracted = children[0]
        assert_importable_workspace_extract(extracted)
        assert_extracted_workspace_consistent(extracted)
        portable_settings = detach_snapshot_from_workspace(extracted)
        library_snapshot = extracted / TEMPLATE_LIBRARY_SNAPSHOT_DIR
        staged_library: Path | None = None
        if library_snapshot.is_dir():
            staged_library = tmp_path / "library-snapshot"
            shutil.copytree(library_snapshot, staged_library)
            shutil.rmtree(library_snapshot, ignore_errors=True)
        library_root = (
            template_library_root
            if template_library_root is not None
            else app_data_dir / "template_library"
        )
        wid = str(uuid.uuid4())
        dest = app_data_dir / "workspaces" / wid
        dest_created = False
        registered = False
        try:
            dest.mkdir(parents=True, exist_ok=True)
            dest_created = True
            shutil.copytree(extracted, dest, dirs_exist_ok=True)
            with registry_session(app_data_dir) as session:
                row = WorkspaceRow(id=wid, name=display_name, root_path=str(dest.resolve()))
                session.add(row)
                session.commit()
                session.refresh(row)
                summary = _to_summary(row)
            registered = True
            if staged_library is not None:
                TemplateLibraryService(library_root).merge_snapshot(staged_library)
            if portable_settings is not None:
                if portable_settings_out is not None:
                    portable_settings_out.append(portable_settings)
                else:
                    # 没有交给界面线程时只恢复文件，QSettings 由界面 Adapter 写回。
                    apply_portable_files(portable_settings, app_data_dir)
            return summary
        except BaseException:
            if registered:
                try:
                    _unregister_imported_workspace(app_data_dir, wid)
                except BaseException:
                    pass
            if dest_created:
                shutil.rmtree(dest, ignore_errors=True)
            raise
