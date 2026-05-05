"""file_conflict 领域值规范化。"""

from __future__ import annotations

from fx.domain.file_conflict import FileConflictStrategy, normalize_file_conflict_strategy


def test_normalize_defaults_invalid() -> None:
    assert normalize_file_conflict_strategy(None) == str(FileConflictStrategy.AUTO_RENAME)
    assert normalize_file_conflict_strategy("") == str(FileConflictStrategy.AUTO_RENAME)
    assert normalize_file_conflict_strategy("garbage") == str(FileConflictStrategy.AUTO_RENAME)


def test_normalize_accepts_canonical() -> None:
    assert normalize_file_conflict_strategy("overwrite") == "overwrite"
    assert normalize_file_conflict_strategy("skip") == "skip"
    assert normalize_file_conflict_strategy("auto_rename") == "auto_rename"
