"""跨会话的 Qt 设置（QSettings 持久化），供「导出文件设置」「文件冲突设置」等对话框读写。"""

from __future__ import annotations

import json

from PySide6.QtGui import QColor

from fx.presentation.adapters.qt_settings import user_settings

from fx.domain.file_conflict import (
    FileConflictStrategy,
    normalize_file_conflict_strategy,
)
from fx.domain.generation_rules import (
    DocumentGenerationRule,
    default_generation_rules,
    new_generation_rule_id,
    rule_from_dict,
    rule_to_dict,
)
from fx.domain.goal_seek import (
    GoalSeekPreset,
    new_preset_id,
    preset_from_dict,
    preset_to_dict,
)

DEFAULT_SYSTEM_TITLE = "FX 文件资源管理"
DEFAULT_NAVIGATION_SUBTITLE = "工作空间 · 目录树 · 预览与导入"
_SETTINGS_KEY_SYSTEM_TITLE = "preferences/system_title"
_SETTINGS_KEY_NAVIGATION_SUBTITLE = "preferences/navigation_subtitle"

_SETTINGS_KEY_FILE_CONFLICT = "preferences/file_conflict_strategy"
_SETTINGS_KEY_SAVE_AS_REVEAL = "preferences/save_as_reveal_in_explorer"
_SETTINGS_KEY_CERT_RESULT_REVEAL = "preferences/cert_result_reveal_in_explorer"
_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI = "preferences/layer_double_pdf_dpi"
_DEFAULT_LAYER_DOUBLE_PDF_DPI = 300

_SETTINGS_KEY_VALIDITY_ENABLED = "preferences/validity_highlight_enabled"
_SETTINGS_KEY_VALIDITY_SUBSTRING = "preferences/validity_column_substring"
_SETTINGS_KEY_VALIDITY_URGENT_DAYS = "preferences/validity_urgent_within_days"
_SETTINGS_KEY_VALIDITY_WARN_DAYS = "preferences/validity_warn_within_days"
_SETTINGS_KEY_VALIDITY_EXPIRED_BG = "preferences/validity_expired_bg"
_SETTINGS_KEY_VALIDITY_URGENT_BG = "preferences/validity_urgent_bg"
_SETTINGS_KEY_VALIDITY_WARN_BG = "preferences/validity_warn_bg"

_DEFAULT_VALIDITY_SUBSTRING = "终止日期"
_DEFAULT_VALIDITY_URGENT_DAYS = 10
_DEFAULT_VALIDITY_WARN_DAYS = 30
_DEFAULT_VALIDITY_EXPIRED_BG = "#FFCDD2"
_DEFAULT_VALIDITY_URGENT_BG = "#FFE0B2"
_DEFAULT_VALIDITY_WARN_BG = "#FFF9C4"

_SETTINGS_KEY_GOAL_SEEK_PRESETS = "preferences/excel_goal_seek_presets"
_SETTINGS_KEY_GENERATION_RULES = "preferences/document_generation_rules"

_SETTINGS_KEY_CERT_SCAN_DOCX_IMAGES = "preferences/cert_scan_include_docx_images"
"""证件有效期扫描是否包含 Word 文档内嵌图片（默认开启）。"""

_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT = "preferences/cert_scan_excel_autofit_columns"
"""有效期报告是否按单元格内容调整列宽（默认开启）。"""

_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT = "preferences/cert_extract_excel_autofit_columns"
"""信息提取表是否按单元格内容调整列宽（默认开启）。"""

_SETTINGS_KEY_OCR_MODEL = "preferences/ocr_model"
"""OCR 模型尺寸：tiny / small / medium（默认 small，兼顾准确率与速度）。"""

OCR_MODEL_TINY = "tiny"
OCR_MODEL_SMALL = "small"
OCR_MODEL_MEDIUM = "medium"
DEFAULT_OCR_MODEL = OCR_MODEL_SMALL
OCR_MODEL_CHOICES: tuple[tuple[str, str], ...] = (
    (OCR_MODEL_TINY, "快速（oar tiny）— 最快，大批量时可选用"),
    (OCR_MODEL_SMALL, "均衡（oar small）— 默认，速度与精度折中"),
    (OCR_MODEL_MEDIUM, "精细（oar medium）— 更准，更慢"),
)

