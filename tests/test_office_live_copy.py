"""外部 Word/Excel 仍打开时，保存后的内容要能读回来。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from fx.core.external_edit.office_live_copy import (
    is_file_locked,
    is_open_in_external_app,
    load_external_edit_bytes,
    office_snapshot_is_complete,
    read_locked_office_document,
    snapshot_running_office_path_keys,
)


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
    return buffer.getvalue()


class _OpenDocument:
    def __init__(self, full_name: str, payload: bytes) -> None:
        self.FullName = full_name
        self._payload = payload

    def SaveCopyAs(self, filename: str) -> None:
        Path(filename).write_bytes(self._payload)


def test_direct_read_returns_complete_office_file(tmp_path: Path) -> None:
    payload = _zip_bytes()
    path = tmp_path / "fx_xlsx_open_book.xlsx"
    path.write_bytes(payload)
    assert load_external_edit_bytes(path) == payload


def test_incomplete_save_is_not_accepted(tmp_path: Path) -> None:
    path = tmp_path / "fx_docx_half.docx"
    path.write_bytes(b"")
    assert load_external_edit_bytes(path) is None
    path.write_bytes(b"not-a-zip")
    assert load_external_edit_bytes(path) is None
    assert office_snapshot_is_complete("说明.docx", _zip_bytes())


def test_load_uses_open_document_when_file_is_locked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _zip_bytes()
    path = tmp_path / "fx_docx_note.docx"
    path.write_bytes(b"locked-placeholder")

    def locked(self: Path) -> bytes:
        raise PermissionError(13, "文件正被占用", str(self))

    monkeypatch.setattr(Path, "read_bytes", locked)
    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy.read_locked_office_document",
        lambda _path, **_kwargs: payload,
    )
    assert load_external_edit_bytes(path) == payload


def test_save_copy_reads_the_matching_open_document(tmp_path: Path) -> None:
    payload = _zip_bytes()
    path = tmp_path / "fx_docx_note.docx"
    path.write_bytes(b"locked-placeholder")
    copied = read_locked_office_document(
        path,
        documents=[_OpenDocument(str(path.resolve()), payload)],  # type: ignore[list-item]
    )
    assert copied == payload


def test_locked_read_ignores_other_open_documents(tmp_path: Path) -> None:
    path = tmp_path / "fx_xlsx_open_book.xlsx"
    path.write_bytes(_zip_bytes())
    other = tmp_path / "other.xlsx"
    data = read_locked_office_document(
        path,
        documents=[_OpenDocument(str(other), b"nope")],  # type: ignore[list-item]
    )
    assert data is None


def test_missing_file_still_raises(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        load_external_edit_bytes(tmp_path / "fx_docx_missing.docx")


def test_sharing_violation_counts_as_locked() -> None:
    assert is_file_locked(PermissionError(13, "denied"))
    assert is_file_locked(OSError(13, "sharing", None, 32))
    assert not is_file_locked(FileNotFoundError(2, "missing"))


class _NamedDocument:
    """只提供 ``FullName``，用来模拟已经打开的工作簿。"""

    def __init__(self, full_name: str) -> None:
        self.FullName = full_name


def test_other_open_workbook_does_not_mark_this_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Excel 里开着别的工作簿时，不能把已经关掉的文件也算成未关闭。"""
    target = tmp_path / "fx_xlsx_open_closed.xlsx"
    other = tmp_path / "fx_xlsx_open_live.xlsx"
    target.write_bytes(b"closed")
    other.write_bytes(b"live")

    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy._documents_from_running_object_table",
        lambda path: [],
    )
    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy._documents_from_active_app",
        lambda prog_id, collection_name: [_NamedDocument(str(other.resolve()))],
    )

    assert is_open_in_external_app(target, settle_retries=0) is False
    assert is_open_in_external_app(other, settle_retries=0) is True


def test_snapshot_keeps_only_the_open_workbook_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一次枚举只收录真正打开的路径，未保存的 ``Book1`` 不能当成某个文件。"""
    open_book = tmp_path / "fx_xlsx_open_live.xlsx"
    closed_book = tmp_path / "fx_xlsx_open_idle.xlsx"
    open_book.write_bytes(b"live")
    closed_book.write_bytes(b"idle")

    monkeypatch.setattr("fx.core.external_edit.office_live_copy._rot_file_display_names", lambda: ["Book1"])
    monkeypatch.setattr(
        "fx.core.external_edit.office_live_copy._documents_from_active_app",
        lambda prog_id, collection_name: [_NamedDocument(str(open_book.resolve()))],
    )

    keys = snapshot_running_office_path_keys()
    assert is_open_in_external_app(open_book, settle_retries=0, running_keys=keys) is True
    assert is_open_in_external_app(closed_book, settle_retries=0, running_keys=keys) is False


def test_missing_file_is_not_reported_as_open(tmp_path: Path) -> None:
    """文件已经不在了，独占打开失败不能被当成「仍在 Excel 中打开」。"""
    missing = tmp_path / "fx_xlsx_open_missing.xlsx"
    assert is_open_in_external_app(missing, settle_retries=0, running_keys=set()) is False
