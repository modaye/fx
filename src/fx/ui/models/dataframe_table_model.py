"""基于 pandas DataFrame 的可编辑表格模型（自 py-tplx ``SpreadsheetModel`` 迁移）。"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt
from PySide6.QtGui import QColor

from fx.services.validity_row_highlight import (
    ValidityHighlightSettings,
    ValidityRowTier,
    compute_row_validity_tiers,
)
from fx.ui.user_preferences import (
    read_validity_column_substring,
    read_validity_expired_bg_color,
    read_validity_highlight_enabled,
    read_validity_urgent_bg_color,
    read_validity_urgent_within_days,
    read_validity_warn_bg_color,
    read_validity_warn_within_days,
)


_ZEBRA_BACKGROUND = QColor("#FAFAFA")
_STALE_FORMULA_BACKGROUND = QColor("#FFF4CC")


def _sparse_formula_grid(
    formula_grid: list[list[str | None]] | None,
    nrows: int,
    ncols: int,
) -> dict[tuple[int, int], str]:
    """只留下有公式文本的坐标。未提供网格，或形状对不上时，返回空映射。"""
    if formula_grid is None or len(formula_grid) != nrows:
        return {}
    found: dict[tuple[int, int], str] = {}
    for row_index, row in enumerate(formula_grid):
        if len(row) != ncols:
            return {}
        for col_index, cell in enumerate(row):
            if cell:
                found[(row_index, col_index)] = str(cell)
    return found


class DataFrameTableModel(QAbstractTableModel):
    """
    表格视图的数据源：支持按列编辑权限、行勾选状态与脏标记。

    用于内置数据表 Tab（CSV / Parquet / JSON / Excel 等）的展示与就地编辑。
    若 ``read_only=True``，则禁止编辑且不产生脏数据。
    """

    def __init__(
        self,
        df: pd.DataFrame | None = None,
        *,
        editable_columns: set[str] | None = None,
        read_only: bool = False,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._read_only = read_only
        self._df = df if df is not None else pd.DataFrame()
        # 只记录真正含公式的格子。预览加载不带公式，不再按行×列铺一张空表。
        self._formula: dict[tuple[int, int], str] = {}
        self._editable_columns = editable_columns or set()
        self._dirty = False
        self._dirty_cells: set[tuple[int, int]] = set()
        self._stale_formula_cells: set[tuple[int, int]] = set()
        self._checked_rows: set[int] = set()
        self._row_expiry_bg: list[QColor | None] = []

    def refresh_validity_row_backgrounds(self) -> None:
        """在全局「有效期行底色」设置变更后重新计算并刷新背景。"""
        self._recompute_validity_row_backgrounds()
        if self.rowCount() > 0 and self.columnCount() > 0:
            tl = self.index(0, 0)
            br = self.index(self.rowCount() - 1, self.columnCount() - 1)
            self.dataChanged.emit(tl, br, [Qt.ItemDataRole.BackgroundRole])

    def _recompute_validity_row_backgrounds(self) -> None:
        n = len(self._df)
        if n == 0:
            self._row_expiry_bg = []
            return
        if not read_validity_highlight_enabled():
            self._row_expiry_bg = [None] * n
            return
        settings = ValidityHighlightSettings(
            enabled=True,
            column_substring=read_validity_column_substring(),
            urgent_within_days=read_validity_urgent_within_days(),
            warn_within_days=read_validity_warn_within_days(),
        )
        tiers = compute_row_validity_tiers(self._df, settings)
        c_exp = read_validity_expired_bg_color()
        c_urg = read_validity_urgent_bg_color()
        c_war = read_validity_warn_bg_color()
        brushes: list[QColor | None] = []
        for t in tiers:
            if t == ValidityRowTier.EXPIRED:
                brushes.append(c_exp)
            elif t == ValidityRowTier.URGENT:
                brushes.append(c_urg)
            elif t == ValidityRowTier.WARN:
                brushes.append(c_war)
            else:
                brushes.append(None)
        self._row_expiry_bg = brushes

    @property
    def dataframe(self) -> pd.DataFrame:
        """当前绑定的数据帧（与模型生命周期相同步，就地修改时请触发 ``dataChanged``）。"""
        return self._df

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def set_dirty(self, val: bool) -> None:
        self._dirty = val
        if not val:
            self._dirty_cells.clear()

    def set_dataframe(
        self,
        df: pd.DataFrame,
        *,
        formula_grid: list[list[str | None]] | None = None,
        preserve_checked_rows: Iterable[int] | None = None,
    ) -> None:
        """
        设置表格数据。Excel 场景下 ``formula_grid`` 与 ``DataFrame`` 形状一致；
        非空项表示该格为公式（编辑时展示 ``=...``，展示仍优先显示 ``DataFrame`` 中的缓存值，直至重算）。

        ``preserve_checked_rows`` 给出仍应保持勾选的行号。未传入时清空勾选。
        超出新表范围的行号会被丢掉。
        """
        self.beginResetModel()
        self._df = df
        nrows, ncols = len(df), len(df.columns)
        self._formula = _sparse_formula_grid(formula_grid, nrows, ncols)
        self._dirty = False
        self._dirty_cells.clear()
        self._stale_formula_cells.clear()
        if preserve_checked_rows is None:
            self._checked_rows = set()
        else:
            self._checked_rows = {int(row) for row in preserve_checked_rows if 0 <= int(row) < nrows}
        self._recompute_validity_row_backgrounds()
        self.endResetModel()

    @property
    def formula_grid(self) -> list[list[str | None]]:
        """与 ``dataframe`` 同形状的公式网格；非 ``None`` 表示该单元格为公式字符串。"""
        rows, cols = len(self._df), len(self._df.columns)
        grid: list[list[str | None]] = [[None for _ in range(cols)] for _ in range(rows)]
        for (row, col), text in self._formula.items():
            if 0 <= row < rows and 0 <= col < cols:
                grid[row][col] = text
        return grid

    def dirty_cells(self) -> list[tuple[int, int]]:
        """当前会话中被用户直接编辑过的单元格坐标（0-based 行列）。"""
        return sorted(self._dirty_cells)

    def dirty_cell_count(self) -> int:
        return len(self._dirty_cells)

    def stale_formula_count(self) -> int:
        return len(self._stale_formula_cells)

    def mark_all_formula_cells_stale(self) -> None:
        """
        将当前表中的全部公式格标为“结果可能过时”。

        用于 Excel 保存后保留旧缓存展示值，但提醒用户该结果尚未重算。
        """
        stale = set(self._formula)
        if stale == self._stale_formula_cells:
            return
        changed = stale | self._stale_formula_cells
        self._stale_formula_cells = stale
        self._emit_cells_changed(
            changed,
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
        )

    def clear_stale_formula_flags(self) -> None:
        """清除全部公式过时标记（例如 Excel 重算后重新加载）。"""
        if not self._stale_formula_cells:
            return
        changed = set(self._stale_formula_cells)
        self._stale_formula_cells.clear()
        self._emit_cells_changed(
            changed,
            [Qt.ItemDataRole.BackgroundRole, Qt.ItemDataRole.ToolTipRole],
        )

    def _emit_cells_changed(self, cells: Iterable[tuple[int, int]], roles: list[int]) -> None:
        for row, col in cells:
            if 0 <= row < self.rowCount() and 0 <= col < self.columnCount():
                idx = self.index(row, col)
                self.dataChanged.emit(idx, idx, roles)

    def set_editable_columns(self, cols: set[str]) -> None:
        self._editable_columns = cols

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        del parent
        return len(self._df)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        del parent
        return len(self._df.columns)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:  # noqa: N802
        if not index.isValid():
            return None
        row, col = index.row(), index.column()
        if role == Qt.ItemDataRole.EditRole:
            f_text = self._formula.get((row, col))
            if f_text:
                return str(f_text)

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            # ``iat`` 只取一个标量。可见区域才会进来，不扫描整表。
            value = self._df.iat[row, col]
            if isinstance(value, str):
                return value
            try:
                if pd.isna(value):
                    return ""
            except (TypeError, ValueError):
                pass
            if value is None:
                return ""
            if isinstance(value, float) and math.isnan(value):
                return ""
            return str(value)

        if role == Qt.ItemDataRole.ToolTipRole:
            tips: list[str] = []
            f_text = self._formula.get((row, col))
            if f_text:
                tips.append(f"公式: {f_text}")
            if (row, col) in self._stale_formula_cells:
                tips.append("当前显示为上次缓存结果，公式结果可能已过时；请使用“用 Excel 重算公式”刷新。")
            if tips:
                return "\n".join(tips)
            return None

        if role == Qt.ItemDataRole.BackgroundRole:
            exp: QColor | None = None
            if row < len(self._row_expiry_bg):
                exp = self._row_expiry_bg[row]
            if exp is not None:
                return exp
            if (row, col) in self._stale_formula_cells:
                return _STALE_FORMULA_BACKGROUND
            if row % 2 == 1:
                return _ZEBRA_BACKGROUND
            return None

        return None

    def setData(  # noqa: N802
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if self._read_only:
            return False
        if not index.isValid() or role != Qt.ItemDataRole.EditRole:
            return False
        row, col = index.row(), index.column()
        col_name = self._df.columns[col]

        if col_name not in self._editable_columns and self._editable_columns:
            return False

        text = (str(value).strip() if value is not None else "")
        pos = (row, col)
        had_formula_before = (row, col) in self._formula

        if text.startswith("="):
            self._formula[pos] = text
            cur = self._df.iloc[row, col]
            should_fill_display = False
            if not had_formula_before:
                should_fill_display = True
            try:
                should_fill_display = should_fill_display or bool(pd.isna(cur))
            except (TypeError, ValueError):
                pass
            if cur is None or str(cur).strip() == "" or str(cur).strip().startswith("="):
                should_fill_display = True
            if should_fill_display:
                self._df.iloc[row, col] = text
            self._dirty = True
            self._dirty_cells.add(pos)
            self._stale_formula_cells.add(pos)
            self.dataChanged.emit(
                index,
                index,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.EditRole,
                    Qt.ItemDataRole.BackgroundRole,
                    Qt.ItemDataRole.ToolTipRole,
                ],
            )
            return True

        self._formula.pop(pos, None)
        self._stale_formula_cells.discard(pos)
        old_dtype = self._df[col_name].dtype
        coerced: Any = text
        try:
            if "int" in str(old_dtype):
                coerced = int(text) if text != "" else 0
            elif "float" in str(old_dtype):
                coerced = float(text) if text != "" else 0.0
        except (ValueError, TypeError):
            coerced = text

        self._df.iloc[row, col] = coerced
        self._dirty = True
        self._dirty_cells.add(pos)
        self.dataChanged.emit(
            index,
            index,
            [
                Qt.ItemDataRole.DisplayRole,
                Qt.ItemDataRole.EditRole,
                Qt.ItemDataRole.BackgroundRole,
                Qt.ItemDataRole.ToolTipRole,
            ],
        )
        return True

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:  # noqa: N802
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
            return base
        if self._read_only:
            return base
        col_name = self._df.columns[index.column()]
        if not self._editable_columns or col_name in self._editable_columns:
            base |= Qt.ItemFlag.ItemIsEditable
        return base

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal:
            if role == Qt.ItemDataRole.DisplayRole:
                return str(self._df.columns[section])
            return None

        if role == Qt.ItemDataRole.DisplayRole:
            return str(section + 1)
        if role == Qt.ItemDataRole.CheckStateRole:
            if section in self._checked_rows:
                return Qt.CheckState.Checked
            return Qt.CheckState.Unchecked
        return None

    def setHeaderData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if orientation == Qt.Orientation.Vertical and role == Qt.ItemDataRole.CheckStateRole:
            if value == Qt.CheckState.Checked:
                self._checked_rows.add(section)
            else:
                self._checked_rows.discard(section)
            self.headerDataChanged.emit(orientation, section, section)
            return True
        return super().setHeaderData(section, orientation, value, role)

    def set_all_checked(self, checked: bool) -> None:
        if checked:
            self._checked_rows = set(range(len(self._df)))
        else:
            self._checked_rows.clear()
        if self.rowCount() > 0:
            self.headerDataChanged.emit(
                Qt.Orientation.Vertical,
                0,
                self.rowCount() - 1,
            )

    def checked_rows(self) -> list[int]:
        return sorted(self._checked_rows)

    def checked_count(self) -> int:
        return len(self._checked_rows)

    def is_row_checked(self, row: int) -> bool:
        return row in self._checked_rows

    def toggle_row_checked(self, row: int) -> None:
        if row in self._checked_rows:
            self._checked_rows.discard(row)
        else:
            self._checked_rows.add(row)
        self.headerDataChanged.emit(Qt.Orientation.Vertical, row, row)


__all__ = ["DataFrameTableModel"]