_DEFAULT_GOAL_SEEK_PRESETS: tuple[GoalSeekPreset, ...] = (
    GoalSeekPreset(
        id="default-fengwang",
        label="封网后",
        goal_header_pattern=r"设计手册封网后方程式",
        var_header_pattern=r"设计手册封网后δn",
        goal_value=0.0,
    ),
    GoalSeekPreset(
        id="default-luoxian",
        label="落线后",
        goal_header_pattern=r"设计手册落线后状态-方程B",
        var_header_pattern=r"设计手册落线后δn-变量B",
        goal_value=0.0,
    ),
)


def read_system_title() -> str:
    """应用/项目显示名称（主窗口标题、导航面板主标题、关于对话框等）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_SYSTEM_TITLE, DEFAULT_SYSTEM_TITLE)
    s = "" if raw is None else str(raw).strip()
    return s if s else DEFAULT_SYSTEM_TITLE


def write_system_title(value: str) -> None:
    """持久化系统显示名称；空字符串时恢复为默认。"""
    settings = user_settings()
    s = str(value).strip()
    settings.setValue(_SETTINGS_KEY_SYSTEM_TITLE, s if s else DEFAULT_SYSTEM_TITLE)


def read_navigation_subtitle() -> str:
    """导航面板主标题下方说明文字。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_NAVIGATION_SUBTITLE, DEFAULT_NAVIGATION_SUBTITLE)
    s = "" if raw is None else str(raw).strip()
    return s if s else DEFAULT_NAVIGATION_SUBTITLE


def write_navigation_subtitle(value: str) -> None:
    """持久化导航面板副标题；空字符串时恢复为默认。"""
    settings = user_settings()
    s = str(value).strip()
    settings.setValue(
        _SETTINGS_KEY_NAVIGATION_SUBTITLE, s if s else DEFAULT_NAVIGATION_SUBTITLE
    )


def format_main_window_title(
    *,
    system_title: str | None = None,
    workspace_display: str | None = None,
) -> str:
    """主窗口标题：``系统名称`` 或 ``系统名称 — 工作空间名``。"""
    base = (system_title if system_title is not None else read_system_title()).strip()
    if not base:
        base = DEFAULT_SYSTEM_TITLE
    ws = (workspace_display or "").strip()
    if not ws:
        return base
    return f"{base} — {ws}"


def read_file_conflict_strategy() -> str:
    """
    读取全局「文件名冲突」策略：``overwrite`` | ``auto_rename`` | ``skip``。

    应用于新建文件/文件夹、本地导入、数据导入、合并写入、批量 Word 生成等路径。
    """
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_FILE_CONFLICT, FileConflictStrategy.AUTO_RENAME)
    return normalize_file_conflict_strategy(None if raw is None else str(raw))


def write_file_conflict_strategy(value: str) -> None:
    """持久化全局文件名冲突策略。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_FILE_CONFLICT, normalize_file_conflict_strategy(value))


def read_save_as_reveal_in_explorer() -> bool:
    """另存为到本机成功后，是否在文件管理器中选中该文件（默认关闭）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_SAVE_AS_REVEAL, False)
    if raw in (True, "true", "1", 1, "on", "yes"):
        return True
    if raw in (False, "false", "0", 0, "off", "no", ""):
        return False
    return bool(raw)


def write_save_as_reveal_in_explorer(value: bool) -> None:
    """持久化「另存为后选中文件」选项。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_SAVE_AS_REVEAL, bool(value))


def read_cert_result_reveal_in_explorer() -> bool:
    """证件检查或提取完成后，是否在文件资源管理器中选中结果（默认开启）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_CERT_RESULT_REVEAL, True)
    return _bool_from_settings(raw, True)


def write_cert_result_reveal_in_explorer(value: bool) -> None:
    """持久化「证件结果完成后在资源管理器中选中」。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_CERT_RESULT_REVEAL, bool(value))


def read_layer_double_pdf_dpi() -> int:
    """读取双层 PDF 转换的栅格化 DPI（默认 300，限制在 72–1200）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI, _DEFAULT_LAYER_DOUBLE_PDF_DPI)
    try:
        return max(72, min(1200, int(str(raw).strip())))
    except (TypeError, ValueError):
        return _DEFAULT_LAYER_DOUBLE_PDF_DPI


