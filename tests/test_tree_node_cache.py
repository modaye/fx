"""TreeNodeCache：子列表/行号/元数据缓存与目录隐藏过滤的行为约束。

用假 VFS 驱动，不需要 QApplication 与数据库，专注验证「加载一次、后续走缓存」
以及子项计数猜测不会退化为逐目录 ``list_children``。
"""

from __future__ import annotations

from datetime import datetime, timezone

from fx.domain.dtos import NodeDTO
from fx.domain.types import NodeKind
from fx.ui import tree_node_cache as cache_module
from fx.ui.tree_node_cache import TreeNodeCache, meta_from_node

_MOMENT = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


def _node(
    nid: str,
    parent_id: str | None,
    name: str,
    *,
    folder: bool = False,
    mime_type: str | None = None,
) -> NodeDTO:
    return NodeDTO(
        id=nid,
        parent_id=parent_id,
        name=name,
        kind=NodeKind.FOLDER if folder else NodeKind.FILE,
        order_index=0,
        storage_key=None,
        mime_type=mime_type,
        size_bytes=None,
        extra={},
        created_at=_MOMENT,
        updated_at=_MOMENT,
    )


class _FakeVfs:
    """只实现 TreeNodeCache 用到的那几个 VFS 读接口，并记录调用次数。"""

    def __init__(self, nodes: list[NodeDTO]) -> None:
        self.nodes = {n.id: n for n in nodes}
        self.list_calls = 0
        self.batch_calls = 0
        self.read_calls = 0

    def list_children_ordered(self, parent_id: str) -> list[NodeDTO]:
        self.list_calls += 1
        return [n for n in self.nodes.values() if n.parent_id == parent_id]

    def get(self, node_id: str) -> NodeDTO | None:
        return self.nodes.get(node_id)

    def folder_has_children(self, folder_id: str) -> bool:
        return any(n.parent_id == folder_id for n in self.nodes.values())

    def child_counts_for_parents(self, parent_ids: list[str]) -> dict[str, int]:
        self.batch_calls += 1
        return {pid: sum(1 for n in self.nodes.values() if n.parent_id == pid) for pid in parent_ids}

    def read_file_bytes(self, node_id: str) -> bytes:
        self.read_calls += 1
        return b"fake-workbook-bytes"


class _HideNamed:
    """极简隐藏策略替身：按名字过滤掉指定节点。"""

    def __init__(self, hidden_names: set[str], *, show_all: bool = False) -> None:
        self._hidden = hidden_names
        self.show_all = show_all

    def filter_nodes(self, nodes: list[NodeDTO], _vfs: object) -> list[NodeDTO]:
        if self.show_all:
            return nodes
        return [n for n in nodes if n.name not in self._hidden]


def _tree() -> _FakeVfs:
    return _FakeVfs(
        [
            _node("root", None, "root", folder=True),
            _node("docs", "root", "docs", folder=True),
            _node("a.txt", "docs", "a.txt"),
            _node("b.txt", "docs", "b.txt"),
            _node("book.xlsx", "root", "book.xlsx", folder=False),
        ]
    )


