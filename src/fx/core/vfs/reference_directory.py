"""引用目录用例：创建绑定、按列匹配、列出只读投影。"""

from __future__ import annotations

from dataclasses import dataclass, replace

from loguru import logger

from fx.domain.dtos import NodeDTO
from fx.domain.reference_directory import (
    FX_REFERENCE_DIR_KEY,
    TARGET_KIND_ANY,
    MatchExplanation,
    ReferenceDirSpec,
    column_name_bias,
    explain_child_matches,
    match_child_nodes,
    spec_from_extra,
    suggested_directory_name,
)
from fx.core.document.excel.service import SpreadsheetService
from fx.core.vfs.reference_live_table import cell_text, live_tables
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsError, VirtualFsService


@dataclass(frozen=True, slots=True)
class FolderOption:
    """某一列在某个文件夹上的匹配结果，供创建对话框直接选用。"""

    folder_id: str
    label: str
    distance: int
    match_count: int
    sample_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ColumnOption:
    """一列对全部可选文件夹的匹配，文件夹已按命中数和远近排好。"""

    name: str
    folders: tuple[FolderOption, ...]

    @property
    def best_folder(self) -> FolderOption | None:
        return self.folders[0] if self.folders else None


@dataclass(frozen=True, slots=True)
class SheetOption:
    """一张工作表里可用来匹配的列。"""

    name: str
    columns: tuple[ColumnOption, ...]
    recommended_column: str


@dataclass(frozen=True, slots=True)
class ReferenceBindingPlan:
    """打开创建对话框时的自动选择：列、源文件夹和名称都已填好。"""

    sheets: tuple[SheetOption, ...]
    sheet_name: str
    column: str
    source_folder_id: str
    directory_name: str
    place_parent_id: str

    def sheet(self, name: str) -> SheetOption | None:
        for item in self.sheets:
            if item.name == name:
                return item
        return self.sheets[0] if self.sheets else None

    def column_option(self, sheet_name: str, column: str) -> ColumnOption | None:
        sheet = self.sheet(sheet_name)
        if sheet is None:
            return None
        for item in sheet.columns:
            if item.name == column:
                return item
        return sheet.columns[0] if sheet.columns else None

    def with_sheet(self, sheet: SheetOption) -> ReferenceBindingPlan:
        """换入某一张表的列。其它表保持原样，方便对话框按需再读表头。"""
        found = False
        sheets: list[SheetOption] = []
        for item in self.sheets:
            if item.name == sheet.name:
                sheets.append(sheet)
                found = True
            else:
                sheets.append(item)
        if not found:
            sheets.append(sheet)
        return replace(self, sheets=tuple(sheets))


