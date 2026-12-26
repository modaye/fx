"""CAD 保存前的乐观并发检查。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.features.cad.application.api import cad_bytes_digest
from fx.features.cad.presentation.dwg_preview_tab import DwgPreviewTab, cad_save_conflicts


def test_cad_save_conflicts_detects_changed_bytes() -> None:
    digest = cad_bytes_digest(b"old-dwg")
    assert cad_save_conflicts(b"old-dwg", digest) is False
    assert cad_save_conflicts(b"new-dwg", digest) is True
    assert cad_save_conflicts(b"new-dwg", "") is False


def test_cad_save_refuses_to_overwrite_newer_bytes(
    vfs: VirtualFsService,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """打开后节点被别处改过时，保存不得覆盖新内容。"""
    node = vfs.create_file(ROOT_NODE_ID, "plan.dwg", b"opened-bytes")
    host = MagicMock()
    host.signals = MagicMock()
    monkeypatch.setattr(DwgPreviewTab, "_begin_load", lambda self: None)
    tab = DwgPreviewTab(node.id, vfs, host)
    tab._source_digest = cad_bytes_digest(b"opened-bytes")
    document = MagicMock()
    canvas = MagicMock()
    canvas.document = document
    tab._canvas = canvas
    saved = tmp_path / "out.dwg"
    saved.write_bytes(b"edited-bytes")
    tab._loader.materialize = lambda *_args, **_kwargs: saved  # type: ignore[method-assign]
    monkeypatch.setattr(QMessageBox, "warning", lambda *args, **kwargs: QMessageBox.StandardButton.Ok)

    vfs.write_file_bytes(node.id, b"newer-bytes")
    assert tab.save_to_vfs() is False
    assert vfs.read_file_bytes(node.id) == b"newer-bytes"

    vfs.write_file_bytes(node.id, b"opened-bytes")
    tab._source_digest = cad_bytes_digest(b"opened-bytes")
    assert tab.save_to_vfs() is True
    assert vfs.read_file_bytes(node.id) == b"edited-bytes"
    tab.prepare_destroy()
    qapp.processEvents()
