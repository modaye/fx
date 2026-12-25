"""读取奥维地图文件时的错误。

页签把这些异常转成给用户看的短句，不把临时路径或堆栈直接弹出来。
"""

from __future__ import annotations


class OvitalMapError(Exception):
    """奥维地图读取失败的基类。说明文字应能直接给用户看。"""


class OvitalFormatError(OvitalMapError):
    """文件头或结构对不上支持的 ``.ovkml`` / ``.kml`` / ``.ovobj``。"""


class OvitalDecodeError(OvitalMapError):
    """文件能识别，但没有解出可显示的点或线。"""


__all__ = ["OvitalDecodeError", "OvitalFormatError", "OvitalMapError"]
