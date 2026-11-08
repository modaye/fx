"""外部 Word/Excel 仍打开时，保存后的内容要能读回来。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from fx.services.office_live_copy import (
    is_file_locked,
    load_external_edit_bytes,
    office_snapshot_is_complete,
    read_locked_office_document,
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
        "fx.services.office_live_copy.read_locked_office_document",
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
