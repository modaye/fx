"""可扩展动作注册：按节点/MIME 优先级合并菜单项。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QMenu, QWidget

from fx.domain.dtos import NodeDTO
from fx.core.vfs.service import VirtualFsService
from fx.presentation.ports.host import HostShell


@dataclass(frozen=True, slots=True)
class ActionContext:
    """注入到 ActionProvider 的只读上下文。

    ``structure_lock`` 标明这次选择能不能改目录结构：

    - ``""``：普通节点，菜单与平时一致。
    - ``"projection"``：选中的是引用目录里的投影，不能改名、删除、移动或往里写入。
    - ``"reference"``：选中的是引用目录本身，可以改名或删除这个目录，不能往里面新建或导入。

    ``preferred_sheet_name``：右键点在 Excel 虚拟工作表行上时带上该表名，
    创建引用目录等动作应优先用这张表，而不是按命中数另挑一张。
    """

    vfs: VirtualFsService
    host: HostShell
    selected_nodes: Sequence[NodeDTO]
    structure_lock: str = ""
    preferred_sheet_name: str = ""


class ActionProvider(ABC):
    """
    插件式菜单提供者。

    ``priority`` 越大越靠前；``applies_to`` 为 True 时才会展示。
    """

    @property
    def priority(self) -> int:
        return 0

    @abstractmethod
    def applies_to(self, ctx: ActionContext) -> bool:
        """当前选中是否与 provider 相关。"""

    @abstractmethod
    def add_actions(self, menu: QMenu, ctx: ActionContext) -> None:
        """向给定 menu 追加 QAction。"""


class ActionRegistry:
    """聚合多个 provider 并按优先级排序。"""

    def __init__(self) -> None:
        self._providers: list[ActionProvider] = []

    def register(self, provider: ActionProvider) -> None:
        self._providers.append(provider)
        self._providers.sort(key=lambda p: p.priority, reverse=True)

    def populate_menu(self, menu: QMenu, ctx: ActionContext) -> None:
        added_any = False
        for prov in self._providers:
            if not prov.applies_to(ctx):
                continue
            if added_any:
                menu.addSeparator()
            prov.add_actions(menu, ctx)
            added_any = True

    def create_qaction(
        self,
        text: str,
        parent: QWidget,
        *,
        shortcut: str | None = None,
        triggered=None,
    ) -> QAction:
        act = QAction(text, parent)
        if shortcut:
            act.setShortcut(shortcut)
        if triggered is not None:
            act.triggered.connect(triggered)  # type: ignore[arg-type]
        return act
