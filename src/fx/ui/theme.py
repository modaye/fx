"""
应用级 Qt 样式：从包内加载 QSS。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication


def package_resources_dir() -> Path:
    """``fx`` 包下的 ``resources`` 目录。"""
    return Path(__file__).resolve().parent.parent / "resources"


def _read_qss_if_exists(path: Path) -> str:
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def apply_light_stylesheet(app: QApplication) -> None:
    """加载浅色 ``style.qss`` 与 ``license.qss``；文件缺失时静默跳过。"""
    res = package_resources_dir()
    parts = [_read_qss_if_exists(res / "style.qss"), _read_qss_if_exists(res / "license.qss")]
    combined = "\n".join(p for p in parts if p.strip())
    if combined:
        app.setStyleSheet(combined)


def apply_license_stylesheet(app: QApplication) -> None:
    """仅加载注册相关样式（用于尚未加载完整主题时）。"""
    base = _read_qss_if_exists(package_resources_dir() / "style.qss")
    license_qss = _read_qss_if_exists(package_resources_dir() / "license.qss")
    combined = "\n".join(p for p in (base, license_qss) if p.strip())
    if combined:
        app.setStyleSheet(combined)


def tree_branch_expander_stylesheet() -> str:
    """
    侧栏目录树分支展开/收起箭头（与 py-tplx ``file_tree_panel`` 一致）。

    使用 ``icons/Right arrow.svg``、``icons/down arrow.svg``；缺失任一则返回空串。

    ``url()`` 内使用 ``resolve().as_posix()`` 的绝对路径（与 py-tplx 一致）。``file://``
    形式在部分环境下会被 Qt 拼成 ``cwd + file:...`` 导致无法加载 SVG。
    """
    icons_dir = package_resources_dir() / "icons"
    right_arrow = icons_dir / "Right arrow.svg"
    down_arrow = icons_dir / "down arrow.svg"
    if not right_arrow.is_file() or not down_arrow.is_file():
        return ""
    # 使用 POSIX 绝对路径，勿用 file:// URI；否则 Qt 可能与 cwd 拼接成无效路径。
    ra = right_arrow.resolve().as_posix()
    da = down_arrow.resolve().as_posix()
    return f"""
        QTreeView::branch,
        QTreeView::branch:has-siblings:!adjoins-item,
        QTreeView::branch:has-siblings:adjoins-item,
        QTreeView::branch:!has-children:!has-siblings:adjoins-item {{
            border-image: none;
            image: none;
        }}
        QTreeView::branch:has-children:!has-siblings:closed,
        QTreeView::branch:closed:has-children:has-siblings {{
            border-image: none;
            image: url("{ra}");
        }}
        QTreeView::branch:open:has-children:!has-siblings,
        QTreeView::branch:open:has-children:has-siblings {{
            border-image: none;
            image: url("{da}");
        }}
    """


__all__ = [
    "apply_license_stylesheet",
    "apply_light_stylesheet",
    "package_resources_dir",
    "tree_branch_expander_stylesheet",
]
