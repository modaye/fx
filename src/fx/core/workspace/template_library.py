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

_LIBRARY_LOCKS_GUARD = threading.Lock()
_LIBRARY_LOCKS: dict[str, threading.RLock] = {}


class TemplateLibraryError(ValueError):
    """模板库清单损坏，或 ``stored_filename`` 不能落在 ``files/`` 内。"""


def _library_lock(root: Path) -> threading.RLock:
    """同一模板库根目录共用一把可重入锁。"""
    key = str(root.resolve())
    with _LIBRARY_LOCKS_GUARD:
        lock = _LIBRARY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LIBRARY_LOCKS[key] = lock
        return lock


def resolve_stored_file(files_dir: Path, stored_filename: str) -> Path:
    """
    把清单里的 ``stored_filename`` 解析到 ``files_dir`` 之下。

    只接受单层文件名。绝对路径、``..`` 和分隔符一律拒绝。
    """
    raw = (stored_filename or "").strip()
    if not raw or raw in {".", ".."}:
        raise TemplateLibraryError(f"模板文件名非法: {stored_filename!r}")
    if Path(raw).is_absolute() or "/" in raw or "\\" in raw or raw != Path(raw).name:
        raise TemplateLibraryError(f"模板文件名非法: {stored_filename!r}")
    files_root = files_dir.resolve()
    target = (files_root / raw).resolve()
    try:
        target.relative_to(files_root)
    except ValueError as exc:
        raise TemplateLibraryError(f"模板文件名非法: {stored_filename!r}") from exc
    return target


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


