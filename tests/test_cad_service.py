"""CAD 服务层：能力诊断、VFS 到临时文件的适配与临时文件清理。"""

from __future__ import annotations

from pathlib import Path

import pytest

from fx.features.cad.infrastructure import (
    CAD_MIME_TYPES,
    CAD_SUFFIX_SET,
    CAD_SUFFIXES,
    CadDocumentLoader,
    diagnose,
    is_available,
)
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

# 真实图纸放在 cad-editor 的产物目录；缺失时跳过依赖真实字节的用例。
_REAL_DWG = Path(r"F:\ai20260401\cad-editor\artifacts\n63_roundtrip.dwg")


def test_suffix_and_mime_declarations() -> None:
    assert CAD_SUFFIXES == (".dwg", ".dxf")
    assert CAD_SUFFIX_SET == frozenset({".dwg", ".dxf"})
    assert "image/vnd.dwg" in CAD_MIME_TYPES


def test_diagnose_reports_availability_and_fonts() -> None:
    """装上 wheel 后应可用，且随包 SHX 字体齐全。"""
    result = diagnose()

    assert result.available is True, result.reason
    assert result.shx_font_count > 50, "wheel 内应带 86 个 SHX 工程字体"
    assert result.version


def test_is_available_matches_diagnose() -> None:
    assert is_available() is diagnose().available


def test_loader_materializes_node_bytes_to_temp_file(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """落盘后临时文件内容必须与节点字节一致，且后缀沿用原文件名。"""
    del workspace_root
    payload = b"AC1024-fake-dwg-payload"
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_proj")
    node = vfs.create_file(folder.id, "图纸.DWG", payload)

    loader = CadDocumentLoader(vfs)
    try:
        path = loader.materialize(node.id, "图纸.DWG")
        assert path.is_file()
        assert path.read_bytes() == payload
        assert path.suffix.lower() == ".dwg"
        # 同一节点重复调用复用同一临时文件，不重复落盘。
        assert loader.materialize(node.id, "图纸.DWG") == path
        assert loader.cached_node_ids == (node.id,)
    finally:
        loader.release_all()


def test_loader_release_removes_temp_file(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_proj2")
    node = vfs.create_file(folder.id, "a.dxf", b"dxf-bytes")

    loader = CadDocumentLoader(vfs)
    path = loader.materialize(node.id, "a.dxf")
    loader.release(node.id)

    assert not path.exists()
    assert loader.cached_node_ids == ()
    # 重复释放不应报错。
    loader.release(node.id)


def test_loader_falls_back_to_dwg_suffix_for_unknown_extension(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """未知后缀统一落成 .dwg，避免 cadcore 因扩展名无法识别而拒读。"""
    del workspace_root
    folder = vfs.create_folder(ROOT_NODE_ID, "cad_proj3")
    node = vfs.create_file(folder.id, "无名", b"x")

    loader = CadDocumentLoader(vfs)
    try:
        assert loader.materialize(node.id, "无名").suffix == ".dwg"
    finally:
        loader.release_all()


@pytest.mark.skipif(not _REAL_DWG.is_file(), reason="缺少真实 DWG 样例")
def test_real_dwg_opens_with_cadcore(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """真实图纸经 VFS → 临时文件 → cadcore 打开后应有实体。"""
    del workspace_root
    import cadcore

    folder = vfs.create_folder(ROOT_NODE_ID, "cad_real")
    node = vfs.create_file(folder.id, "sample.dwg", _REAL_DWG.read_bytes())

    loader = CadDocumentLoader(vfs)
    try:
        path = loader.materialize(node.id, "sample.dwg")
        document = cadcore.CadDocument.open(str(path))
        counts = document.entity_type_counts()
        assert sum(counts.values()) > 1000, "真实图纸应有上万实体"
    finally:
        loader.release_all()