class ReferenceDirectoryService:
    """协调虚拟目录与表格字节，不持有界面状态。"""

    def __init__(self, vfs: VirtualFsService) -> None:
        self._vfs = vfs
        self._sheets = SpreadsheetService()

    def create(
        self,
        parent_id: str,
        name: str,
        spec: ReferenceDirSpec,
    ) -> NodeDTO:
        """在 ``parent_id`` 下新建引用目录并写入绑定。"""
        if spec.target_kind not in {TARGET_KIND_ANY, "file", "folder"}:
            raise VirtualFsError("匹配范围无效")
        if not spec.column.strip():
            raise VirtualFsError("请选择用来匹配的列")
        table = self._vfs.get(spec.table_node_id)
        if table is None or not table.is_file:
            raise VirtualFsError("数据表不存在")
        source = self._vfs.get(spec.source_folder_id)
        if source is None or not source.is_folder:
            raise VirtualFsError("源文件夹不存在")
        if spec_from_extra(source.extra) is not None:
            raise VirtualFsError("不能把另一个引用目录当作匹配来源")
        folder = self._vfs.create_folder(parent_id, name)
        return self._vfs.merge_node_extra(folder.id, {FX_REFERENCE_DIR_KEY: spec.as_dict()})

    def plan_for(
        self,
        table: NodeDTO,
        data: bytes,
        *,
        place_parent_id: str,
        preferred_sheet_name: str = "",
    ) -> ReferenceBindingPlan:
        """
        列出可选列和源文件夹，供用户自己选定。

        只读当前工作表的表头，其它表等用户点开再读。不把每一列拿到每个文件夹里比对。
        默认列优先用看起来像姓名或文件名的表头；默认源文件夹是离数据表最近的目录。
        引用目录本身固定建在工作空间顶层，默认名称是「本次人员」。同级已有这个名字时加 `` (2)``。

        ``preferred_sheet_name`` 非空且存在时，默认工作表固定用它（右键点在该表、或当前打开的表）。
        打开中的表格快照优先于磁盘字节。
        """
        _ = place_parent_id
        parent_id = ROOT_NODE_ID
        preferred = preferred_sheet_name.strip()
        folders = self._placeholder_folders(table)
        default_folder_id = folders[0].folder_id
        sheet_names = self._sheets.get_sheet_names_from_bytes(data, name=table.name) or [table.name]
        selected_name = preferred if preferred in sheet_names else (sheet_names[0] if sheet_names else "")
        sheets: list[SheetOption] = []
        for sheet_name in sheet_names:
            if sheet_name != selected_name:
                sheets.append(SheetOption(sheet_name, (), ""))
                continue
            option = self._sheet_option(table, data, sheet_name, folders)
            if option is not None:
                sheets.append(option)
        selected = self._selected_sheet(sheets, preferred)
        if selected is None:
            return ReferenceBindingPlan(
                sheets=(),
                sheet_name="",
                column="",
                source_folder_id=default_folder_id,
                directory_name=self.available_directory_name(parent_id, ""),
                place_parent_id=parent_id,
            )
        return ReferenceBindingPlan(
            sheets=tuple(sheets),
            sheet_name=selected.name,
            column=selected.recommended_column,
            source_folder_id=default_folder_id,
            directory_name=self.available_directory_name(parent_id, selected.recommended_column),
            place_parent_id=parent_id,
        )

    def available_directory_name(self, parent_id: str, column: str) -> str:
        """默认「本次人员」，同级已占用时加 `` (2)``。``column`` 不参与起名。"""
        base = suggested_directory_name(column)
        if not self._vfs.child_name_exists(parent_id, base):
            return base
        for index in range(2, 100):
            candidate = f"{base} ({index})"
            if not self._vfs.child_name_exists(parent_id, candidate):
                return candidate
        return base

    def matches(self, spec: ReferenceDirSpec) -> list[NodeDTO]:
        """按绑定算出的直接匹配项，顺序与表格中非空单元格一致。"""
        source = self._vfs.get(spec.source_folder_id)
        if source is None or not source.is_folder:
            return []
        children = self._vfs.list_children_ordered(spec.source_folder_id)
        return match_child_nodes(self.column_values(spec), children, spec.target_kind)

    def check_binding(self, spec: ReferenceDirSpec) -> str:
        """
        核对当前这一列在指定源文件夹里的匹配。

        只查这一列、这一个文件夹，供创建对话框的「校验」按钮使用。
        不扫描其它列，避免用户自己选列之后又把界面卡住。
        """
        source = self._vfs.get(spec.source_folder_id)
        if source is None or not source.is_folder:
            return "校验失败：源文件夹不存在。"
        children = self._vfs.list_children_ordered(spec.source_folder_id)
        explanation: MatchExplanation = explain_child_matches(
            self.column_values(spec),
            children,
            spec.target_kind,
        )
        return explanation.summary(column=spec.column, folder_label=self.display_path(spec.source_folder_id))

    def listing(self, anchor_id: str, folder_id: str) -> list[NodeDTO]:
        """
        投影中某个文件夹要显示的直接子项。

        引用目录自身显示匹配结果；其下的文件夹显示真实子项。
        """
        anchor = self._vfs.get(anchor_id)
        spec = spec_from_extra(anchor.extra) if anchor is not None else None
        if spec is None:
            return []
        if folder_id == anchor_id:
            return self.matches(spec)
        node = self._vfs.get(folder_id)
        if node is None or not node.is_folder:
            return []
        return self._vfs.list_children_ordered(folder_id)

    def content_node_ids(self, folder_id: str) -> frozenset[str]:
        """
        一次内容操作要看到的节点。

        普通文件夹就是它的真实子树。引用目录没有真实子项，改成匹配到的文件，
        以及匹配到的文件夹的真实子树。
        """
        anchor = self._vfs.get(folder_id)
        spec = spec_from_extra(anchor.extra) if anchor is not None else None
        if spec is None:
            return self._vfs.subtree_node_ids(folder_id)
        ids: set[str] = set()
        for match in self.matches(spec):
            if match.is_folder:
                ids.update(self._vfs.subtree_node_ids(match.id))
            else:
                ids.add(match.id)
        return frozenset(ids)

    def operation_stop_id(self, folder_id: str) -> str:
        """判断「证件扫描结果」时走到哪一层停。引用目录停在源文件夹，避免把上面的目录算进来。"""
        anchor = self._vfs.get(folder_id)
        spec = spec_from_extra(anchor.extra) if anchor is not None else None
        if spec is None:
            return folder_id
        return spec.source_folder_id

    def column_values(self, spec: ReferenceDirSpec) -> list[str]:
        """打开中的表格优先；否则读已保存文件。读失败时按没有匹配处理。"""
        live = live_tables().values(spec.table_node_id, spec.sheet_name, spec.column)
        if live is not None:
            return list(live)
        return self._values_from_file(spec)

    def describe(self, spec: ReferenceDirSpec) -> str:
        """一行说明，用于引用目录的悬停提示。"""
        table = self._vfs.get(spec.table_node_id)
        source = self._vfs.get(spec.source_folder_id)
        table_name = table.name if table is not None else "（表格已删除）"
        source_name = source.name if source is not None else "（源文件夹已删除）"
        sheet = f" / {spec.sheet_name}" if spec.sheet_name else ""
        return (
            f"引用目录：按「{table_name}{sheet}」的列「{spec.column}」"
            f"匹配「{source_name}」（{spec.kind_label()}）。"
            "名单随表格变化。不能在这里移动、改名或删除；检查和导出会处理匹配到的原文件。"
        )

    def folder_choices(self) -> list[tuple[str, str]]:
        """可供选择的文件夹 ``(id, 路径标签)``，不含回收站和引用目录。"""
        recycle = self._vfs.find_recycle_bin_folder()
        recycle_id = recycle.id if recycle is not None else None
        labeled: list[tuple[str, str]] = [(ROOT_NODE_ID, "工作空间")]
        folders = [node for node in self._vfs.list_all_nodes() if node.is_folder and node.id != ROOT_NODE_ID]
        folders.sort(key=lambda node: self.display_path(node.id).casefold())
        for node in folders:
            if spec_from_extra(node.extra) is not None:
                continue
            if recycle_id is not None and (node.id == recycle_id or self._vfs.is_descendant(recycle_id, node.id)):
                continue
            labeled.append((node.id, self.display_path(node.id)))
        return labeled

    def display_path(self, node_id: str) -> str:
        """从工作空间根到该节点的名称路径。"""
        parts: list[str] = []
        cur: str | None = node_id
        guard = 0
        while cur and cur != ROOT_NODE_ID and guard < 256:
            node = self._vfs.get(cur)
            if node is None:
                break
            parts.append(node.name)
            cur = node.parent_id
            guard += 1
        parts.reverse()
        return " / ".join(parts) if parts else "工作空间"

    def sheet_option(self, table: NodeDTO, data: bytes, sheet_name: str) -> SheetOption | None:
        """读取一张表的列名。对话框切换工作表时再用，避免打开时读完全部表。"""
        return self._sheet_option(table, data, sheet_name, self._placeholder_folders(table))

    def _placeholder_folders(self, table: NodeDTO) -> tuple[FolderOption, ...]:
        """源文件夹列表。这里不算命中数，只按离数据表的远近排序。"""
        choices = self.folder_choices()
        if not choices:
            choices = [(ROOT_NODE_ID, "工作空间")]
        distances = self._folder_distances(table, [folder_id for folder_id, _label in choices])
        ordered = sorted(choices, key=lambda item: (distances[item[0]], item[1].casefold()))
        return tuple(
            FolderOption(
                folder_id=folder_id,
                label=label,
                distance=distances[folder_id],
                match_count=0,
                sample_names=(),
            )
            for folder_id, label in ordered
        )

    def _sheet_option(
        self,
        table: NodeDTO,
        data: bytes,
        sheet_name: str,
        folders: tuple[FolderOption, ...],
    ) -> SheetOption | None:
        columns = self._column_names(table, data, sheet_name)
        if not columns:
            return None
        return SheetOption(
            sheet_name,
            tuple(ColumnOption(name, folders) for name in columns),
            self._recommended_column(columns),
        )

    def _column_names(self, table: NodeDTO, data: bytes, sheet_name: str) -> list[str]:
        """打开中的表头优先；否则只读已保存文件的表头。"""
        live = live_tables().sheet_column_names(table.id, sheet_name)
        if live is not None:
            return [name for name in live if name.strip()]
        try:
            return self._sheets.column_names_from_bytes(data, name=table.name, sheet_name=sheet_name)
        except Exception as exc:  # noqa: BLE001
            logger.warning("引用目录读取表头失败 sheet={} : {}", sheet_name, exc)
            return []

    @staticmethod
    def _recommended_column(columns: list[str]) -> str:
        """没有扫描命中数时，优先看起来像姓名或文件名的列，否则用最左边一列。"""
        best = columns[0]
        best_rank = (column_name_bias(best), 0)
        for index, name in enumerate(columns):
            rank = (column_name_bias(name), -index)
            if rank > best_rank:
                best = name
                best_rank = rank
        return best

    @staticmethod
    def _selected_sheet(sheets: list[SheetOption], preferred: str) -> SheetOption | None:
        """指定了工作表且已经读出列时用它，否则用第一张有列的表。"""
        if preferred:
            for sheet in sheets:
                if sheet.name == preferred and sheet.columns:
                    return sheet
        for sheet in sheets:
            if sheet.columns:
                return sheet
        return sheets[0] if sheets else None

    def _values_from_file(self, spec: ReferenceDirSpec) -> list[str]:
        node = self._vfs.get(spec.table_node_id)
        if node is None or not node.is_file:
            return []
        try:
            data = self._vfs.read_file_bytes(spec.table_node_id)
            frame = self._sheets.load_sheet_from_bytes(
                data,
                name=node.name,
                sheet_name=spec.sheet_name or None,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("引用目录读取表格失败 node={} : {}", spec.table_node_id, exc)
            return []
        if spec.column not in [str(column) for column in frame.columns]:
            return []
        return [text for value in frame[spec.column].tolist() if (text := cell_text(value))]

    def _folder_distances(self, table: NodeDTO, folder_ids: list[str]) -> dict[str, int]:
        """0 是表所在文件夹，1 是它的直接子文件夹，2 是表的上级，其余更远。"""
        table_parent = table.parent_id or ROOT_NODE_ID
        parents = {node.id: node.parent_id for node in self._vfs.list_all_nodes()}
        ancestors: set[str] = set()
        cur: str | None = table_parent
        guard = 0
        while cur and cur != ROOT_NODE_ID and guard < 64:
            ancestors.add(cur)
            cur = parents.get(cur)
            guard += 1
        distances: dict[str, int] = {}
        for folder_id in folder_ids:
            if folder_id == table_parent:
                distances[folder_id] = 0
            elif parents.get(folder_id) == table_parent:
                distances[folder_id] = 1
            elif folder_id in ancestors:
                distances[folder_id] = 2
            else:
                distances[folder_id] = 3
        return distances


__all__ = [
    "ColumnOption",
    "FolderOption",
    "ReferenceBindingPlan",
    "ReferenceDirectoryService",
    "SheetOption",
]
