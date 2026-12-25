"""
应用级 Qt 样式：从包内加载 QSS，并修正 Windows 11 原生风格的选中装饰。

除了加载 ``style.qss`` / ``license.qss``，本模块还负责抑制 Qt 6 在 Windows 11 上
默认启用的 ``windows11`` 风格所绘制的「选中竖条」：该风格会在选中项左侧额外描一条
强调色竖条（Windows 资源管理器同款视觉），与浅色主题的圆角高亮底色叠加后显得突兀。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QListView,
    QProxyStyle,
    QStyle,
    QStyleOptionViewItem,
)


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


# 样式表里的占位符 → ``resources/icons`` 下的文件名。
# Qt 的 ``url()`` 不会按包路径解析，加载时换成绝对路径。
_ICON_TOKENS: dict[str, str] = {
    "@fx-checkbox-check": "checkbox-check.svg",
    "@fx-checkbox-dash": "checkbox-dash.svg",
    "@fx-tab-close-hover": "tab-close-hover.svg",
    "@fx-tab-close": "tab-close.svg",
}


def _bind_icon_tokens(qss: str) -> str:
    """把样式表里的图标占位符换成包内 SVG 绝对路径。

    自定义 ``QCheckBox::indicator`` 与 ``QTabBar::close-button`` 不再走系统绘制，
    勾、短横和关闭叉号都要由样式表的 ``image`` 提供。图标缺失时留空。
    先替换较长的 ``@fx-tab-close-hover``，避免被 ``@fx-tab-close`` 截断。
    """
    icons_dir = package_resources_dir() / "icons"
    for token, filename in _ICON_TOKENS.items():
        icon = icons_dir / filename
        target = icon.resolve().as_posix() if icon.is_file() else ""
        qss = qss.replace(token, target)
    return qss


def _stylesheet_from_package(*filenames: str) -> str:
    """按文件名拼接包内 QSS；``style.qss`` 会绑定复选框图标路径。"""
    res = package_resources_dir()
    parts: list[str] = []
    for name in filenames:
        text = _read_qss_if_exists(res / name)
        if name == "style.qss":
            text = _bind_icon_tokens(text)
        if text.strip():
            parts.append(text)
    return "\n".join(parts)


def apply_light_stylesheet(app: QApplication) -> None:
    """加载浅色 ``style.qss`` 与 ``license.qss``；文件缺失时静默跳过。"""
    combined = _stylesheet_from_package("style.qss", "license.qss")
    if combined:
        app.setStyleSheet(combined)


def apply_license_stylesheet(app: QApplication) -> None:
    """仅加载注册相关样式（用于尚未加载完整主题时）。"""
    combined = _stylesheet_from_package("style.qss", "license.qss")
    if combined:
        app.setStyleSheet(combined)


class SelectionAccentSuppressor(QProxyStyle):
    """
    抑制 Windows 11 风格在选中项左侧绘制的强调色竖条。

    Qt 6.7+ 在 Windows 11 上默认启用 ``windows11`` 风格（见 ``QWindows11Style``），
    它在选中状态下会用 ``option->palette.accent()`` 额外画一条竖条：

    - ``PE_PanelItemViewRow``：``QTreeView`` / ``QTableView`` 的整行面板；
    - ``CE_ItemViewItem``：``QListView`` 列表项内部。

    这条竖条与浅色主题的圆角高亮底色冲突，因此这里只在「已选中」状态下把传入
    选项的 ``Accent`` 角色改为全透明。相比直接跳过整个绘制原语，本做法保留了交替
    行底色、树分支装饰等其余绘制，副作用更小。

    注意：代理风格必须以当前风格为基类构造（``QProxyStyle(app.style())``），
    且应在设置 ``styleSheet`` 之前安装，否则会退化成默认风格、导致 QSS 失效。
    """

    @staticmethod
    def _with_transparent_accent(option: QStyleOptionViewItem) -> QStyleOptionViewItem:
        """返回 ``Accent`` 角色被置成全透明的选项副本。"""
        options = QStyleOptionViewItem(option)
        palette = QPalette(options.palette)
        palette.setColor(QPalette.ColorRole.Accent, QColor(0, 0, 0, 0))
        options.palette = palette
        return options

    @staticmethod
    def _is_selected(option) -> bool:
        """选中态才可能绘制强调色竖条。"""
        return option is not None and bool(option.state & QStyle.StateFlag.State_Selected)

    @classmethod
    def _row_panel_needs_suppression(cls, element, option) -> bool:
        """``drawPrimitive`` 路径：树 / 表的整行面板。"""
        return element == QStyle.PrimitiveElement.PE_PanelItemViewRow and cls._is_selected(option)

    @classmethod
    def _item_view_needs_suppression(cls, element, option, widget) -> bool:
        """``drawControl`` 路径：仅 ``QListView`` 的列表项会画强调色竖条。"""
        return (
            element == QStyle.ControlElement.CE_ItemViewItem
            and isinstance(widget, QListView)
            and cls._is_selected(option)
        )

    def drawPrimitive(self, element, option, painter, widget=None):  # noqa: N802
        if self._row_panel_needs_suppression(element, option):
            super().drawPrimitive(element, self._with_transparent_accent(option), painter, widget)
            return
        super().drawPrimitive(element, option, painter, widget)

    def drawControl(self, element, option, painter, widget=None):  # noqa: N802
        if self._item_view_needs_suppression(element, option, widget):
            super().drawControl(element, self._with_transparent_accent(option), painter, widget)
            return
        super().drawControl(element, option, painter, widget)

    def styleHint(self, hint, option=None, widget=None, returnData=None):  # noqa: N802
        """对话框按钮固定为 Windows 顺序：确认在左，取消在右。"""
        if hint == QStyle.StyleHint.SH_DialogButtonLayout:
            return QDialogButtonBox.ButtonLayout.WinLayout.value
        return super().styleHint(hint, option, widget, returnData)


def suppress_selection_accent(app: QApplication) -> None:
    """
    用 :class:`SelectionAccentSuppressor` 包装当前应用风格（幂等）。

    必须早于任何 ``setStyleSheet`` 调用，否则 ``QStyleSheetStyle`` 会包裹旧风格，
    代理不生效。重复调用时不会重复包装。
    """
    current = app.style()
    if isinstance(current, SelectionAccentSuppressor):
        return
    app.setStyle(SelectionAccentSuppressor(current))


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
    "SelectionAccentSuppressor",
    "apply_license_stylesheet",
    "apply_light_stylesheet",
    "package_resources_dir",
    "suppress_selection_accent",
    "tree_branch_expander_stylesheet",
]
