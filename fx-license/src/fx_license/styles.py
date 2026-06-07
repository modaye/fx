"""签发工具样式：优先加载 FX 主工程 ``style.qss`` + ``license.qss``。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication


def _read(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _fx_resources_dir() -> Path | None:
    """workspace 内 ``fx/src/fx/resources``。"""
    root = Path(__file__).resolve().parents[2].parent
    res = root / "src" / "fx" / "resources"
    return res if res.is_dir() else None


def apply_license_tool_stylesheet(app: QApplication) -> None:
    parts: list[str] = []
    fx_res = _fx_resources_dir()
    if fx_res is not None:
        parts.append(_read(fx_res / "style.qss"))
        parts.append(_read(fx_res / "license.qss"))
    else:
        bundled = Path(__file__).resolve().parent / "resources" / "license_tool.qss"
        parts.append(_read(bundled))
    combined = "\n".join(p for p in parts if p.strip())
    if combined:
        app.setStyleSheet(combined)


__all__ = ["apply_license_tool_stylesheet"]
