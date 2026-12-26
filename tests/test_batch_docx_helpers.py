"""批量 Word 生成服务的命名、上下文与模板物化工具（不拉起 docxtpl）。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from unittest.mock import MagicMock

import pandas as pd
import pytest

from fx.domain.template_generation import DEFAULT_OUTPUT_NAME_RULE, OUTPUT_FILENAME_COLUMN
from fx.features.batch_generation.infrastructure.batch_docx.context import collect_subdoc_paths, row_context
from fx.features.batch_generation.infrastructure.batch_docx.output import (
    build_output_name,
    planned_output_collides_existing_file,
)
from fx.features.batch_generation.infrastructure.batch_docx.paths import materialize_template_path_outcome, workspace_cache_dir
from fx.features.batch_generation.infrastructure.batch_docx.service import BatchDocxGenerationService, user_facing_row_error
from fx.core.document.templates.base import RendererRegistry, TemplateFormat
from fx.core.vfs.service import ROOT_NODE_ID


def fake_render_bytes(content: bytes) -> MagicMock:
    """构造一个只把固定字节写进输出的假渲染器。"""
    renderer = MagicMock()
    renderer.template_format = TemplateFormat.WORD
    renderer.extract_variables.return_value = {"名称"}

    def _render(
        tpl_path: Path,
        ctx: dict,
        local_out: Path,
        image_fields: object = None,
        **kwargs: object,
    ) -> None:
        del tpl_path, ctx, image_fields, kwargs
        local_out.write_bytes(content)

    renderer.render_document.side_effect = _render
    return renderer


def _stub_registry(renderer: MagicMock) -> MagicMock:
    """构造一个「任意后缀都解析到同一渲染器」的注册表替身。"""
    registry = MagicMock(spec=RendererRegistry)
    registry.resolve.return_value = renderer
    return registry


def test_generation_skips_reload_when_workspace_bytes_match() -> None:
    from fx.features.batch_generation.presentation.generation_worker import resolve_generation_dataframe

    snapshot = pd.DataFrame({"a": ["旧"]})
    raw = b"same-bytes"
    digest = hashlib.sha256(raw).hexdigest()
    calls = {"n": 0}

    def load_fresh(data: bytes) -> pd.DataFrame:
        calls["n"] += 1
        return pd.DataFrame({"a": ["新"]})

    out = resolve_generation_dataframe(
        snapshot,
        source_sha256=digest,
        workspace_bytes=raw,
        row_indices=[0],
        load_fresh=load_fresh,
    )
    assert calls["n"] == 0
    assert out.iat[0, 0] == "旧"


def test_generation_reloads_when_workspace_bytes_change() -> None:
    from fx.features.batch_generation.presentation.generation_worker import resolve_generation_dataframe

    snapshot = pd.DataFrame({"a": ["旧"]})
    out = resolve_generation_dataframe(
        snapshot,
        source_sha256="stale",
        workspace_bytes=b"new-bytes",
        row_indices=[0],
        load_fresh=lambda data: pd.DataFrame({"a": ["新"]}),
    )
    assert out.iat[0, 0] == "新"


def test_generation_fails_when_workspace_bytes_cannot_be_read() -> None:
    from fx.features.batch_generation.presentation.generation_worker import (
        GenerationSourceError,
        resolve_generation_dataframe,
    )

    snapshot = pd.DataFrame({"a": ["旧"]})
    with pytest.raises(GenerationSourceError, match="无法读取"):
        resolve_generation_dataframe(
            snapshot,
            source_sha256="abc",
            workspace_bytes=None,
            row_indices=[0],
            load_fresh=lambda data: pd.DataFrame({"a": ["新"]}),
        )


def test_generation_fails_when_fresh_sheet_cannot_be_parsed() -> None:
    from fx.features.batch_generation.presentation.generation_worker import (
        GenerationSourceError,
        resolve_generation_dataframe,
    )

    snapshot = pd.DataFrame({"a": ["旧"]})

    def _boom(_data: bytes) -> pd.DataFrame:
        raise ValueError("bad sheet")

    with pytest.raises(GenerationSourceError, match="无法解析"):
        resolve_generation_dataframe(
            snapshot,
            source_sha256="stale",
            workspace_bytes=b"new-bytes",
            row_indices=[0],
            load_fresh=_boom,
        )


def test_generation_fails_when_fresh_sheet_drops_checked_row() -> None:
    from fx.features.batch_generation.presentation.generation_worker import (
        GenerationSourceError,
        resolve_generation_dataframe,
    )

    snapshot = pd.DataFrame({"a": ["旧", "仍在"]})
    with pytest.raises(GenerationSourceError, match="第 2 行"):
        resolve_generation_dataframe(
            snapshot,
            source_sha256="",
            workspace_bytes=b"new-bytes",
            row_indices=[1],
            load_fresh=lambda data: pd.DataFrame({"a": ["只剩一行"]}),
        )


def test_user_facing_row_error_strips_bottom_layer() -> None:
    exc = ValueError(
        "子文档列「附件」无法打开：文件损坏。底层错误: BadZipFile: corrupt",
    )
    assert user_facing_row_error(exc) == "子文档列「附件」无法打开：文件损坏。"


def test_user_facing_row_error_template_corrupt() -> None:
    exc = ValueError(
        "主模板无法打开；第 3 行；主模板磁盘路径=C:\\tmp\\a.docx。底层错误: BadZipFile: x",
    )
    assert "底层错误" not in user_facing_row_error(exc)
    assert "第 3 行" in user_facing_row_error(exc)


def test_workspace_cache_dir_under_workspace(workspace_root: Path) -> None:
    d = workspace_cache_dir(workspace_root)
    assert d.is_dir()
    assert d.resolve().is_relative_to(workspace_root.resolve())


def test_collect_subdoc_paths_respects_allowlist(
    vfs,
    workspace_root: Path,
) -> None:
    """仅当列名在 allowlist 中时才物化 .docx 路径，避免未使用列参与子文档探测。"""
    a = workspace_root / "sub_a.docx"
    b = workspace_root / "sub_b.docx"
    a.write_bytes(b"x")
    b.write_bytes(b"y")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj_sub")
    ephemeral: list[Path] = []
    ctx = {
        "栏A": str(a.resolve()),
        "栏B": str(b.resolve()),
    }
    skip = frozenset({"模板文件"})
    out_all = collect_subdoc_paths(
        ctx,
        vfs,
        parent.id,
        workspace_root,
        ephemeral,
        skip,
        subdoc_column_allowlist=None,
    )
    assert set(out_all.keys()) == {"栏A", "栏B"}
    out_one = collect_subdoc_paths(
        ctx,
        vfs,
        parent.id,
        workspace_root,
        ephemeral,
        skip,
        subdoc_column_allowlist=frozenset({"栏A"}),
    )
    assert set(out_one.keys()) == {"栏A"}


def test_row_context_nan_to_empty_string() -> None:
    s = pd.Series({"a": 1.0, "b": float("nan"), "c": "ok"})
    ctx = row_context(s)
    assert ctx["a"] == 1.0
    assert ctx["b"] == ""
    assert ctx["c"] == "ok"


def test_build_output_name_rule() -> None:
    row = {"n": "测试"}
    name = build_output_name(
        "{{行号}}_{{模板名}}_{{n}}",
        row,
        2,
        "tpl",
    )
    assert name.startswith("003_")
    assert "tpl" in name
    assert "测试" in name
    assert name.endswith(".docx")


def test_coerce_loaded_dataframe_to_strings() -> None:
    from fx.core.document.excel.text import coerce_loaded_dataframe_to_strings

    df = pd.DataFrame(
        {
            "a": [1, 2],
            "b": ["542201197605246001", "x"],
            "c": [True, False],
            "d": [1.5, float("nan")],
        }
    )
    out = coerce_loaded_dataframe_to_strings(df)
    assert str(out["a"].dtype) == "object"
    assert out.iat[0, 0] == "1"
    assert out.iat[0, 1] == "542201197605246001"
    assert out.iat[0, 2] == "TRUE"
    assert out.iat[1, 2] == "FALSE"
    assert out.iat[0, 3] == "1.5"
    assert out.iat[1, 3] == ""


def test_batch_run_interrupt_check_skips_remaining_rows(vfs, workspace_root: Path) -> None:
    """interrupt_check 在第二轮循环入口为真时只处理第一行并标记 cancelled。"""
    tpl = workspace_root / "tpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    df = pd.DataFrame(
        [
            {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "a.docx"},
            {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "b.docx"},
        ]
    )
    svc = BatchDocxGenerationService(workspace_root)
    svc._registry = _stub_registry(fake_render_bytes(b"doc"))  # noqa: SLF001

    calls = {"n": 0}

    def interrupt_check() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    result = svc.run(
        vfs,
        data_node_id=data.id,
        df=df,
        row_indices=[0, 1],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=parent.id,
        interrupt_check=interrupt_check,
    )
    assert result.cancelled is True
    assert result.success == 1
    assert len(result.created_node_ids) == 1
    assert calls["n"] == 2


@pytest.mark.parametrize(
    ("rel_save", "create_subfolder"),
    [
        ("", False),
        ("out/x.docx", True),
    ],
)
def test_planned_batch_collision_when_target_docx_exists(
    vfs,
    workspace_root: Path,
    rel_save: str,
    create_subfolder: bool,
) -> None:
    """目标解析路径上已存在同名 .docx 时预检为 True。"""
    tpl = workspace_root / "mytpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    row = {"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: rel_save}
    df = pd.DataFrame([row])
    out_parent = parent.id

    if create_subfolder:
        sub = vfs.create_folder(ROOT_NODE_ID, "out")
        conflict_name = "x.docx"
        vfs.create_file(sub.id, conflict_name, b"old")
    else:
        ctx0 = row_context(df.iloc[0])
        conflict_name = build_output_name(
            DEFAULT_OUTPUT_NAME_RULE,
            ctx0,
            0,
            "mytpl",
        )
        vfs.create_file(parent.id, conflict_name, b"old")

    assert planned_output_collides_existing_file(
        vfs,
        workspace_root,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=out_parent,
    )


def test_planned_batch_no_collision_when_target_missing(vfs, workspace_root: Path) -> None:
    tpl = workspace_root / "mytpl.docx"
    tpl.write_bytes(b"x")
    parent = vfs.create_folder(ROOT_NODE_ID, "proj2")
    data = vfs.create_file(parent.id, "data.csv", b"a")
    df = pd.DataFrame(
        [{"模板文件": str(tpl.resolve()), OUTPUT_FILENAME_COLUMN: "nested/y.docx"}]
    )
    assert not planned_output_collides_existing_file(
        vfs,
        workspace_root,
        data_node_id=data.id,
        df=df,
        row_indices=[0],
        template_column="模板文件",
        output_filename_column=OUTPUT_FILENAME_COLUMN,
        output_parent_id=parent.id,
    )


def test_materialize_template_prefers_workspace_tree_over_same_name_on_disk(
    vfs,
    workspace_root: Path,
) -> None:
    """工作区里已保存的模板优先于工作空间目录中的同名旧文件。"""
    (workspace_root / "t.docx").write_bytes(b"old-disk")
    fold = vfs.create_folder(ROOT_NODE_ID, "p")
    vfs.create_file(fold.id, "t.docx", b"new-vfs")
    data = vfs.create_file(fold.id, "d.csv", b"1")
    node = vfs.get(data.id)
    assert node is not None
    ephemeral: list[Path] = []
    out = materialize_template_path_outcome(
        vfs,
        node.parent_id or ROOT_NODE_ID,
        workspace_root,
        "t.docx",
        ephemeral,
    )
    assert out.path is not None
    assert out.path.read_bytes() == b"new-vfs"
    for path in ephemeral:
        path.unlink(missing_ok=True)


def test_materialize_template_outcome_walk_missing(vfs, workspace_root: Path) -> None:
    """VFS 路径无法解析时应给出结构化失败原因，而非笼统「未找到」。"""
    parent = vfs.create_folder(ROOT_NODE_ID, "data_proj")
    data = vfs.create_file(parent.id, "sheet.csv", b"a")
    node = vfs.get(data.id)
    assert node is not None
    data_parent_id = node.parent_id or ROOT_NODE_ID
    ephemeral: list[Path] = []
    out = materialize_template_path_outcome(
        vfs,
        data_parent_id,
        workspace_root,
        "no_such_folder/file.docx",
        ephemeral,
    )
    assert out.path is None
    assert "未在工作区目录树" in out.failure_reason
    assert out.vfs_node_id is None


def test_materialize_template_outcome_read_failure_contains_node_id(
    vfs,
    workspace_root: Path,
) -> None:
    """树中已定位节点但 read_file_bytes 失败时，失败信息须带 node_id 便于对照日志。"""
    from unittest.mock import patch

    from fx.core.vfs.service import VirtualFsError

    fold = vfs.create_folder(ROOT_NODE_ID, "p")
    tpl = vfs.create_file(fold.id, "t.docx", b"x")
    data = vfs.create_file(fold.id, "d.csv", b"1")
    node = vfs.get(data.id)
    assert node is not None
    data_parent_id = node.parent_id or ROOT_NODE_ID
    ephemeral: list[Path] = []
    with patch.object(vfs, "read_file_bytes", side_effect=VirtualFsError("blob 读取失败")):
        out = materialize_template_path_outcome(
            vfs,
            data_parent_id,
            workspace_root,
            "t.docx",
            ephemeral,
        )
    assert out.path is None
    assert tpl.id in out.failure_reason
    assert "node_id=" in out.failure_reason
    assert "读取内容失败" in out.failure_reason
