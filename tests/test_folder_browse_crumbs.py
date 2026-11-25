"""文件夹浏览面包屑：控件样式、分隔符、点击跳转与重建清理。"""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from fx.ui.tabs.folder_browse_crumbs import FolderBreadcrumbs


def _widgets(crumbs: FolderBreadcrumbs) -> list[QWidget]:
    out: list[QWidget] = []
    for i in range(crumbs._layout.count()):  # noqa: SLF001
        w = crumbs._layout.itemAt(i).widget()  # noqa: SLF001
        if w is not None:
            out.append(w)
    return out


def test_scroll_area_configuration(qtbot) -> None:  # noqa: ANN001
    parent = QWidget()
    qtbot.addWidget(parent)
    crumbs = FolderBreadcrumbs(parent)

    assert crumbs.scroll.objectName() == "folderBrowseCrumbScroll"
    assert crumbs.scroll.widget() is crumbs.inner
    assert crumbs.scroll.minimumHeight() == 30
    assert crumbs.scroll.maximumHeight() == 30


def test_rebuild_creates_buttons_and_separators(qtbot) -> None:  # noqa: ANN001
    parent = QWidget()
    qtbot.addWidget(parent)
    crumbs = FolderBreadcrumbs(parent)

    crumbs.rebuild([("工作空间", "root"), ("线路", "a"), ("模板", "b")], on_navigate=lambda _nid: None)

    widgets = _widgets(crumbs)
    labels = [w for w in widgets if isinstance(w, QLabel)]
    buttons = [w for w in widgets if isinstance(w, QPushButton)]
    assert [w.text() for w in labels] == ["›", "›"]
    assert [w.text() for w in buttons] == ["工作空间", "线路", "模板"]
    assert all(w.objectName() == "folderBrowseCrumbBtn" and w.isFlat() for w in buttons)
    assert all(w.objectName() == "folderBrowseCrumbSep" and w.width() == 14 for w in labels)


def test_rebuild_wires_navigation(qtbot) -> None:  # noqa: ANN001
    parent = QWidget()
    qtbot.addWidget(parent)
    crumbs = FolderBreadcrumbs(parent)
    visited: list[str] = []

    crumbs.rebuild([("工作空间", "root"), ("线路", "a")], on_navigate=visited.append)
    buttons = [w for w in _widgets(crumbs) if isinstance(w, QPushButton)]
    buttons[1].click()

    assert visited == ["a"]


def test_rebuild_replaces_previous_buttons(qtbot) -> None:  # noqa: ANN001
    parent = QWidget()
    qtbot.addWidget(parent)
    crumbs = FolderBreadcrumbs(parent)

    crumbs.rebuild([("工作空间", "root"), ("线路", "a")], on_navigate=lambda _nid: None)
    crumbs.rebuild([("工作空间", "root")], on_navigate=lambda _nid: None)

    buttons = [w for w in _widgets(crumbs) if isinstance(w, QPushButton)]
    assert [w.text() for w in buttons] == ["工作空间"]
