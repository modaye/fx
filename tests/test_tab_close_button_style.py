"""页签关闭按钮：样式表要给出叉号图标，不能只剩一块色块。

此前 ``QTabBar::close-button`` 写了 ``image: none``，系统叉号被抹掉，
页签右侧只看到一个粉色方块。
"""

from __future__ import annotations

from fx.ui.theme import _stylesheet_from_package


def test_close_button_style_uses_packaged_icons() -> None:
    qss = _stylesheet_from_package("style.qss")

    assert "image: none" not in qss.split("QTabBar::close-button", 1)[1].split("}", 1)[0]
    assert "tab-close.svg" in qss
    assert "tab-close-hover.svg" in qss
    # 占位符必须全部换成真实路径。
    assert "@fx-tab-close" not in qss


def test_close_button_icon_files_exist() -> None:
    from fx.ui.theme import package_resources_dir

    icons = package_resources_dir() / "icons"
    assert (icons / "tab-close.svg").is_file()
    assert (icons / "tab-close-hover.svg").is_file()