class TemplateLibraryService:
    """管理复制到应用数据目录中的模板文件。"""

    def __init__(self, root: Path | None = None) -> None:
        self._root = (root or get_app_data_dir() / "template_library").resolve()
        self._files_dir = self._root / "files"
        self._manifest_path = self._root / "templates.json"
        self._files_dir.mkdir(parents=True, exist_ok=True)
        self._lock = _library_lock(self._root)

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _read_rows(self) -> list[dict[str, str]]:
        if not self._manifest_path.is_file():
            return []
        try:
            data = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise TemplateLibraryError(f"无法读取模板库清单: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise TemplateLibraryError("模板库清单已损坏，拒绝当作空库继续写入") from exc
        if not isinstance(data, list):
            raise TemplateLibraryError("模板库清单格式无效，拒绝当作空库继续写入")
        return [x for x in data if isinstance(x, dict)]

    def _write_rows(self, rows: list[dict[str, str]]) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(rows, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(dir=self._root, prefix=".templates-", suffix=".json")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._manifest_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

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
                if r.get("id") and r.get("stored_filename")
            ]
            return sorted(items, key=lambda x: x.name.casefold())

    def add_template(self, source: Path, name: str | None = None) -> TemplateLibraryItem:
        """复制本机文件到模板库。"""
        src = source.resolve()
        if not src.is_file():
            raise FileNotFoundError(f"模板文件不存在: {src}")
        with self._lock:
            tid = uuid.uuid4().hex
            stored = f"{tid}{src.suffix.lower()}"
            dest = resolve_stored_file(self._files_dir, stored)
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
            rows = self._read_rows()
            rows.append(row)
            self._write_rows(rows)
            return self._row_to_item(row)

    def rename_template(self, template_id: str, name: str) -> None:
        """修改模板显示名。"""
        with self._lock:
            rows = self._read_rows()
            changed = False
            for row in rows:
                if row.get("id") == template_id:
                    row["name"] = name.strip() or row.get("name", "")
                    row["updated_at"] = self._now()
                    changed = True
                    break
            if changed:
                self._write_rows(rows)

    def replace_template_file(self, template_id: str, source: Path) -> None:
        """替换某个模板的文件内容。先复制到临时文件，成功后再改清单并替换正式文件。"""
        src = source.resolve()
        if not src.is_file():
            raise FileNotFoundError(f"模板文件不存在: {src}")
        with self._lock:
            rows = self._read_rows()
            for row in rows:
                if row.get("id") != template_id:
                    continue
                stored = f"{template_id}{src.suffix.lower()}"
                dest = resolve_stored_file(self._files_dir, stored)
                fd, tmp_name = tempfile.mkstemp(dir=self._files_dir, prefix=".tpl-", suffix=".part")
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    shutil.copy2(src, tmp_path)
                    old = str(row.get("stored_filename", ""))
                    row["stored_filename"] = stored
                    row["original_filename"] = src.name
                    row["updated_at"] = self._now()
                    os.replace(tmp_path, dest)
                    self._write_rows(rows)
                    if old and old != stored:
                        try:
                            resolve_stored_file(self._files_dir, old).unlink(missing_ok=True)
                        except (OSError, TemplateLibraryError):
                            pass
                except BaseException:
                    tmp_path.unlink(missing_ok=True)
                    raise
                return
            raise KeyError(template_id)

    def delete_template(self, template_id: str) -> None:
        """删除模板条目及托管文件。"""
        with self._lock:
            rows = self._read_rows()
            kept: list[dict[str, str]] = []
            for row in rows:
                if row.get("id") == template_id:
                    stored = row.get("stored_filename", "")
                    if stored:
                        try:
                            resolve_stored_file(self._files_dir, stored).unlink(missing_ok=True)
                        except (OSError, TemplateLibraryError):
                            pass
                    continue
                kept.append(row)
            self._write_rows(kept)

    def write_snapshot(self, dest: Path) -> bool:
        """
        把当前模板库写成一份快照。

        只复制清单里仍然存在的文件。库是空的时返回 ``False``，调用方不必写入备份。
        """
        with self._lock:
            rows = []
            for row in self._read_rows():
                stored = str(row.get("stored_filename", ""))
                try:
                    path = resolve_stored_file(self._files_dir, stored)
                except TemplateLibraryError:
                    continue
                if path.is_file():
                    rows.append(row)
            if not rows:
                return False
            files_dir = dest / "files"
            files_dir.mkdir(parents=True, exist_ok=True)
            for row in rows:
                stored = str(row.get("stored_filename", ""))
                shutil.copy2(resolve_stored_file(self._files_dir, stored), files_dir / stored)
            (dest / "templates.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            return True

    def merge_snapshot(self, snapshot: Path) -> int:
        """
        把备份里的模板库合并进当前库。

        相同 id 用备份覆盖文件和名称；当前库里多出来的模板保留。返回实际合并的条数。
        非法 ``stored_filename`` 使整次合并失败，已复制的文件会撤回。
        """
        manifest = snapshot / "templates.json"
        if not manifest.is_file():
            return 0
        try:
            incoming = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TemplateLibraryError("备份中的模板库清单无法读取") from exc
        if not isinstance(incoming, list):
            raise TemplateLibraryError("备份中的模板库清单格式无效")
        with self._lock:
            current = self._read_rows()
            by_id = {str(row.get("id", "")): row for row in current if row.get("id")}
            order = [str(row.get("id", "")) for row in current if row.get("id")]
            merged = 0
            copied: list[Path] = []
            self._files_dir.mkdir(parents=True, exist_ok=True)
            snapshot_files = (snapshot / "files").resolve()
            try:
                for row in incoming:
                    if not isinstance(row, dict) or not row.get("id") or not row.get("stored_filename"):
                        continue
                    stored = str(row["stored_filename"])
                    dest = resolve_stored_file(self._files_dir, stored)
                    source = resolve_stored_file(snapshot_files, stored)
                    if not source.is_file():
                        continue
                    existed = dest.is_file()
                    shutil.copy2(source, dest)
                    if not existed:
                        copied.append(dest)
                    template_id = str(row["id"])
                    by_id[template_id] = {key: str(value) for key, value in row.items()}
                    if template_id not in order:
                        order.append(template_id)
                    merged += 1
                if merged:
                    self._write_rows([by_id[template_id] for template_id in order if template_id in by_id])
            except BaseException:
                for path in copied:
                    path.unlink(missing_ok=True)
                raise
            return merged

    def _snapshot_file(self, row: dict[str, str]) -> Path:
        return resolve_stored_file(self._files_dir, str(row.get("stored_filename", "")))

    def read_template_bytes(self, template_id: str) -> bytes:
        """读取模板文件内容。"""
        with self._lock:
            for item in self.list_templates():
                if item.id == template_id:
                    return resolve_stored_file(self._files_dir, item.stored_filename).read_bytes()
            raise KeyError(template_id)

    def _row_to_item(self, row: dict[str, str]) -> TemplateLibraryItem:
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
    "TemplateLibraryError",
    "TemplateLibraryItem",
    "TemplateLibraryService",
    "resolve_stored_file",
]
