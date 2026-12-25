"""导航面板快捷入口：可配置项定义与 QSettings 持久化。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from fx.core.settings.store import SettingsStore
from fx.presentation.adapters.qt_settings import user_settings

# 动作 id（持久化键，勿随意改名）
NAV_IMPORT_FILES = "import_files"
NAV_IMPORT_FOLDER = "import_folder"
NAV_REFRESH_TREE = "refresh_tree"
NAV_IMPORT_DATA = "import_data"
NAV_IMPORT_WORKSPACE = "import_workspace"
NAV_EXPORT_WORKSPACE = "export_workspace"
NAV_WORD_INTEGRITY = "word_integrity"
NAV_WORD_TO_PDF = "word_to_pdf"
NAV_WORD_TO_DOUBLE_PDF = "word_to_double_pdf"
# 旧版单独的「Excel 转双层 PDF」；读取配置时映射到 NAV_WORD_TO_DOUBLE_PDF
NAV_EXCEL_TO_DOUBLE_PDF = "excel_to_double_pdf"
NAV_MERGE_DOCX = "merge_docx"
NAV_MERGE_PDF = "merge_pdf"
NAV_CERT_SCAN = "cert_scan"
NAV_CERT_INFO = "cert_info"

_SETTINGS_KEY_NAV_ACTIONS = "preferences/navigation_panel_actions"
_SETTINGS_KEY_CERT_NAV_PROMOTED = "preferences/navigation_panel_cert_promoted"
# 旧版只在「恰好等于旧默认七项」时才补证件入口；自定义过导航的用户缺卡但仍已打标。
# v2 再补一次：只要还缺证件入口就追加，之后用户取消勾选仍不会被加回。
_SETTINGS_KEY_CERT_NAV_PROMOTED_V2 = "preferences/navigation_panel_cert_promoted_v2"

NAVIGATION_PANEL_COLUMNS_PER_ROW = 4
"""导航面板快捷卡片每行最多显示数量；超出自动换到下一行。"""

DEFAULT_NAVIGATION_ACTION_IDS: tuple[str, ...] = (
    NAV_IMPORT_FILES,
    NAV_IMPORT_FOLDER,
    NAV_REFRESH_TREE,
    NAV_WORD_TO_PDF,
    NAV_WORD_TO_DOUBLE_PDF,
    NAV_MERGE_DOCX,
    NAV_MERGE_PDF,
    NAV_CERT_SCAN,
    NAV_CERT_INFO,
)

# 加上证件两项之前的默认集合。已保存成这一套的用户，下次读取时补上新入口。
_LEGACY_DEFAULT_ACTION_IDS = frozenset(
    {
        NAV_IMPORT_FILES,
        NAV_IMPORT_FOLDER,
        NAV_REFRESH_TREE,
        NAV_WORD_TO_PDF,
        NAV_WORD_TO_DOUBLE_PDF,
        NAV_MERGE_DOCX,
        NAV_MERGE_PDF,
    }
)

ALL_NAVIGATION_ACTION_IDS: tuple[str, ...] = (
    NAV_IMPORT_FILES,
    NAV_IMPORT_FOLDER,
    NAV_REFRESH_TREE,
    NAV_IMPORT_DATA,
    NAV_IMPORT_WORKSPACE,
    NAV_EXPORT_WORKSPACE,
    NAV_WORD_INTEGRITY,
    NAV_WORD_TO_PDF,
    NAV_WORD_TO_DOUBLE_PDF,
    NAV_MERGE_DOCX,
    NAV_MERGE_PDF,
    NAV_CERT_SCAN,
    NAV_CERT_INFO,
)


@dataclass(frozen=True, slots=True)
class NavigationActionSpec:
    """单个导航面板快捷入口的展示与信号绑定。"""

    action_id: str
    settings_label: str
    emoji: str
    title: str
    description: str
    signal_name: str


NAVIGATION_ACTION_SPECS: dict[str, NavigationActionSpec] = {
    NAV_IMPORT_FILES: NavigationActionSpec(
        NAV_IMPORT_FILES,
        "导入文件",
        "📄",
        "导入文件",
        "将本地文件复制到当前目录（树选中文件夹或根）",
        "import_files_requested",
    ),
    NAV_IMPORT_FOLDER: NavigationActionSpec(
        NAV_IMPORT_FOLDER,
        "导入文件夹",
        "📁",
        "导入文件夹",
        "递归复制本地目录结构",
        "import_folder_requested",
    ),
    NAV_REFRESH_TREE: NavigationActionSpec(
        NAV_REFRESH_TREE,
        "刷新树",
        "🔄",
        "刷新树",
        "重建左侧目录树缓存（F5）",
        "refresh_tree_requested",
    ),
    NAV_IMPORT_DATA: NavigationActionSpec(
        NAV_IMPORT_DATA,
        "导入数据源",
        "📊",
        "导入数据源",
        "预览并导入 Excel / CSV 等数据文件到工作空间目录",
        "import_data_requested",
    ),
    NAV_IMPORT_WORKSPACE: NavigationActionSpec(
        NAV_IMPORT_WORKSPACE,
        "导入工作空间",
        "📥",
        "导入工作空间",
        "从备份包解压并注册新的工作空间",
        "import_workspace_backup_requested",
    ),
    NAV_EXPORT_WORKSPACE: NavigationActionSpec(
        NAV_EXPORT_WORKSPACE,
        "导出工作空间",
        "📤",
        "导出工作空间",
        "将当前工作空间打包为备份文件",
        "export_workspace_backup_requested",
    ),
    NAV_WORD_INTEGRITY: NavigationActionSpec(
        NAV_WORD_INTEGRITY,
        "Word 文件校验",
        "✅",
        "Word 文件校验",
        "校验当前目标文件夹子树内 Word 文档完整性",
        "word_integrity_requested",
    ),
    NAV_WORD_TO_PDF: NavigationActionSpec(
        NAV_WORD_TO_PDF,
        "Word/Excel 转 PDF",
        "📄",
        "转 PDF",
        "对本机 Word / Excel 批量转换为 PDF（输出到源文件同目录）",
        "word_to_pdf_local_requested",
    ),
    NAV_WORD_TO_DOUBLE_PDF: NavigationActionSpec(
        NAV_WORD_TO_DOUBLE_PDF,
        "Word/Excel 转双层 PDF",
        "📑",
        "转双层 PDF",
        "对本机 Word / Excel 批量生成可搜索的双层 PDF",
        "word_to_double_pdf_local_requested",
    ),
    NAV_MERGE_DOCX: NavigationActionSpec(
        NAV_MERGE_DOCX,
        "合并 Word",
        "📎",
        "合并 Word",
        "将多个本机 Word 文档按顺序合并为一个文件",
        "merge_docx_local_requested",
    ),
    NAV_MERGE_PDF: NavigationActionSpec(
        NAV_MERGE_PDF,
        "合并 PDF",
        "🔗",
        "合并 PDF",
        "将多个本机 PDF 按顺序合并为一个文件",
        "merge_pdf_local_requested",
    ),
    NAV_CERT_SCAN: NavigationActionSpec(
        NAV_CERT_SCAN,
        "检查证件有效期",
        "🔍",
        "检查证件有效期",
        "选择本机文件夹，识别证件是否过期并生成 Excel",
        "cert_scan_local_requested",
    ),
    NAV_CERT_INFO: NavigationActionSpec(
        NAV_CERT_INFO,
        "提取证件信息",
        "🧾",
        "提取证件信息",
        "选择本机文件夹，按证件类型抽出字段并生成 Excel",
        "cert_info_local_requested",
    ),
}


def _migrate_legacy_action_id(action_id: str) -> str | None:
    """
    将历史导航 id 映射到当前有效 id。

    ``excel_to_double_pdf`` 已并入 ``word_to_double_pdf``（Word/Excel 共用一项）。
    """
    if action_id == NAV_EXCEL_TO_DOUBLE_PDF:
        return NAV_WORD_TO_DOUBLE_PDF
    if action_id in NAVIGATION_ACTION_SPECS:
        return action_id
    return None


def _normalize_action_ids(raw_ids: object) -> list[str]:
    if raw_ids is None:
        return []
    if isinstance(raw_ids, str):
        items = [p for p in raw_ids.split(",") if p.strip()]
    else:
        try:
            items = list(raw_ids)
        except TypeError:
            return []
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        aid = str(item).strip()
        if not aid:
            continue
        mapped = _migrate_legacy_action_id(aid)
        if mapped is None or mapped in seen:
            continue
        seen.add(mapped)
        out.append(mapped)
    return out


def _ids_from_settings_raw(raw: object) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = raw.split(",")
    else:
        try:
            parts = list(raw)
        except TypeError:
            return []
        parts = [str(p) for p in parts]
    return _normalize_action_ids(parts)


def read_navigation_panel_action_ids() -> list[str]:
    """读取导航面板显示的快捷功能 id 列表（保持用户配置顺序）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_NAV_ACTIONS)
    ids = _ids_from_settings_raw(raw)
    if not ids:
        return list(DEFAULT_NAVIGATION_ACTION_IDS)
    return _promote_legacy_defaults(settings, ids)