def write_layer_double_pdf_dpi(value: int) -> None:
    """持久化双层 PDF 转换 DPI。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_LAYER_DOUBLE_PDF_DPI, max(72, min(1200, int(value))))


def _bool_from_settings(raw: object, default: bool) -> bool:
    if raw in (True, "true", "1", 1, "on", "yes"):
        return True
    if raw in (False, "false", "0", 0, "off", "no", ""):
        return False
    if raw is None:
        return default
    return bool(raw)


def read_validity_highlight_enabled() -> bool:
    """是否根据「终止日期」类列对整行着色（默认开启）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_VALIDITY_ENABLED, True)
    return _bool_from_settings(raw, True)


def write_validity_highlight_enabled(value: bool) -> None:
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_VALIDITY_ENABLED, bool(value))


def read_validity_column_substring() -> str:
    """列名包含该子串的列视为终止日期列（如「有效终止日期」）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_VALIDITY_SUBSTRING, _DEFAULT_VALIDITY_SUBSTRING)
    s = "" if raw is None else str(raw).strip()
    return s if s else _DEFAULT_VALIDITY_SUBSTRING


def write_validity_column_substring(value: str) -> None:
    settings = user_settings()
    s = str(value).strip()
    settings.setValue(_SETTINGS_KEY_VALIDITY_SUBSTRING, s if s else _DEFAULT_VALIDITY_SUBSTRING)


def read_validity_urgent_within_days() -> int:
    """「临近过期」较紧迫档：距终止日剩余整天数 ≤ 该值时着色（默认 10）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_VALIDITY_URGENT_DAYS, _DEFAULT_VALIDITY_URGENT_DAYS)
    try:
        return max(0, min(365, int(str(raw).strip())))
    except (TypeError, ValueError):
        return _DEFAULT_VALIDITY_URGENT_DAYS


def write_validity_urgent_within_days(value: int) -> None:
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_VALIDITY_URGENT_DAYS, max(0, min(365, int(value))))


def read_validity_warn_within_days() -> int:
    """「临近过期」提醒档：须 ≥ 紧迫档；距终止日剩余整天数 ≤ 该值且 > 紧迫档时着色（默认 30）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_VALIDITY_WARN_DAYS, _DEFAULT_VALIDITY_WARN_DAYS)
    urgent = read_validity_urgent_within_days()
    try:
        w = int(str(raw).strip())
    except (TypeError, ValueError):
        w = _DEFAULT_VALIDITY_WARN_DAYS
    return max(urgent, min(3660, w))


def write_validity_warn_within_days(value: int) -> None:
    settings = user_settings()
    raw_u = settings.value(_SETTINGS_KEY_VALIDITY_URGENT_DAYS, _DEFAULT_VALIDITY_URGENT_DAYS)
    try:
        urgent = max(0, min(365, int(str(raw_u).strip())))
    except (TypeError, ValueError):
        urgent = _DEFAULT_VALIDITY_URGENT_DAYS
    settings.setValue(_SETTINGS_KEY_VALIDITY_WARN_DAYS, max(urgent, min(3660, int(value))))


def _read_qcolor_setting(key: str, default_hex: str) -> QColor:
    settings = user_settings()
    raw = settings.value(key, default_hex)
    c = QColor("" if raw is None else str(raw).strip())
    if not c.isValid():
        return QColor(default_hex)
    return c


def read_validity_expired_bg_color() -> QColor:
    """已过期行背景色。"""
    return _read_qcolor_setting(_SETTINGS_KEY_VALIDITY_EXPIRED_BG, _DEFAULT_VALIDITY_EXPIRED_BG)


def read_validity_urgent_bg_color() -> QColor:
    """紧迫档（默认距终止日 ≤10 天）行背景色。"""
    return _read_qcolor_setting(_SETTINGS_KEY_VALIDITY_URGENT_BG, _DEFAULT_VALIDITY_URGENT_BG)


def read_validity_warn_bg_color() -> QColor:
    """提醒档（默认距终止日 11–30 天）行背景色。"""
    return _read_qcolor_setting(_SETTINGS_KEY_VALIDITY_WARN_BG, _DEFAULT_VALIDITY_WARN_BG)


def write_validity_expired_bg_color(value: QColor) -> None:
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_VALIDITY_EXPIRED_BG, value.name(QColor.NameFormat.HexRgb))


def write_validity_urgent_bg_color(value: QColor) -> None:
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_VALIDITY_URGENT_BG, value.name(QColor.NameFormat.HexRgb))


def write_validity_warn_bg_color(value: QColor) -> None:
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_VALIDITY_WARN_BG, value.name(QColor.NameFormat.HexRgb))


def read_cert_scan_include_docx_images() -> bool:
    """
    证件有效期扫描是否同时检查 Word 文档中插入的证件图片（默认开启）。

    很多证件以「拍照后插入 Word」的方式归档，只扫独立图片会漏掉这类材料。
    """
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_CERT_SCAN_DOCX_IMAGES, True)
    return _bool_from_settings(raw, True)


def write_cert_scan_include_docx_images(value: bool) -> None:
    """持久化「扫描 Word 内嵌证件图片」开关。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_CERT_SCAN_DOCX_IMAGES, bool(value))


