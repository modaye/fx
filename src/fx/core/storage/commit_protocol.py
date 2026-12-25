"""Blob 与元数据之间的可恢复操作日志。

文件系统和 SQLite 不能做成同一个原子事务。这里把“字节已落盘、引用尚未提交”
记下来，启动时再按引用关系回收。
"""

from __future__ import annotations

import json
from pathlib import Path


class BlobCommitJournal:
    """工作空间内的追加日志。每行一条 JSON。"""

    def __init__(self, workspace_root: Path) -> None:
        self._path = workspace_root / "data" / "blob_commit_journal.jsonl"

    def record_prepared(self, blob_key: str) -> None:
        """字节已经落盘，元数据还没提交。"""
        self._append({"state": "prepared", "blob_key": blob_key})

    def record_committed(self, blob_key: str) -> None:
        """引用该 blob 的元数据已经提交。"""
        self._append({"state": "committed", "blob_key": blob_key})

    def record_recovered(self, blob_key: str) -> None:
        """启动恢复已经处理过这个键，不再把它当作未完成操作。"""
        self._append({"state": "recovered", "blob_key": blob_key})

    def pending_keys(self) -> set[str]:
        """仍停留在 prepared、尚未 committed 的键。"""
        pending: dict[str, str] = {}
        if not self._path.is_file():
            return set()
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            key = str(item.get("blob_key", ""))
            state = str(item.get("state", ""))
            if not key:
                continue
            if state == "prepared":
                pending[key] = state
            elif state in {"committed", "recovered"}:
                pending.pop(key, None)
        return set(pending)

    def _append(self, payload: dict[str, str]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