def _promote_legacy_defaults(settings: SettingsStore, ids: list[str]) -> list[str]:
    """
    旧导航没有「检查证件有效期 / 提取证件信息」时补上，并默认展示。

    v2 升级一次：不论原先是旧默认还是已自定义过其它入口，只要还缺证件项就追加。
    记过 v2 标记之后，用户再取消勾选也不会被加回来。
    """
    if settings.value(_SETTINGS_KEY_CERT_NAV_PROMOTED_V2):
        return ids
    settings.setValue(_SETTINGS_KEY_CERT_NAV_PROMOTED_V2, "1")
    settings.setValue(_SETTINGS_KEY_CERT_NAV_PROMOTED, "1")
    promoted = list(ids)
    changed = False
    for action_id in (NAV_CERT_SCAN, NAV_CERT_INFO):
        if action_id not in promoted:
            promoted.append(action_id)
            changed = True
    if changed:
        settings.setValue(_SETTINGS_KEY_NAV_ACTIONS, ",".join(promoted))
    settings.sync()
    _ = _LEGACY_DEFAULT_ACTION_IDS
    return promoted


def write_navigation_panel_action_ids(action_ids: Sequence[str]) -> None:
    """持久化导航面板可见快捷项；至少保留一项。

    用户主动保存时一并打上证件入口升级标记，避免下次读取又把取消勾选的项加回来。
    """
    ids = _normalize_action_ids(list(action_ids))
    if not ids:
        ids = list(DEFAULT_NAVIGATION_ACTION_IDS)
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_NAV_ACTIONS, ",".join(ids))
    settings.setValue(_SETTINGS_KEY_CERT_NAV_PROMOTED, "1")
    settings.setValue(_SETTINGS_KEY_CERT_NAV_PROMOTED_V2, "1")
    settings.sync()


__all__ = [
    "ALL_NAVIGATION_ACTION_IDS",
    "NAVIGATION_PANEL_COLUMNS_PER_ROW",
    "DEFAULT_NAVIGATION_ACTION_IDS",
    "NAVIGATION_ACTION_SPECS",
    "NavigationActionSpec",
    "NAV_EXPORT_WORKSPACE",
    "NAV_IMPORT_DATA",
    "NAV_IMPORT_FILES",
    "NAV_IMPORT_FOLDER",
    "NAV_IMPORT_WORKSPACE",
    "NAV_REFRESH_TREE",
    "NAV_WORD_INTEGRITY",
    "NAV_WORD_TO_PDF",
    "NAV_WORD_TO_DOUBLE_PDF",
    "NAV_EXCEL_TO_DOUBLE_PDF",
    "NAV_MERGE_DOCX",
    "NAV_MERGE_PDF",
    "NAV_CERT_SCAN",
    "NAV_CERT_INFO",
    "read_navigation_panel_action_ids",
    "write_navigation_panel_action_ids",
]
