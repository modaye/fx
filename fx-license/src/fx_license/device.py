"""
本机设备指纹（离线绑定注册码）。
"""

from __future__ import annotations

import hashlib
import platform
import sys


def _windows_machine_guid() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
        )
        guid, _ = winreg.QueryValueEx(key, "MachineGuid")
        winreg.CloseKey(key)
        return str(guid).strip() or None
    except OSError:
        return None


def collect_device_parts() -> list[str]:
    """收集用于指纹的原始字段（便于支持人员核对）。"""
    parts: list[str] = [f"platform={sys.platform}", f"node={platform.node()}", f"machine={platform.machine()}"]
    guid = _windows_machine_guid()
    if guid:
        parts.append(f"machine_guid={guid}")
    return parts


def device_fingerprint() -> str:
    """
    生成稳定设备码（32 位大写十六进制）。

    同一台 Windows 机器在常规环境下应保持稳定；重装系统可能变化。
    """
    material = "|".join(collect_device_parts())
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32].upper()


__all__ = ["collect_device_parts", "device_fingerprint"]