def read_cert_scan_excel_autofit() -> bool:
    """有效期报告是否按单元格内容调整列宽（默认开启）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT, True)
    return _bool_from_settings(raw, True)


def write_cert_scan_excel_autofit(value: bool) -> None:
    """持久化有效期报告的列宽自适应开关。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT, bool(value))


def read_cert_extract_excel_autofit() -> bool:
    """信息提取表是否按单元格内容调整列宽（默认开启）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT, True)
    return _bool_from_settings(raw, True)


def write_cert_extract_excel_autofit(value: bool) -> None:
    """持久化信息提取表的列宽自适应开关。"""
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT, bool(value))


def normalize_ocr_model(value: object) -> str:
    """将偏好值规范为 tiny/small/medium；非法值回落默认 tiny。"""
    token = "" if value is None else str(value).strip().lower()
    allowed = {item[0] for item in OCR_MODEL_CHOICES}
    if token in allowed:
        return token
    return DEFAULT_OCR_MODEL


def read_ocr_model() -> str:
    """读取全局 OCR 模型尺寸（默认 tiny）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_OCR_MODEL, DEFAULT_OCR_MODEL)
    return normalize_ocr_model(raw)


def write_ocr_model(value: str) -> None:
    """持久化 OCR 模型尺寸，并立刻应用到 layer OCR 运行时。"""
    model = normalize_ocr_model(value)
    settings = user_settings()
    settings.setValue(_SETTINGS_KEY_OCR_MODEL, model)
    apply_ocr_engine_preferences()


def apply_ocr_engine_preferences() -> None:
    """
    把 QSettings 中的 OCR 模型同步到 layer 运行时。

    固定使用 oar-ocr-json；尺寸取自 :func:`read_ocr_model`。
    环境变量 ``LAYER_OAROCR_SIZE`` 仍可覆盖尺寸。
    """
    from layer.ocr.engine import configure_ocr

    configure_ocr(backend="oar", oar_size=read_ocr_model())


