"""工作空间注册、导入导出与切换（复制策略）。"""

from __future__ import annotations

import json
import shutil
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
        self._app_paths.active_marker.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_active_workspace_id(self) -> str | None:
        path = self._app_paths.active_marker
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get("workspace_id")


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
        with zipfile.ZipFile(staging_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in root.rglob("*"):
                rel = path.relative_to(root)
                if (
                    _is_under_workspace_fx_cache(rel)
                    or _is_template_library_snapshot(rel)
                    or _is_portable_settings_snapshot(rel)
                ):
                    continue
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
        if archive_path.exists():
            archive_path.unlink()
        shutil.move(str(staging_zip), str(archive_path))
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


def _restore_template_library_snapshot(extracted_root: Path, library_root: Path) -> None:
    """导入时把备份里的模板库合并进目标库，并从工作空间目录里拿走这份快照。"""
    snapshot = extracted_root / TEMPLATE_LIBRARY_SNAPSHOT_DIR
    if not snapshot.is_dir():
        return
    TemplateLibraryService(library_root).merge_snapshot(snapshot)
    shutil.rmtree(snapshot, ignore_errors=True)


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
    备份里的模板库会合并进应用模板库，不留在新工作空间目录中。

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
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(tmp_path)
        children = list(tmp_path.iterdir())
        if len(children) != 1 or not children[0].is_dir():
            raise ValueError("zip 格式无效：期望单一顶层目录")
        extracted = children[0]
        assert_importable_workspace_extract(extracted)
        portable_settings = detach_snapshot_from_workspace(extracted)
        if portable_settings is not None:
            if portable_settings_out is not None:
                portable_settings_out.append(portable_settings)
            else:
                # 没有交给界面线程时只恢复文件，QSettings 由界面 Adapter 写回。
                apply_portable_files(portable_settings, app_data_dir)
        library_root = (
            template_library_root
            if template_library_root is not None
            else app_data_dir / "template_library"
        )
        _restore_template_library_snapshot(extracted, library_root)
        wid = str(uuid.uuid4())
        dest = app_data_dir / "workspaces" / wid
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copytree(extracted, dest, dirs_exist_ok=True)
        with registry_session(app_data_dir) as session:
            row = WorkspaceRow(id=wid, name=display_name, root_path=str(dest.resolve()))
            session.add(row)
            session.commit()
            session.refresh(row)
            return _to_summary(row)
