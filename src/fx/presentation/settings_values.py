"""通过 ``SettingsStore`` 读取跨会话用户偏好。

Feature Presentation 与壳层共用这些键，避免再依赖 ``fx.ui.user_preferences``。
真正的 QSettings 仍由 Qt Adapter 登记到 :func:`get_settings_store`。
"""

from __future__ import annotations

import json

from fx.core.settings.store import SettingsStore, get_settings_store
from fx.domain.file_conflict import FileConflictStrategy, normalize_file_conflict_strategy
from fx.domain.generation_rules import (
    DocumentGenerationRule,
    default_generation_rules,
    rule_from_dict,
)
from fx.presentation.adapters.qt_settings import user_settings as _qt_user_settings

_SETTINGS_KEY_FILE_CONFLICT = "preferences/file_conflict_strategy"
_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI = "preferences/layer_double_pdf_dpi"
_DEFAULT_LAYER_DOUBLE_PDF_DPI = 300
_SETTINGS_KEY_CERT_RESULT_REVEAL = "preferences/cert_result_reveal_in_explorer"
_SETTINGS_KEY_CERT_SCAN_DOCX_IMAGES = "preferences/cert_scan_include_docx_images"
_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT = "preferences/cert_scan_excel_autofit_columns"
_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT = "preferences/cert_extract_excel_autofit_columns"
_SETTINGS_KEY_GENERATION_RULES = "preferences/document_generation_rules"


def settings_store() -> SettingsStore:
    """返回已登记的设置存储；尚未登记时由 Qt Adapter 自动装上。"""
    try:
        return get_settings_store()
    except RuntimeError:
        return _qt_user_settings()


def bool_from_settings(raw: object, default: bool) -> bool:
    """把设置值收成布尔。无法识别时回落 ``default``。"""
    if raw in (True, "true", "1", 1, "on", "yes"):
        return True
    if raw in (False, "false", "0", 0, "off", "no", ""):
        return False
    if raw is None:
        return default
    return bool(raw)


def read_file_conflict_strategy() -> str:
    """读取全局文件名冲突策略。"""
    raw = settings_store().value(_SETTINGS_KEY_FILE_CONFLICT, FileConflictStrategy.AUTO_RENAME)
    return normalize_file_conflict_strategy(None if raw is None else str(raw))


def read_layer_double_pdf_dpi() -> int:
    """读取双层 PDF 栅格化 DPI，限制在 72–1200。"""
    raw = settings_store().value(_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI, _DEFAULT_LAYER_DOUBLE_PDF_DPI)
    try:
        return max(72, min(1200, int(str(raw).strip())))
    except (TypeError, ValueError):
        return _DEFAULT_LAYER_DOUBLE_PDF_DPI


def read_cert_result_reveal_in_explorer() -> bool:
    """证件结果完成后是否在资源管理器中选中。默认开启。"""
    raw = settings_store().value(_SETTINGS_KEY_CERT_RESULT_REVEAL, True)
    return bool_from_settings(raw, True)


def read_cert_scan_include_docx_images() -> bool:
    """证件扫描是否包含 Word 内嵌图片。默认开启。"""
    raw = settings_store().value(_SETTINGS_KEY_CERT_SCAN_DOCX_IMAGES, True)
    return bool_from_settings(raw, True)


def read_cert_scan_excel_autofit() -> bool:
    """有效期报告是否按内容调整列宽。默认开启。"""
    raw = settings_store().value(_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT, True)
    return bool_from_settings(raw, True)


def read_cert_extract_excel_autofit() -> bool:
    """信息提取表是否按内容调整列宽。默认开启。"""
    raw = settings_store().value(_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT, True)
    return bool_from_settings(raw, True)


def read_document_generation_rules() -> list[DocumentGenerationRule]:
    """读取全局生成文档规则。尚未保存时返回内置规则。"""
    raw = settings_store().value(_SETTINGS_KEY_GENERATION_RULES)
    if raw is None or raw == "":
        return default_generation_rules()
    try:
        if isinstance(raw, str):
            data = json.loads(raw)
        elif isinstance(raw, (list, tuple)):
            data = list(raw)
        else:
            return default_generation_rules()
    except (json.JSONDecodeError, TypeError):
        return default_generation_rules()
    if not isinstance(data, list):
        return default_generation_rules()
    out: list[DocumentGenerationRule] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        rule = rule_from_dict(item)
        if rule is None or rule.id in seen:
            continue
        seen.add(rule.id)
        out.append(rule)
    return out if out else default_generation_rules()


__all__ = [
    "bool_from_settings",
    "read_cert_extract_excel_autofit",
    "read_cert_result_reveal_in_explorer",
    "read_cert_scan_excel_autofit",
    "read_cert_scan_include_docx_images",
    "read_document_generation_rules",
    "read_file_conflict_strategy",
    "read_layer_double_pdf_dpi",
    "settings_store",
]
