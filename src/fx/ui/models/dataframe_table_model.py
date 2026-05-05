"""基于 pandas DataFrame 的可编辑表格模型（自 py-tplx ``SpreadsheetModel`` 迁移）。"""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt


class DataFrameTableModel(QAbstractTableModel):
    """
    表格视图的数据源：支持按列编辑权限、行勾选状态与脏标记。

    用于内置数据表 Tab（CSV / Parquet / JSON / Excel 等）的展示与就地编辑。
    """

    def __init__(
        self,
        df: pd.DataFrame | None = None,
        *,
        editable_columns: set[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._df = df if df is not None else pd.DataFrame()
        r, c = len(self._df), len(self._df.columns)
        self._formula: list[list[str | None]] = [[None for _ in range(c)] for _ in range(r)]
        self._editable_columns = editable_columns or set()
        self._dirty = False
        self._checked_rows: set[int] = set(range(len(self._df)))

    @property
    def dataframe(self) -> pd.DataFrame:
        """当前绑定的数据帧（与模型生命周期相同步，就地修改时请触发 ``dataChanged``）。"""
        return self._df

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def set_dirty(self, val: bool) -> None:
        self._dirty = val

    def set_dataframe(
        self,
        df: pd.DataFrame,
        *,
        formula_grid: list[list[str | None]] | None = None,
    ) -> None:
        """
        设置表格数据。Excel 场景下 ``formula_grid`` 与 ``DataFrame`` 形状一致；
        非空项表示该格为公式（编辑时展示 ``=...``，展示仍优先显示 ``DataFrame`` 中的缓存值，直至重算）。
        """
        self.beginResetModel()
        self._df = df
        nrows, ncols = len(df), len(df.columns)
        if (
            formula_grid is not None
            and len(formula_grid) == nrows
            and all(len(row) == ncols for row in formula_grid)
        ):
            self._formula = deepcopy(formula_grid)
        else:
            self._formula = [[None for _ in range(ncols)] for _ in range(nrows)]
        self._dirty = False
        self._checked_rows = set(range(nrows))
        self.endResetModel()

    @property
    def formula_grid(self) -> list[list[str | None]]:
        """与 ``dataframe`` 同形状的公式网格；非 ``None`` 表示该单元格为公式字符串。"""
        return self._formula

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
            f_text = self._formula[row][col]
            if f_text:
                return str(f_text)
        value = self._df.iloc[row, col]

        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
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

        if role == Qt.ItemDataRole.BackgroundRole:
            if row % 2 == 1:
                from PySide6.QtGui import QColor

                return QColor("#FAFAFA")

        return None

    def setData(  # noqa: N802
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if not index.isValid() or role != Qt.ItemDataRole.EditRole:
            return False
        row, col = index.row(), index.column()
        col_name = self._df.columns[col]

        if col_name not in self._editable_columns and self._editable_columns:
            return False

        text = (str(value).strip() if value is not None else "")

        if text.startswith("="):
            self._formula[row][col] = text
            self._dirty = True
            self.dataChanged.emit(
                index,
                index,
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.EditRole,
                ],
            )
            return True

        self._formula[row][col] = None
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
        self.dataChanged.emit(
            index,
            index,
            [
                Qt.ItemDataRole.DisplayRole,
                Qt.ItemDataRole.EditRole,
            ],
        )
        return True

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:  # noqa: N802
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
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
