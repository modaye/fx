"""批量 Word 生成的行渲染器与批量循环：只驱动假模板引擎，不拉起 docxtpl。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from docx.opc.exceptions import PackageNotFoundError

from fx.features.batch_generation.infrastructure.batch_docx.paths import workspace_cache_dir
from fx.features.batch_generation.infrastructure.batch_docx.renderer import BatchDocxRowRenderer
from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService
from fx.core.vfs.service import ROOT_NODE_ID, VirtualFsService

_TEMPLATE_CELL = "t.docx"


def _fake_engine(content: bytes = b"rendered") -> MagicMock:
    engine = MagicMock()
    engine.extract_variables.return_value = ["名称"]

    def _render(
        tpl_path: Path,
        ctx: dict,
        local_out: Path,
        image_fields: object = None,
        **kwargs: object,
    ) -> None:
        del tpl_path, ctx, image_fields, kwargs
        local_out.write_bytes(content)

    engine.render_document.side_effect = _render
    return engine


def _fake_registry(engine: MagicMock) -> MagicMock:
    """把假引擎包装成一个只解析到该引擎的注册表。"""
    registry = MagicMock()
    registry.resolve.return_value = engine
    return registry


def _renderer(engine: MagicMock, workspace_root: Path) -> BatchDocxRowRenderer:
    return BatchDocxRowRenderer(
        _fake_registry(engine),
        workspace_root.resolve(),
        workspace_cache_dir(workspace_root),
    )


def _render_row(
    renderer: BatchDocxRowRenderer,
    vfs: VirtualFsService,
    *,
    parent_id: str,
    cell: str,
    row_index: int,
    ephemeral: list[Path],
) -> tuple[object, list[Path]]:
    """渲染单行，并把「模板文件」单元格按给定文本喂给渲染器。"""
    df = pd.DataFrame([{_TEMPLATE_CELL: cell, "名称": f"值{row_index}"}])
    rendered = renderer.render(
        vfs,
        data_node_id=parent_id,
        data_parent_id=parent_id,
        row_index=row_index,
        row=df.iloc[0],
        columns=list(df.columns),
        template_column=_TEMPLATE_CELL,
        output_filename_column=None,
        ephemeral=ephemeral,
    )
    return rendered, ephemeral


@pytest.fixture
def renderer(workspace_root: Path) -> Iterator[BatchDocxRowRenderer]:
    row_renderer = _renderer(_fake_engine(), workspace_root)
    try:
        yield row_renderer
    finally:
        row_renderer.close()


def test_shared_template_materialized_once_and_survives_row_cleanup(
    renderer: BatchDocxRowRenderer,
    vfs: VirtualFsService,
) -> None:
    """同一模板整批只物化一次；副本改由批级持有，行结束删除不影响第二行。"""
    fold = vfs.create_folder(ROOT_NODE_ID, "proj_render")
    vfs.create_file(fold.id, _TEMPLATE_CELL, b"tpl-bytes")
    shared = renderer._shared_template_files  # noqa: SLF001

    rendered, used = _render_row(
        renderer,
        vfs,
        parent_id=fold.id,
        cell=_TEMPLATE_CELL,
        row_index=0,
        ephemeral=[],
    )
    assert rendered.content == b"rendered"
    assert rendered.context["名称"] == "值0"
    # 行级临时文件只剩渲染输出，主模板副本已移交批级列表。
    assert len(used) == 1
    assert used[0].name.startswith("fx-out-")
    assert len(shared) == 1
    assert shared[0] not in used

    for path in used:
        path.unlink(missing_ok=True)

    rendered2, used2 = _render_row(
        renderer,
        vfs,
        parent_id=fold.id,
        cell=_TEMPLATE_CELL,
        row_index=1,
        ephemeral=[],
    )
    assert rendered2.content == b"rendered"
    assert len(renderer._template_cache) == 1  # noqa: SLF001
    assert len(shared) == 1
    for path in used2:
        path.unlink(missing_ok=True)

    assert shared[0].is_file()
    renderer.close()
    assert not shared[0].exists()


def test_missing_template_raises_row_scoped_error(
    renderer: BatchDocxRowRenderer,
    vfs: VirtualFsService,
) -> None:
    """单元格指向不存在的模板时，异常文案带行号且不泄露 VFS 解析细节。"""
    fold = vfs.create_folder(ROOT_NODE_ID, "proj_miss")
    with pytest.raises(ValueError, match=r"^第 2 行：找不到或无法读取主模板。$") as exc:
        _render_row(
            renderer,
            vfs,
            parent_id=fold.id,
            cell="no_such_dir/nope.docx",
            row_index=1,
            ephemeral=[],
        )
    assert "node_id" not in str(exc.value)


def test_variable_probe_failure_reports_corrupt_template(workspace_root: Path) -> None:
    """占位符探测失败时报「无法解析占位符」，而不是笼统的生成失败。"""
    tpl = workspace_root / "broken.docx"
    tpl.write_bytes(b"not-a-zip")
    engine = _fake_engine()
    engine.extract_variables.side_effect = PackageNotFoundError("corrupt")
    renderer = _renderer(engine, workspace_root)
    try:
        with pytest.raises(ValueError, match="无法解析占位符（文件可能损坏或被截断）"):
            _render_row(
                renderer,
                MagicMock(),
                parent_id="unused",
                cell=str(tpl.resolve()),
                row_index=0,
                ephemeral=[],
            )
    finally:
        renderer.close()


@pytest.mark.parametrize(
    ("side_effect", "expected"),
    [
        (PackageNotFoundError("corrupt"), "无法打开（文件可能损坏或被截断）"),
        (RuntimeError("docxtpl 内部炸了"), "生成 Word 时出错，请检查模板与子文档。"),
    ],
)
def test_render_failure_maps_to_row_message(
    workspace_root: Path,
    side_effect: Exception,
    expected: str,
) -> None:
    """渲染阶段异常一律带行号；非预期异常收敛成 ``RuntimeError``。"""
    tpl = workspace_root / "ok.docx"
    tpl.write_bytes(b"x")
    engine = _fake_engine()
    engine.render_document.side_effect = side_effect
    renderer = _renderer(engine, workspace_root)
    try:
        with pytest.raises((ValueError, RuntimeError), match=expected):
            _render_row(
                renderer,
                MagicMock(),
                parent_id="unused",
                cell=str(tpl.resolve()),
                row_index=0,
                ephemeral=[],
            )
    finally:
        renderer.close()


def test_run_reuses_template_and_leaves_no_temp_files(
    vfs: VirtualFsService,
    workspace_root: Path,
) -> None:
    """批量循环落盘全部行，结束后缓存目录不再残留临时文件。"""
    fold = vfs.create_folder(ROOT_NODE_ID, "proj_run")
    out = vfs.create_folder(ROOT_NODE_ID, "out_run")
    vfs.create_file(fold.id, _TEMPLATE_CELL, b"tpl-bytes")
    data = vfs.create_file(fold.id, "d.csv", b"1")
    df = pd.DataFrame(
        [
            {_TEMPLATE_CELL: _TEMPLATE_CELL, "名称": "甲"},
            {_TEMPLATE_CELL: _TEMPLATE_CELL, "名称": "乙"},
        ]
    )
    svc = BatchDocxGenerationService(workspace_root)
    svc._registry = _fake_registry(_fake_engine())  # noqa: SLF001

    result = svc.run(
        vfs,
        data_node_id=data.id,
        df=df,
        row_indices=[0, 1],
        template_column=_TEMPLATE_CELL,
        output_filename_column=None,
        output_parent_id=out.id,
    )

    assert (result.success, result.failed, result.cancelled) == (2, 0, False)
    assert [status for _, status, _ in result.row_details] == ["成功", "成功"]
    landed = {c.id for c in vfs.list_children(out.id)}
    assert landed == set(result.created_node_ids)
    assert [p.name for p in workspace_cache_dir(workspace_root).iterdir()] == []
