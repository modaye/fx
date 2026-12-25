"""证件 Application API。

本机目录扫描与信息提取从这里进入。工作区扫描见 ``scan`` 与 ``info_extract``。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from fx.features.certificates.application.use_cases.certificates import (
    ExtractLocalFolder,
    ScanLocalFolder,
)
from fx.features.certificates.domain.validity_row_highlight import (
    ValidityHighlightSettings,
    ValidityRowTier,
    compute_row_validity_tiers,
)


def scan_local_folder(
    folder: Path,
    rule_set: Any,
    *,
    ocr: Callable[[bytes], list[dict]],
    today: date | None = None,
    **kwargs: Any,
) -> Any:
    """扫描本机目录并写出有效期 Excel。"""
    from fx.features.certificates.composition import local_folder_port

    return ScanLocalFolder(local_folder_port()).execute(
        folder, rule_set, ocr=ocr, today=today, **kwargs
    )


def extract_local_folder(
    folder: Path,
    *,
    ocr: Callable[[bytes], list[dict]],
    profiles: Any,
    **kwargs: Any,
) -> Any:
    """对本机目录提取证件信息。"""
    from fx.features.certificates.composition import local_folder_port

    return ExtractLocalFolder(local_folder_port()).execute(
        folder, ocr=ocr, profiles=profiles, **kwargs
    )


__all__ = [
    "ValidityHighlightSettings",
    "ValidityRowTier",
    "compute_row_validity_tiers",
    "extract_local_folder",
    "scan_local_folder",
]
