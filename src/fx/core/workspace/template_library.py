"""应用级文件模板库：模板文件复制到 app data，由程序托管。Core 实现，不依赖旧 services。"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fx.paths import get_app_data_dir

TEMPLATE_LIBRARY_SNAPSHOT_DIR = ".fx-template-library"
"""工作空间备份里存放模板库快照的目录名。不进入虚拟目录树。"""

_ROOT_LOCKS: dict[str, threading.RLock] = {}
_ROOT_LOCKS_GUARD = threading.Lock()


def _lock_for_root(root: Path) -> threading.RLock:
    """按模板库根目录返回进程内可重入库锁，读写共用同一把锁。"""
    key = str(root)
    with _ROOT_LOCKS_GUARD:
        lock = _ROOT_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_LOCKS[key] = lock
        return lock


def require_stored_filename(stored_filename: str) -> str:
    """
    只接受 ``files/`` 下的单层文件名。

    拒绝空名、``.``、``..``、绝对路径、盘符和路径分隔符，避免把托管路径拼出库目录。
    """
    name = str(stored_filename)
    if not name or name in {".", ".."}:
        raise ValueError(f"模板文件名非法: {stored_filename!r}")
    if "/" in name or "\\" in name:
        raise ValueError(f"模板文件名非法: {stored_filename!r}")
    if Path(name).is_absolute() or (len(name) >= 2 and name[1] == ":"):
        raise ValueError(f"模板文件名非法: {stored_filename!r}")
    if name != Path(name).name:
        raise ValueError(f"模板文件名非法: {stored_filename!r}")
    return name


def resolve_under_files(files_dir: Path, stored_filename: str) -> Path:
    """把 ``stored_filename`` 解析到 ``files_dir`` 之下；越界则拒绝。"""
    name = require_stored_filename(stored_filename)
    root = files_dir.resolve()
    candidate = (root / name).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"模板文件名非法: {stored_filename!r}") from exc
    return candidate


def _atomic_write_text(path: Path, text: str) -> None:
    """先写同目录临时文件并 fsync，再 ``os.replace``，避免清单写到一半损坏。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".fx-tmp-", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _load_manifest_rows(path: Path) -> list[dict[str, object]]:
    """
    读取模板清单。

    文件不存在视为空库。JSON 损坏、无法读取或根节点不是列表时抛错，不得当成空库。
    """
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError("无法读取模板库清单") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("模板库清单损坏") from exc
    if not isinstance(data, list):
        raise ValueError("模板库清单损坏")
    return [row for row in data if isinstance(row, dict)]


@dataclass(frozen=True, slots=True)
class TemplateLibraryItem:
    """模板库条目。"""

    id: str
    name: str
    original_filename: str
    stored_filename: str
    created_at: str
    updated_at: str

    @property
    def suffix(self) -> str:
        return Path(self.original_filename).suffix


@dataclass(slots=True)
class _MergeInstall:
    """一次合并里已经落到 ``files/`` 的文件，失败时用来撤回。"""

    dest: Path
    backup: Path | None


