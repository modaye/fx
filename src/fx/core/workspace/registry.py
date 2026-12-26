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

from sqlmodel import select

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.paths import get_app_data_dir
from fx.core.settings.portable_app_settings import (
    SNAPSHOT_DIR_NAME,
    PortableAppSettings,
    apply_portable_files,
    detach_snapshot_from_workspace,
    snapshot_members,
)
from fx.core.storage.blob_store import blob_lifecycle_lock
from fx.core.workspace.template_library import TEMPLATE_LIBRARY_SNAPSHOT_DIR, TemplateLibraryService
from fx.domain.storage_spec import BLOB_PREFIX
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

MAX_ZIP_MEMBERS = 100_000
"""导入备份允许的最大成员数。"""
MAX_ZIP_MEMBER_BYTES = 2 * 1024 * 1024 * 1024
"""单个解压成员的最大字节数。"""
MAX_ZIP_TOTAL_BYTES = 16 * 1024 * 1024 * 1024
"""整份备份解压后的最大总字节数。"""
MAX_ZIP_COMPRESSION_RATIO = 100
"""压缩率上限；超过且解压后大于 1MiB 的成员视为炸弹。"""
_ZIP_RATIO_MIN_BYTES = 1 * 1024 * 1024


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
        """确保注册表可用并返回应打开的工作空间 id；无可用项时创建默认工作空间。"""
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
        self._app_paths.app_data_dir.mkdir(parents=True, exist_ok=True)
        payload = {"workspace_id": workspace_id, "updated_at": _utc_now().isoformat()}
        _atomic_write_text(
            self._app_paths.active_marker,
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    def load_active_workspace_id(self) -> str | None:
        path = self._app_paths.active_marker
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict):
            return None
        value = data.get("workspace_id")
        return str(value) if value else None


def assert_importable_workspace_extract(extracted_root: Path) -> None:
    """
    校验解压后的工作空间根目录是否含 FX catalog 元数据。

    缺少 ``catalog.db`` 的归档视为不兼容（拒绝导入）。
    库必须通过完整性检查，且节点引用的 blob 都在解压目录里。
    """
    db_path = catalog_db_path(extracted_root)
    if not db_path.is_file():
        msg = (
            "不是有效的 FX 工作空间备份：解压后缺少 catalog.db。\n"
            f"请使用「{WORKSPACE_ARCHIVE_EXTENSION}」或本应用导出的 ZIP 格式备份。"
        )
        raise ValueError(msg)
    _assert_catalog_integrity_and_blobs(extracted_root, db_path)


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


def _atomic_write_text(path: Path, text: str) -> None:
    """先写同目录临时文件并 fsync，再替换目标，避免留下半份内容。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _catalog_storage_keys(db_path: Path) -> list[str]:
    """读取 catalog 里文件节点引用的 storage_key。"""
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "SELECT storage_key FROM vfs_node WHERE storage_key IS NOT NULL AND storage_key != ''"
        ).fetchall()
    finally:
        connection.close()
    return [str(row[0]) for row in rows if row[0]]


def _assert_catalog_integrity_and_blobs(extracted_root: Path, db_path: Path) -> None:
    """导入前确认 catalog 完整，且引用的 blob 都在解压根下。"""
    connection = sqlite3.connect(db_path)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.DatabaseError as exc:
        raise ValueError("备份中的 catalog.db 无法打开或已损坏") from exc
    finally:
        connection.close()
    if result is None or str(result[0]).lower() != "ok":
        raise ValueError("备份中的 catalog.db 完整性检查失败")
    missing: list[str] = []
    for key in _catalog_storage_keys(db_path):
        relative = Path(key)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"备份 catalog 含有非法 storage_key: {key}")
        if not (extracted_root / relative).is_file():
            missing.append(key)
    if missing:
        preview = "、".join(missing[:5])
        raise ValueError(f"备份缺少 catalog 引用的文件内容: {preview}")


def _is_under_blob_store(relative: Path) -> bool:
    """相对路径是否落在工作区 blob 目录下。"""
    posix = relative.as_posix()
    return posix == BLOB_PREFIX or posix.startswith(f"{BLOB_PREFIX}/")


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


def _stage_workspace_for_export(root: Path, staging_root: Path) -> None:
    """
    把工作空间收成可打包的目录。

    ``catalog.db`` 走一致性快照，不复制活库的 ``-wal`` / ``-shm``。
    其余文件仍按相对路径复制，并继续排除缓存与残留快照目录。
    """
    staging_root.mkdir(parents=True, exist_ok=True)
    source_db = catalog_db_path(root)
    with blob_lifecycle_lock(root):
        if source_db.is_file():
            _snapshot_catalog_db(source_db, catalog_db_path(staging_root))
            for key in _catalog_storage_keys(catalog_db_path(staging_root)):
                relative = Path(key)
                source_blob = root / relative
                if not source_blob.is_file():
                    raise FileNotFoundError(f"导出失败：catalog 引用的 blob 不存在: {key}")
                target = staging_root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_blob, target)
        for path in root.rglob("*"):
            rel = path.relative_to(root)
            if (
                _is_under_workspace_fx_cache(rel)
                or _is_template_library_snapshot(rel)
                or _is_portable_settings_snapshot(rel)
                or _is_under_blob_store(rel)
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
    ``-wal``、``-shm`` 拆开复制。归档顶层布局保持 ``<工作区目录名>/...``，以便旧导入路径继续可用。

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


def _extract_workspace_zip(zip_path: Path, extract_root: Path) -> None:
    """逐个校验成员路径后再解压，不使用未校验的 ``extractall()``。"""
    extract_root = extract_root.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ValueError(f"备份成员数量超过上限 {MAX_ZIP_MEMBERS}")
        total_bytes = 0
        for info in infos:
            if info.file_size > MAX_ZIP_MEMBER_BYTES:
                raise ValueError(f"备份成员过大: {info.filename}")
            total_bytes += info.file_size
            if total_bytes > MAX_ZIP_TOTAL_BYTES:
                raise ValueError("备份解压后总大小超过上限")
            compressed = max(info.compress_size, 1)
            if (
                info.file_size >= _ZIP_RATIO_MIN_BYTES
                and info.file_size / compressed > MAX_ZIP_COMPRESSION_RATIO
            ):
                raise ValueError(f"备份成员压缩率过高: {info.filename}")
            target = _safe_extract_target(extract_root, info.filename)
            if info.is_dir() or info.filename.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with zf.open(info, "r") as source, target.open("wb") as destination:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_ZIP_MEMBER_BYTES or written > info.file_size:
                        raise ValueError(f"备份成员解压超出声明大小: {info.filename}")
                    destination.write(chunk)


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
    每个成员必须落在解压根之下。备份里的模板库会合并进应用模板库，不留在新工作空间目录中。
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
