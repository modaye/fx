"""外部编辑：Office 实况副本、临时路径约定与稳定类型。"""

from fx.core.external_edit.office_live_copy import (
    is_file_locked,
    is_open_in_external_app,
    load_external_edit_bytes,
    office_snapshot_is_complete,
    read_locked_office_document,
    snapshot_running_office_path_keys,
)
from fx.core.external_edit.temp_paths import (
    ALLOWED_TEMP_PREFIXES,
    is_allowed_temp_prefix,
    watch_key,
)
from fx.core.external_edit.types import (
    ExternalEditCommit,
    RegisteredCopyOpen,
    RegisteredCopyOutcome,
    RegisteredRefreshOutcome,
    SYNC_PENDING_TIMEOUT_MS,
    SYNC_SAVED_TIMEOUT_MS,
    format_external_copy_notice,
)

__all__ = [
    "ALLOWED_TEMP_PREFIXES",
    "ExternalEditCommit",
    "RegisteredCopyOpen",
    "RegisteredCopyOutcome",
    "RegisteredRefreshOutcome",
    "SYNC_PENDING_TIMEOUT_MS",
    "SYNC_SAVED_TIMEOUT_MS",
    "format_external_copy_notice",
    "is_allowed_temp_prefix",
    "is_file_locked",
    "is_open_in_external_app",
    "load_external_edit_bytes",
    "office_snapshot_is_complete",
    "read_locked_office_document",
    "snapshot_running_office_path_keys",
    "watch_key",
]
