"""Blob 与元数据之间的可恢复操作日志。

文件系统和 SQLite 不能做成同一个原子事务。这里把“字节已落盘、引用尚未提交”
记下来，启动时再按引用关系回收。

崩溃或断电可能留下不完整的最后一行，或中间被写坏的记录。解析时跳过这些行，
避免单行损坏阻断工作区打开。恢复完成后压缩日志，只保留仍处于 prepared 的键。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from loguru import logger

from fx.domain.storage_spec import is_managed_blob_key

#: 这些状态表示该键已经离开未完成集合，不再参与启动恢复。
_SETTLED_STATES = frozenset({"committed", "recovered"})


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
        """仍停留在 prepared、尚未 committed 的键。

        尾行截断会被忽略；中间损坏行记警告后跳过。单行损坏不得抛到调用方。
        """
        return set(self._replay_pending())

    def compact(self) -> None:
        """把日志重写成仍 pending 的 prepared 记录。可重复执行。"""
        if not self._path.is_file():
            return
        pending = self._replay_pending()
        self._rewrite_pending(pending)

    def _replay_pending(self) -> dict[str, str]:
        """按追加顺序回放日志，得到当前仍未完成的键。"""
        pending: dict[str, str] = {}
        for item in self._iter_records():
            key = str(item.get("blob_key", "") or "")
            state = str(item.get("state", "") or "")
            if not key or not is_managed_blob_key(key):
                continue
            if state == "prepared":
                pending[key] = state
            elif state in _SETTLED_STATES:
                pending.pop(key, None)
        return pending

    def _iter_records(self) -> list[dict[str, Any]]:
        """读取日志中可解析的记录。

        最后一行没有换行且 JSON 不完整时，视为崩溃截断，直接丢弃。
        其余无法解析的行视为中间损坏，记警告后跳过。
        """
        if not self._path.is_file():
            return []
        raw = self._path.read_bytes()
        if not raw:
            return []

        ends_with_newline = raw.endswith(b"\n")
        lines = raw.splitlines()
        last_index = len(lines) - 1
        records: list[dict[str, Any]] = []
        for index, line_bytes in enumerate(lines):
            truncated_tail = index == last_index and not ends_with_newline
            try:
                line = line_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                if truncated_tail:
                    logger.warning(
                        "blob 提交日志尾部截断，已忽略无法解码的行: {} ({})",
                        self._path,
                        exc,
                    )
                else:
                    logger.warning(
                        "blob 提交日志第 {} 行不是合法 UTF-8，已跳过: {} ({})",
                        index + 1,
                        self._path,
                        exc,
                    )
                continue
            if not line.strip():
                continue
            record = self._parse_line(
                line,
                line_number=index + 1,
                truncated_tail=truncated_tail,
            )
            if record is not None:
                records.append(record)
        return records

    def _parse_line(
        self,
        line: str,
        *,
        line_number: int,
        truncated_tail: bool,
    ) -> dict[str, Any] | None:
        """解析单行 JSON。损坏时返回 ``None``，不向外抛出。"""
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            if truncated_tail:
                logger.warning(
                    "blob 提交日志尾部截断，已忽略不完整行: {} ({})",
                    self._path,
                    exc,
                )
            else:
                logger.warning(
                    "blob 提交日志第 {} 行损坏，已跳过: {} ({})",
                    line_number,
                    self._path,
                    exc,
                )
            return None
        if not isinstance(item, dict):
            logger.warning(
                "blob 提交日志第 {} 行不是对象，已跳过: {}",
                line_number,
                self._path,
            )
            return None
        return item

    def _append(self, payload: dict[str, str]) -> None:
        """追加完整一行并刷盘，降低崩溃时只留下半行的窗口。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def _rewrite_pending(self, pending: dict[str, str]) -> None:
        """原子重写日志文件，只保留仍 pending 的键。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"state": "prepared", "blob_key": key}, ensure_ascii=False) + "\n"
            for key in sorted(pending)
        ]
        fd, tmp_name = tempfile.mkstemp(
            dir=self._path.parent,
            prefix=".blob-commit-journal-",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.writelines(lines)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