class TemplateLibraryService:
    """管理复制到应用数据目录中的模板文件。"""

    def __init__(self, root: Path | None = None) -> None:
        self._root = (root or get_app_data_dir() / "template_library").resolve()
        self._files_dir = self._root / "files"
        self._manifest_path = self._root / "templates.json"
        self._lock = _lock_for_root(self._root)
        self._files_dir.mkdir(parents=True, exist_ok=True)

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _library_file(self, stored_filename: str) -> Path:
        return resolve_under_files(self._files_dir, stored_filename)

    def _snapshot_source(self, snapshot: Path, stored_filename: str) -> Path:
        return resolve_under_files(snapshot / "files", stored_filename)

    def _read_rows(self) -> list[dict[str, object]]:
        return _load_manifest_rows(self._manifest_path)

    def _write_rows(self, rows: list[dict[str, object]]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            self._manifest_path,
            json.dumps(rows, ensure_ascii=False, indent=2),
        )

    def _safe_unlink(self, stored_filename: str) -> None:
        """只删除 ``files/`` 内的托管文件；非法名直接忽略，避免删到库外。"""
        try:
            path = self._library_file(stored_filename)
        except ValueError:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def list_templates(self) -> list[TemplateLibraryItem]:
        """返回按名称排序的模板条目。"""
        with self._lock:
            rows = self._read_rows()
            items = [
                TemplateLibraryItem(
                    id=str(r.get("id", "")),
                    name=str(r.get("name", "")),
                    original_filename=str(r.get("original_filename", "")),
                    stored_filename=str(r.get("stored_filename", "")),
                    created_at=str(r.get("created_at", "")),
                    updated_at=str(r.get("updated_at", "")),
                )
                for r in rows
                if r.get("id") and r.get("stored_filename") and self._is_listable(r)
            ]
            return sorted(items, key=lambda x: x.name.casefold())

    def _is_listable(self, row: dict[str, object]) -> bool:
        try:
            require_stored_filename(str(row.get("stored_filename", "")))
        except ValueError:
            return False
        return True

    def add_template(self, source: Path, name: str | None = None) -> TemplateLibraryItem:
        """复制本机文件到模板库。"""
        src = source.resolve()
        if not src.is_file():
            raise FileNotFoundError(f"模板文件不存在: {src}")
        with self._lock:
            rows = self._read_rows()
            tid = uuid.uuid4().hex
            stored = f"{tid}{src.suffix.lower()}"
            dest = self._library_file(stored)
            shutil.copy2(src, dest)
            now = self._now()
            row = {
                "id": tid,
                "name": (name or src.stem).strip() or src.name,
                "original_filename": src.name,
                "stored_filename": stored,
                "created_at": now,
                "updated_at": now,
            }
            rows.append(row)
            try:
                self._write_rows(rows)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise
            return self._row_to_item(row)

    def rename_template(self, template_id: str, name: str) -> None:
        """修改模板显示名。"""
        with self._lock:
            rows = self._read_rows()
            changed = False
            for row in rows:
                if row.get("id") == template_id:
                    row["name"] = name.strip() or str(row.get("name", ""))
                    row["updated_at"] = self._now()
                    changed = True
                    break
            if changed:
                self._write_rows(rows)

    def replace_template_file(self, template_id: str, source: Path) -> None:
        """替换某个模板的文件内容。先复制到新文件，成功后再改清单并删除旧文件。"""
        src = source.resolve()
        if not src.is_file():
            raise FileNotFoundError(f"模板文件不存在: {src}")
        with self._lock:
            rows = self._read_rows()
            for row in rows:
                if row.get("id") != template_id:
                    continue
                old = str(row.get("stored_filename", ""))
                stored = f"{template_id}{src.suffix.lower()}"
                dest = self._library_file(stored)
                old_path = self._existing_library_file(old)
                backup: Path | None = None
                tmp = self._files_dir / f".{stored}.{uuid.uuid4().hex}.tmp"
                try:
                    if dest.is_file():
                        backup = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.bak")
                        shutil.copy2(dest, backup)
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dest)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    if backup is not None:
                        backup.unlink(missing_ok=True)
                    raise
                row["stored_filename"] = stored
                row["original_filename"] = src.name
                row["updated_at"] = self._now()
                try:
                    self._write_rows(rows)
                except BaseException:
                    if backup is not None and backup.is_file():
                        os.replace(backup, dest)
                    elif old_path != dest:
                        dest.unlink(missing_ok=True)
                    raise
                if backup is not None:
                    backup.unlink(missing_ok=True)
                if old and old != stored:
                    self._safe_unlink(old)
                return
            raise KeyError(template_id)

    def _existing_library_file(self, stored_filename: str) -> Path | None:
        if not stored_filename:
            return None
        try:
            return self._library_file(stored_filename)
        except ValueError:
            return None

    def delete_template(self, template_id: str) -> None:
        """删除模板条目及托管文件。"""
        with self._lock:
            rows = self._read_rows()
            kept: list[dict[str, object]] = []
            removed: str | None = None
            for row in rows:
                if row.get("id") == template_id:
                    removed = str(row.get("stored_filename", ""))
                    continue
                kept.append(row)
            self._write_rows(kept)
            if removed:
                self._safe_unlink(removed)

    def write_snapshot(self, dest: Path) -> bool:
        """
        把当前模板库写成一份快照。

        只复制清单里仍然存在、且文件名合法的文件。库是空的时返回 ``False``，调用方不必写入备份。
        """
        with self._lock:
            rows = [row for row in self._read_rows() if self._snapshot_source_exists(row)]
            if not rows:
                return False
            files_dir = dest / "files"
            files_dir.mkdir(parents=True, exist_ok=True)
            for row in rows:
                stored = str(row.get("stored_filename", ""))
                shutil.copy2(self._snapshot_file(row), resolve_under_files(files_dir, stored))
            _atomic_write_text(
                dest / "templates.json",
                json.dumps(rows, ensure_ascii=False, indent=2),
            )
            return True

    def _snapshot_source_exists(self, row: dict[str, object]) -> bool:
        try:
            return self._snapshot_file(row).is_file()
        except ValueError:
            return False

    def merge_snapshot(self, snapshot: Path) -> int:
        """
        把备份里的模板库合并进当前库。

        相同 id 用备份覆盖文件和名称；当前库里多出来的模板保留。返回实际合并的条数。
        非法 ``stored_filename`` 或损坏的快照清单会失败，且不得写出库目录。
        合并中途失败时撤回已经复制进本库的文件。
        """
        manifest = snapshot / "templates.json"
        if not manifest.is_file():
            return 0
        with self._lock:
            incoming = _load_manifest_rows(manifest)
            current = self._read_rows()
            by_id = {str(row.get("id", "")): row for row in current if row.get("id")}
            order = [str(row.get("id", "")) for row in current if row.get("id")]
            prepared: list[tuple[dict[str, object], str, Path]] = []
            for row in incoming:
                if not row.get("id") or not row.get("stored_filename"):
                    continue
                stored = str(row["stored_filename"])
                source = self._snapshot_source(snapshot, stored)
                self._library_file(stored)
                if not source.is_file():
                    continue
                prepared.append((row, stored, source))
            installed: list[_MergeInstall] = []
            merged = 0
            try:
                self._files_dir.mkdir(parents=True, exist_ok=True)
                for row, stored, source in prepared:
                    dest = self._library_file(stored)
                    backup: Path | None = None
                    if dest.is_file():
                        backup = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.bak")
                        shutil.copy2(dest, backup)
                    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
                    try:
                        shutil.copy2(source, tmp)
                        os.replace(tmp, dest)
                    except BaseException:
                        tmp.unlink(missing_ok=True)
                        if backup is not None:
                            backup.unlink(missing_ok=True)
                        raise
                    installed.append(_MergeInstall(dest=dest, backup=backup))
                    template_id = str(row["id"])
                    by_id[template_id] = {key: str(value) for key, value in row.items()}
                    if template_id not in order:
                        order.append(template_id)
                    merged += 1
                if merged:
                    self._write_rows([by_id[template_id] for template_id in order if template_id in by_id])
            except BaseException:
                self._rollback_merge(installed)
                raise
            self._discard_merge_backups(installed)
            return merged

    def _rollback_merge(self, installed: list[_MergeInstall]) -> None:
        for item in reversed(installed):
            try:
                if item.backup is not None and item.backup.is_file():
                    os.replace(item.backup, item.dest)
                else:
                    item.dest.unlink(missing_ok=True)
            except OSError:
                pass

    def _discard_merge_backups(self, installed: list[_MergeInstall]) -> None:
        for item in installed:
            if item.backup is not None:
                item.backup.unlink(missing_ok=True)

    def _snapshot_file(self, row: dict[str, object]) -> Path:
        return self._library_file(str(row.get("stored_filename", "")))

    def read_template_bytes(self, template_id: str) -> bytes:
        """读取模板文件内容。"""
        with self._lock:
            for item in self.list_templates():
                if item.id == template_id:
                    return self._library_file(item.stored_filename).read_bytes()
            raise KeyError(template_id)

    def _row_to_item(self, row: dict[str, object]) -> TemplateLibraryItem:
        return TemplateLibraryItem(
            id=str(row.get("id", "")),
            name=str(row.get("name", "")),
            original_filename=str(row.get("original_filename", "")),
            stored_filename=str(row.get("stored_filename", "")),
            created_at=str(row.get("created_at", "")),
            updated_at=str(row.get("updated_at", "")),
        )


__all__ = [
    "TEMPLATE_LIBRARY_SNAPSHOT_DIR",
    "TemplateLibraryItem",
    "TemplateLibraryService",
]
