"""证件结果 Excel 的导出选项。

列宽是否按内容适应，由「证件有效期规则」和「证件信息提取设置」
各自记住。写出文件时再读，工作区扫描和本机文件夹扫描因此用同一套开关。
读不到设置（例如尚未登记 SettingsStore）时按开启处理，不让已经算完的结果写不出去。
"""

from __future__ import annotations

from loguru import logger

from fx.core.settings.store import get_settings_store

__all__ = ["cert_extract_fit_columns", "cert_scan_fit_columns"]

_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT = "preferences/cert_scan_excel_autofit_columns"
_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT = "preferences/cert_extract_excel_autofit_columns"


def cert_scan_fit_columns() -> bool:
    """有效期报告是否按单元格内容调整列宽。默认开启。"""
    return _read_flag(_SETTINGS_KEY_CERT_SCAN_EXCEL_AUTOFIT)


def cert_extract_fit_columns() -> bool:
    """信息提取表是否按单元格内容调整列宽。默认开启。"""
    return _read_flag(_SETTINGS_KEY_CERT_EXTRACT_EXCEL_AUTOFIT)


def _read_flag(key: str) -> bool:
    """从 SettingsStore 读取布尔开关。失败时视为开启。"""
    try:
        raw = get_settings_store().value(key, True)
    except RuntimeError:
        return True
    except Exception as exc:  # noqa: BLE001 - 偏好不可用不能挡住报表
        logger.warning("读取证件 Excel 列宽设置失败，改为按内容适应: {}", exc)
        return True
    if raw in (True, "true", "1", 1, "on", "yes"):
        return True
    if raw in (False, "false", "0", 0, "off", "no", ""):
        return False
    if raw is None:
        return True
    return bool(raw)