def read_goal_seek_presets() -> list[GoalSeekPreset]:
    """读取全局 Excel 单变量求解规则列表（正则匹配表头）。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_GOAL_SEEK_PRESETS)
    if raw is None or raw == "":
        return list(_DEFAULT_GOAL_SEEK_PRESETS)
    try:
        if isinstance(raw, str):
            data = json.loads(raw)
        elif isinstance(raw, (list, tuple)):
            data = list(raw)
        else:
            return list(_DEFAULT_GOAL_SEEK_PRESETS)
    except (json.JSONDecodeError, TypeError):
        return list(_DEFAULT_GOAL_SEEK_PRESETS)
    if not isinstance(data, list):
        return list(_DEFAULT_GOAL_SEEK_PRESETS)
    out: list[GoalSeekPreset] = []
    seen: set[str] = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        p = preset_from_dict(item)
        if p is None or p.id in seen:
            continue
        seen.add(p.id)
        out.append(p)
    return out if out else list(_DEFAULT_GOAL_SEEK_PRESETS)


def write_goal_seek_presets(presets: list[GoalSeekPreset]) -> None:
    """持久化求解规则；空列表时恢复为内置默认两条。"""
    settings = user_settings()
    cleaned: list[GoalSeekPreset] = []
    seen: set[str] = set()
    for p in presets:
        if not p.goal_header_pattern.strip() or not p.var_header_pattern.strip():
            continue
        pid = p.id.strip() or new_preset_id()
        if pid in seen:
            continue
        seen.add(pid)
        cleaned.append(
            GoalSeekPreset(
                id=pid,
                label=p.label.strip(),
                goal_header_pattern=p.goal_header_pattern.strip(),
                var_header_pattern=p.var_header_pattern.strip(),
                goal_value=float(p.goal_value),
            ),
        )
    if not cleaned:
        cleaned = list(_DEFAULT_GOAL_SEEK_PRESETS)
    payload = json.dumps([preset_to_dict(p) for p in cleaned], ensure_ascii=False)
    settings.setValue(_SETTINGS_KEY_GOAL_SEEK_PRESETS, payload)


def read_document_generation_rules() -> list[DocumentGenerationRule]:
    """读取全局生成文档规则。还没保存过时返回内置的「模板文件」规则。"""
    settings = user_settings()
    raw = settings.value(_SETTINGS_KEY_GENERATION_RULES)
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


def write_document_generation_rules(rules: list[DocumentGenerationRule]) -> None:
    """持久化生成规则。空列表时恢复为内置的「模板文件」规则。"""
    settings = user_settings()
    cleaned: list[DocumentGenerationRule] = []
    seen: set[str] = set()
    for rule in rules:
        pattern = rule.header_pattern.strip()
        if not pattern:
            continue
        rule_id = rule.id.strip() or new_generation_rule_id()
        if rule_id in seen:
            continue
        seen.add(rule_id)
        cleaned.append(
            DocumentGenerationRule(
                id=rule_id,
                label=rule.label.strip(),
                header_pattern=pattern,
                filename_header_pattern=rule.filename_header_pattern.strip(),
            ),
        )
    if not cleaned:
        cleaned = default_generation_rules()
    payload = json.dumps([rule_to_dict(rule) for rule in cleaned], ensure_ascii=False)
    settings.setValue(_SETTINGS_KEY_GENERATION_RULES, payload)


__all__ = [
    "DEFAULT_NAVIGATION_SUBTITLE",
    "DEFAULT_OCR_MODEL",
    "DEFAULT_SYSTEM_TITLE",
    "OCR_MODEL_CHOICES",
    "OCR_MODEL_MEDIUM",
    "OCR_MODEL_SMALL",
    "OCR_MODEL_TINY",
    "apply_ocr_engine_preferences",
    "format_main_window_title",
    "normalize_ocr_model",
    "read_cert_extract_excel_autofit",
    "read_cert_result_reveal_in_explorer",
    "read_cert_scan_excel_autofit",
    "read_cert_scan_include_docx_images",
    "read_document_generation_rules",
    "read_file_conflict_strategy",
    "read_goal_seek_presets",
    "read_layer_double_pdf_dpi",
    "read_navigation_subtitle",
    "read_ocr_model",
    "read_save_as_reveal_in_explorer",
    "read_system_title",
    "read_validity_column_substring",
    "read_validity_expired_bg_color",
    "read_validity_highlight_enabled",
    "read_validity_urgent_bg_color",
    "read_validity_urgent_within_days",
    "read_validity_warn_bg_color",
    "read_validity_warn_within_days",
    "write_cert_extract_excel_autofit",
    "write_cert_result_reveal_in_explorer",
    "write_cert_scan_excel_autofit",
    "write_cert_scan_include_docx_images",
    "write_document_generation_rules",
    "write_file_conflict_strategy",
    "write_goal_seek_presets",
    "write_layer_double_pdf_dpi",
    "write_navigation_subtitle",
    "write_ocr_model",
    "write_save_as_reveal_in_explorer",
    "write_system_title",
    "write_validity_column_substring",
    "write_validity_expired_bg_color",
    "write_validity_highlight_enabled",
    "write_validity_urgent_bg_color",
    "write_validity_urgent_within_days",
    "write_validity_warn_bg_color",
    "write_validity_warn_within_days",
]
