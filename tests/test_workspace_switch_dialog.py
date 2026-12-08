"""切换工作空间：按最近操作排序、按名称搜索，列表里不出现内部 id。"""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtWidgets import QApplication

from fx.domain.dtos import WorkspaceSummaryDTO
from fx.ui.dialogs.workspace_switch_dialog import WorkspaceSwitchDialog
from fx.ui.workspace_switch_list import WorkspaceSwitchList


def _item(
    name: str,
    workspace_id: str,
    *,
    opened: datetime | None,
    created: datetime | None = None,
) -> WorkspaceSummaryDTO:
    created_at = created or opened or datetime(2026, 1, 1, tzinfo=timezone.utc)
    return WorkspaceSummaryDTO(
        id=workspace_id,
        name=name,
        root_path=workspace_id,
        created_at=created_at,
        last_opened_at=opened,
    )


def test_filtered_orders_by_last_activity_and_ignores_id() -> None:
    older = _item("甲线", "id-old", opened=datetime(2026, 12, 1, tzinfo=timezone.utc))
    newer = _item("乙线", "id-new", opened=datetime(2026, 12, 8, tzinfo=timezone.utc))
    untouched = _item(
        "丙线",
        "id-created",
        opened=None,
        created=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    catalog = WorkspaceSwitchList([older, newer, untouched])

    assert [item.id for item in catalog.filtered("")] == ["id-created", "id-new", "id-old"]
    assert [item.id for item in catalog.filtered("乙")] == ["id-new"]
    assert catalog.filtered("id-new") == []
    assert "id-new" not in catalog.name_text(newer, current=True)
    assert catalog.name_text(newer, current=True) == "乙线 · 当前"
    assert "(" not in catalog.name_text(newer, current=False)


def test_dialog_hides_id_and_filters(qapp: QApplication) -> None:  # noqa: ARG001
    older = _item("河道", "uuid-aaa", opened=datetime(2026, 11, 1, tzinfo=timezone.utc))
    newer = _item("桥梁", "uuid-bbb", opened=datetime(2026, 12, 1, tzinfo=timezone.utc))
    dialog = WorkspaceSwitchDialog([older, newer], current_id="uuid-aaa")

    assert dialog.listed_ids() == ["uuid-bbb", "uuid-aaa"]
    visible = " ".join(dialog.listed_name_texts())
    assert "uuid-aaa" not in visible
    assert "uuid-bbb" not in visible
    assert "(" not in visible
    assert "河道 · 当前" in dialog.listed_name_texts()

    dialog.set_query("河")
    assert dialog.listed_ids() == ["uuid-aaa"]
    dialog.set_query("没有这个")
    assert dialog.listed_ids() == []
    assert dialog.selected_workspace_id() is None