class TestChildrenCache:
    def test_children_of_loads_once(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        assert cache.children_of("docs") == ["a.txt", "b.txt"]
        before = vfs.list_calls
        assert cache.children_of("docs") == ["a.txt", "b.txt"]
        assert vfs.list_calls == before

    def test_row_of_child_matches_order_and_misses_return_none(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        assert cache.row_of_child("docs", "b.txt") == 1
        assert cache.row_of_child("root", "book.xlsx") == 1
        assert cache.row_of_child("docs", "ghost") is None

    def test_reload_children_replaces_ids_and_rows(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        cache.assign_children("docs", ["b.txt", "a.txt"])
        assert cache.row_of_child("docs", "b.txt") == 0
        assert cache.reload_children("docs") == ["a.txt", "b.txt"]
        assert cache.row_of_child("docs", "b.txt") == 1

    def test_visibility_filter_is_applied_on_load(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs, _HideNamed({"b.txt"}))  # type: ignore[arg-type]
        assert cache.children_of("docs") == ["a.txt"]
        assert cache.row_of_child("docs", "b.txt") is None
        assert cache.has_child_rows("docs") is True

    def test_update_visibility_reports_change(self) -> None:
        cache = TreeNodeCache(_tree())  # type: ignore[arg-type]
        policy = _HideNamed({"a.txt"})
        assert cache.update_visibility(policy) is True
        assert cache.update_visibility(policy) is False


class TestChildCountHint:
    def test_has_child_rows_uses_batch_counts_not_list_children(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        assert cache.children_of("root") == ["docs", "book.xlsx"]
        # 加载 docs/b 之外不应再逐个 list_children
        calls_after_root_load = vfs.list_calls
        assert cache.has_child_rows("docs") is True
        assert cache.has_child_rows("book.xlsx") is False
        assert vfs.list_calls == calls_after_root_load

    def test_hidden_policy_counts_visible_children(self) -> None:
        vfs = _FakeVfs(
            [
                _node("root", None, "root", folder=True),
                _node("docs", "root", "docs", folder=True),
                _node("secret", "docs", "secret", folder=True),
            ]
        )
        cache = TreeNodeCache(vfs, _HideNamed({"secret"}))  # type: ignore[arg-type]
        assert cache.children_of("root") == ["docs"]
        assert cache.has_child_rows("docs") is False


class TestMetadataCache:
    def test_metadata_hit_does_not_touch_vfs(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        cache.children_of("docs")
        meta = cache.metadata("a.txt")
        assert meta is not None
        assert meta.name == "a.txt"
        assert meta.parent_id == "docs"

    def test_metadata_for_unknown_id_is_none(self) -> None:
        cache = TreeNodeCache(_tree())  # type: ignore[arg-type]
        assert cache.metadata("ghost") is None

    def test_remember_metadata_drops_folder_count_hint(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        assert cache.has_child_rows("docs") is True
        assert cache.metadata("docs") is not None
        cache.remember_metadata(vfs.nodes["docs"])
        assert cache.has_child_rows("docs") is True

    def test_meta_from_node_copies_extra(self) -> None:
        node = _node("f", "root", "f.txt")
        node.extra["k"] = "v"  # type: ignore[index]
        meta = meta_from_node(node)
        assert meta.extra == {"k": "v"}
        assert meta.kind == NodeKind.FILE.value


class TestWorkbookSheets:
    def test_sheets_of_reads_once_and_caches(self, monkeypatch) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        calls: list[bytes] = []

        def counting_names(_node_arg, data: bytes) -> list[str]:
            calls.append(data)
            return ["Sheet1", "Sheet2"]

        monkeypatch.setattr(cache_module, "visible_sheet_names", counting_names)
        assert cache.sheets_of("book.xlsx") == ["Sheet1", "Sheet2"]
        assert cache.sheets_of("book.xlsx") == ["Sheet1", "Sheet2"]
        assert len(calls) == 1
        assert vfs.read_calls == 1

    def test_non_workbook_has_no_sheet_rows(self) -> None:
        cache = TreeNodeCache(_tree())  # type: ignore[arg-type]
        assert cache.sheets_of("a.txt") == []

    def test_parse_failure_degrades_to_empty_and_caches(self, monkeypatch) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]

        def boom(_node_arg, _data: bytes) -> list[str]:
            raise ValueError("corrupt")

        monkeypatch.setattr(cache_module, "visible_sheet_names", boom)
        assert cache.sheets_of("book.xlsx") == []
        assert cache.sheets_of("book.xlsx") == []
        assert vfs.read_calls == 1

    def test_drop_workbook_sheets_forces_reread(self, monkeypatch) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        monkeypatch.setattr(cache_module, "visible_sheet_names", lambda _n, _d: ["S1"])
        assert cache.sheets_of("book.xlsx") == ["S1"]
        cache.drop_workbook_sheets("book.xlsx")
        assert cache.sheets_of("book.xlsx") == ["S1"]
        assert vfs.read_calls == 2


class TestSubtreeInvalidation:
    def test_subtree_cached_ids_walks_cached_children(self) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        cache.children_of("root")
        cache.children_of("docs")
        assert cache.subtree_cached_ids("docs") == frozenset({"docs", "a.txt", "b.txt"})

    def test_drop_subtree_keys_invalidates_children_and_sheets(self, monkeypatch) -> None:
        vfs = _tree()
        cache = TreeNodeCache(vfs)  # type: ignore[arg-type]
        cache.children_of("root")
        cache.children_of("docs")
        monkeypatch.setattr(cache_module, "visible_sheet_names", lambda _n, _d: ["S1"])
        assert cache.sheets_of("book.xlsx") == ["S1"]
        list_calls = vfs.list_calls
        cache.drop_subtree_keys({"docs", "book.xlsx"})
        assert cache.peek_children("docs") is None
        assert cache.children_of("docs") == ["a.txt", "b.txt"]
        assert vfs.list_calls == list_calls + 1
        assert cache.sheets_of("book.xlsx") == ["S1"]
        assert vfs.read_calls == 2
        assert cache.peek_children("root") == ["docs", "book.xlsx"]

    def test_clear_forgets_everything(self) -> None:
        cache = TreeNodeCache(_tree())  # type: ignore[arg-type]
        cache.children_of("docs")
        cache.clear()
        assert cache.peek_children("docs") is None
        assert cache.metadata("a.txt") is not None  # 懒回源，仍可读


class TestUseVfs:
    def test_use_vfs_swaps_backend_and_drops_cache(self) -> None:
        old = _tree()
        cache = TreeNodeCache(old)  # type: ignore[arg-type]
        cache.children_of("docs")
        assert cache.peek_children("docs") is not None
        fresh = _FakeVfs([_node("root", None, "root", folder=True), _node("x.txt", "root", "x.txt")])
        cache.use_vfs(fresh)  # type: ignore[arg-type]
        assert cache.peek_children("docs") is None
        assert cache.children_of("root") == ["x.txt"]
