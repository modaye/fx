"""从目录树打开模板、连续两次外部保存后再生成，输出必须使用最后一次保存的内容。"""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
from docx import Document

from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService
from fx.presentation.adapters.qt_external_edit import ExternalEditService
from fx.presentation.adapters.qt_external_edit_watch import ExternalEditWatch
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService
from fx.core.workspace.catalog import open_workspace_vfs


def _docx_bytes(marker: str) -> bytes:
    """构造带固定标记和姓名占位符的主模板。"""
    buffer = io.BytesIO()
    document = Document()
    document.add_paragraph(marker)
    document.add_paragraph("{{姓名}}")
    document.save(buffer)
    return buffer.getvalue()


def _set_marker(path: Path, marker: str) -> None:
    """改写已打开临时副本的第一段，模拟用户在 Word 里改模板后保存。"""
    document = Document(str(path))
    document.paragraphs[0].text = marker
    document.save(str(path))


def _marker_of(data: bytes) -> str:
    """读出生成结果或模板正文的第一段。"""
    return Document(io.BytesIO(data)).paragraphs[0].text


def _generate(workspace_root: Path, data_node_id: str) -> str:
    """用新的工作区会话生成一行，返回输出文档的第一段。模拟生成线程另开会话。"""
    frame = pd.DataFrame([{"模板文件": "t.docx", "姓名": "张三", "保存文件名": "结果.docx"}])
    with open_workspace_vfs(workspace_root) as worker_vfs:
        data_node = worker_vfs.get(data_node_id)
        assert data_node is not None
        parent_id = data_node.parent_id or ROOT_NODE_ID
        result = BatchDocxGenerationService(workspace_root).run(
            worker_vfs,
            data_node_id=data_node_id,
            df=frame,
            row_indices=[0],
            template_column="模板文件",
            output_filename_column="保存文件名",
            output_parent_id=parent_id,
            conflict_strategy="overwrite",
        )
        assert result.failed == 0, result.errors
        assert result.created_node_ids
        output = worker_vfs.read_file_bytes(result.created_node_ids[0])
    return _marker_of(output)


def _sync_save(qtbot, watch: ExternalEditWatch, service: ExternalEditService) -> None:  # noqa: ANN001
    """跑一轮监听，直到这次保存写入工作区。"""
    with qtbot.waitSignal(service.committed, timeout=3000):
        watch._poll_once()  # noqa: SLF001


def test_second_external_edit_is_what_generation_uses(
    qtbot,  # noqa: ANN001
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """第一次保存后生成用第一次的模板；第二次保存后再生成必须换成第二次的正文。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "项目")
    template = vfs.create_file(folder.id, "t.docx", _docx_bytes("标记-原稿"))
    data = vfs.create_file(folder.id, "数据.csv", b"x")
    watch = ExternalEditWatch(start_polling=False)
    service = ExternalEditService(watch=watch)
    service.bind_writer(lambda node_id, payload: vfs.write_file_bytes(node_id, payload))

    def write_copy(_name: str, payload: bytes, *, prefix: str) -> Path:
        path = workspace_root / f"{prefix}tpl.docx"
        path.write_bytes(payload)
        return path

    try:
        opened = service.open_registered_copy(
            template.id,
            filename="t.docx",
            data=vfs.read_file_bytes(template.id),
            prefix="fx_docx_",
            write_copy=write_copy,
            launch=lambda _path: None,
        )
        assert _marker_of(opened.path.read_bytes()) == "标记-原稿"

        _set_marker(opened.path, "标记-第一次")
        _sync_save(qtbot, watch, service)
        assert _marker_of(vfs.read_file_bytes(template.id)) == "标记-第一次"
        assert _generate(workspace_root, data.id) == "标记-第一次"

        _set_marker(opened.path, "标记-第二次")
        _sync_save(qtbot, watch, service)
        assert _marker_of(vfs.read_file_bytes(template.id)) == "标记-第二次"
        assert _generate(workspace_root, data.id) == "标记-第二次"
    finally:
        service.shutdown()


def test_editing_same_name_on_disk_does_not_change_generation(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """树里已有模板时，再改工作空间目录中的同名文件，生成仍用树里的那一份。"""
    folder = vfs.create_folder(ROOT_NODE_ID, "项目")
    vfs.create_file(folder.id, "t.docx", _docx_bytes("标记-树内"))
    data = vfs.create_file(folder.id, "数据.csv", b"x")
    (workspace_root / "t.docx").write_bytes(_docx_bytes("标记-磁盘上的第二次修改"))

    assert _generate(workspace_root, data.id) == "标记-树内"
