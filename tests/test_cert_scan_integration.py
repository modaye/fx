"""证件扫描的 fx 集成测试：子树遍历、跳过回收站、报告写回与任务结果。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.features.certificates.application.scan import collect_image_files_in_subtree, run_cert_scan
from fx.features.certificates.domain.scan_result import CertScanTaskResult, status_label
from fx.core.vfs.service import VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx_certscan.rules import RuleSet, Strategy, ValidityRule
from fx_certscan.types import CertStatus

TODAY = date(2026, 11, 7)


@pytest.fixture
def vfs_fixture(tmp_path: Path) -> Iterator[VirtualFsService]:
    root = tmp_path / "ws"
    (root / "data").mkdir(parents=True)
    init_catalog_db(root)
    engine = catalog_engine(root)
    session = Session(engine)
    try:
        yield VirtualFsService(session, StoragePort(root))
    finally:
        session.close()
        engine.dispose()


def fake_ocr_expired(image_bytes: bytes) -> list[dict]:
    return [
        {"box": [[0, 0], [400, 0], [400, 30], [0, 30]], "score": 0.95, "text": "某某证书"},
        {
            "box": [[0, 40], [400, 40], [400, 70], [0, 70]],
            "score": 0.96,
            "text": "有效期至：2025年12月31日",
        },
    ]


def fake_ocr_valid(image_bytes: bytes) -> list[dict]:
    return [
        {"box": [[0, 0], [400, 30], [0, 30]], "score": 0.9, "text": "有效期至：2030年12月31日"}
    ]


def fake_ocr_engineer(image_bytes: bytes) -> list[dict]:
    return [{"box": [[0, 0], [400, 30], [0, 30]], "score": 0.9, "text": "注册工程师证书"}]


def make_png(vfs: VirtualFsService, parent_id: str, name: str, payload: bytes = b"png") -> str:
    node = vfs.create_file(parent_id, name, payload)
    return node.id


def test_collect_skips_recycle_bin(vfs_fixture: VirtualFsService) -> None:
    """回收站子树内的图片不应被扫描。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    recycle = vfs.ensure_recycle_bin_folder()
    make_png(vfs, folder.id, "keep.png")
    make_png(vfs, recycle.id, "deleted.png")

    nodes = collect_image_files_in_subtree(vfs, folder.id)

    assert [n.name for n in nodes] == ["keep.png"]


def test_collect_only_images(vfs_fixture: VirtualFsService) -> None:
    """非图片文件被忽略，图片按名称排序。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "b.png")
    make_png(vfs, folder.id, "a.jpg")
    vfs.create_file(folder.id, "note.txt", b"x")

    nodes = collect_image_files_in_subtree(vfs, folder.id)

    assert [n.name for n in nodes] == ["a.jpg", "b.png"]


def test_run_cert_scan_counts_and_details(vfs_fixture: VirtualFsService) -> None:
    """扫描结果按状态分类计数，过期项进明细。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "过期.png")

    result = run_cert_scan(
        vfs,
        folder.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        display_path=lambda node_id: f"证件/{vfs.get(node_id).name}",  # type: ignore[union-attr]
    )

    assert result.total == 1
    assert result.processed == 1
    assert result.expired_count == 1
    assert len(result.row_details) == 1
    assert "证件/过期.png" in result.row_details[0][2]
    assert "有效期至" in result.row_details[0][2]


def test_run_cert_scan_writes_report_into_result_folder(vfs_fixture: VirtualFsService) -> None:
    """报告写在被扫描目录同级的「证件扫描结果」里，而不是散落在上一级。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")

    result = run_cert_scan(
        vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY
    )

    assert result.report_node_id
    report = vfs.get(result.report_node_id)
    assert report is not None
    assert report.name.endswith(".xlsx")
    result_folder = vfs.get(report.parent_id or "")
    assert result_folder is not None
    assert result_folder.name == "证件扫描结果"
    assert result_folder.parent_id == "root"
    assert folder.parent_id == "root"
    root_names = [node.name for node in vfs.list_children("root")]
    assert report.name not in root_names


def test_report_result_carries_parent_id_for_tree_refresh(vfs_fixture: VirtualFsService) -> None:
    """
    报告是扫描过程中新建的节点，结果必须带结果文件夹和它的父节点。

    否则 UI 无法增量刷新目录，用户就「在树里看不到报告」。
    """
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.report_container_id == "root"
    result_folder = vfs.get(result.report_parent_id)
    assert result_folder is not None
    assert result_folder.name == "证件扫描结果"
    names = [c.name for c in vfs.list_children(result.report_parent_id)]
    assert result.report_display_path.split("/")[-1] in names


def test_run_cert_scan_records_full_workspace_path_in_report(
    vfs_fixture: VirtualFsService,
) -> None:
    """
    报告里的路径必须是完整工作区路径。

    历史缺陷：path 只填了文件名，同名文件无法区分。
    """
    vfs = vfs_fixture
    top = vfs.ensure_folder("root", "证件测试")
    mid = vfs.ensure_folder(top.id, "2024年度")
    make_png(vfs, mid.id, "过期.png")

    def display(node_id: str) -> str:
        node = vfs.get(node_id)
        return f"证件测试/2024年度/{node.name}" if node else node_id

    result = run_cert_scan(
        vfs,
        top.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        display_path=display,
    )

    from io import BytesIO

    from openpyxl import load_workbook

    data = vfs.read_file_bytes(result.report_node_id)
    workbook = load_workbook(BytesIO(data))
    sheet = workbook["有效期扫描"]
    path_value = sheet["B2"].value
    workbook.close()

    assert path_value == "证件测试/2024年度/过期.png"
    assert path_value != "过期.png"


def test_detail_rows_carry_node_ids_for_navigation(vfs_fixture: VirtualFsService) -> None:
    """每条明细都要带对应图片的 VFS 节点 id，否则任务中心无法点击定位。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    id_a = make_png(vfs, folder.id, "a.png")
    id_b = make_png(vfs, folder.id, "b.png")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert len(result.row_details) == 2
    assert len(result.row_detail_node_ids) == 2
    assert set(result.row_detail_node_ids) == {id_a, id_b}
    for nid in result.row_detail_node_ids:
        assert nid is not None
        node = vfs.get(nid)
        assert node is not None and node.name.endswith(".png")


def test_valid_results_have_no_detail_rows(vfs_fixture: VirtualFsService) -> None:
    """有效的证件不进明细，因此也不应产生节点 id。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "ok.png")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_valid, today=TODAY)

    assert result.valid_count == 1
    assert result.row_details == []
    assert result.row_detail_node_ids == []


def test_run_cert_scan_empty_folder(vfs_fixture: VirtualFsService) -> None:
    """没有图片时返回空结果，不生成报告。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "空目录")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 0
    assert result.processed == 0
    assert result.report_node_id == ""


def test_run_cert_scan_respects_cancel(vfs_fixture: VirtualFsService) -> None:
    """取消后停止处理并标记 ``cancelled``。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    for i in range(6):
        make_png(vfs, folder.id, f"c{i}.png")

    state = {"n": 0}

    def should_stop() -> bool:
        state["n"] += 1
        return state["n"] > 2

    result = run_cert_scan(
        vfs,
        folder.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        should_stop=should_stop,
    )

    assert result.cancelled is True
    assert 0 < result.processed < 6
    assert "已取消" in result.summary_text()


def test_run_cert_scan_applies_rules(vfs_fixture: VirtualFsService) -> None:
    """规则参与判定：工程师 → 永久有效。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "engineer.png")
    rules = RuleSet(
        rules=[
            ValidityRule(
                name="工程师永久", match_substring="工程师", strategy=Strategy.PERMANENT
            )
        ]
    )

    result = run_cert_scan(vfs, folder.id, rules, ocr=fake_ocr_engineer, today=TODAY)

    assert result.permanent_count == 1
    assert result.row_details == []


def test_run_cert_scan_collapses_ocr_failure(vfs_fixture: VirtualFsService) -> None:
    """OCR 抛错时单张标记失败，不中断整批。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    make_png(vfs, folder.id, "b.png")

    def boom(data: bytes) -> list[dict]:
        raise RuntimeError("engine down")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=boom, today=TODAY)

    assert result.processed == 2
    assert result.error_count == 2


def test_progress_callback_sequence(vfs_fixture: VirtualFsService) -> None:
    """进度从「0/总数」开始，逐张递增。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    for i in range(3):
        make_png(vfs, folder.id, f"c{i}.png")
    calls: list[tuple[int, int]] = []

    run_cert_scan(
        vfs,
        folder.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        progress=lambda d, t, n: calls.append((d, t)),
    )

    assert calls[0] == (0, 3)
    dones = [c[0] for c in calls]
    # 预取阶段会推进 1..N，主循环再汇报一遍；末次应为总数
    assert 1 in dones and 2 in dones and 3 in dones
    assert dones[-1] == 3


def test_result_summary_text_includes_all_states() -> None:
    """汇总文案覆盖各状态，且取消时带前缀。"""
    result = CertScanTaskResult(
        total=10,
        processed=10,
        expired_count=2,
        urgent_count=1,
        valid_count=5,
        permanent_count=1,
        unrecognized_count=1,
    )

    text = result.summary_text()

    assert "过期 2" in text
    assert "临期 1" in text
    assert "有效 5" in text
    assert "永久 1" in text
    assert "未识别 1" in text
    assert result.bad_count == 3


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (CertStatus.EXPIRED, "已过期"),
        (CertStatus.URGENT, "即将过期"),
        (CertStatus.PERMANENT, "永久有效"),
    ],
)
def test_status_label(status: CertStatus, expected: str) -> None:
    assert status_label(status) == expected


def test_cert_scan_result_is_detected_by_task_center() -> None:
    """任务中心用类名识别证件扫描结果，避免强依赖 OCR 包。"""
    from fx.ui.generation_task_center import _is_cert_scan_result

    assert _is_cert_scan_result(CertScanTaskResult()) is True
    assert _is_cert_scan_result(object()) is False


# --------------------------------------------------------------------------- #
# Word 文档内嵌图片
# --------------------------------------------------------------------------- #


def _docx_with_images(images: list[bytes]) -> bytes:
    """
    生成含若干内嵌图片的 Word 文档字节。

    ``python-docx`` 的 ``add_picture`` 需要路径或文件对象，这里把每张图
    落到临时文件后插入，确保 Word 中保留的是真正的图片关系。
    """
    import io
    import tempfile
    from pathlib import Path as _Path

    import docx

    document = docx.Document()
    temp_dir = _Path(tempfile.mkdtemp(prefix="fx_cert_docx_"))
    for index, payload in enumerate(images, start=1):
        path = temp_dir / f"image{index}.png"
        path.write_bytes(payload)
        document.add_paragraph(f"附件 {index}")
        document.add_picture(str(path))

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _png_bytes(color: str, size: tuple[int, int] = (40, 30)) -> bytes:
    """生成纯色 PNG，用不同颜色区分不同图片。"""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_collect_targets_separates_images_and_docx(vfs_fixture: VirtualFsService) -> None:
    """候选目标分成图片与 Word 两类，便于界面预估工作量。"""
    from fx.features.certificates.application.scan import collect_scan_targets_in_subtree

    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    vfs.create_file(folder.id, "b.docx", _docx_with_images([_png_bytes("white")]))

    images, docs = collect_scan_targets_in_subtree(vfs, folder.id)

    assert [n.name for n in images] == ["a.png"]
    assert [n.name for n in docs] == ["b.docx"]


def test_scan_includes_docx_images_by_default(vfs_fixture: VirtualFsService) -> None:
    """默认开启：Word 里的一张图也计入总数。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    vfs.create_file(folder.id, "b.docx", _docx_with_images([_png_bytes("white")]))

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.docx_image_count == 1
    assert result.docx_file_count == 1


def test_scan_can_exclude_docx_images(vfs_fixture: VirtualFsService) -> None:
    """用户取消勾选后，Word 完全不被扫描。"""
    from fx.features.certificates.application.scan import CertScanOptions

    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    vfs.create_file(folder.id, "b.docx", _docx_with_images([_png_bytes("white")]))

    result = run_cert_scan(
        vfs,
        folder.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        options=CertScanOptions(scan_docx_images=False),
    )

    assert result.total == 1
    assert result.docx_image_count == 0


def test_multi_image_docx_is_one_document_verdict(vfs_fixture: VirtualFsService) -> None:
    """一个文档里插了 3 张图，仍然只出一条结论，图片文字会参与这同一条判定。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    images = [_png_bytes(c) for c in ("white", "gray", "black")]
    vfs.create_file(folder.id, "三证.docx", _docx_with_images(images))

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 1
    assert result.expired_count == 1
    assert result.docx_file_count == 1
    assert result.docx_image_count == 3
    assert len(result.row_details) == 1
    assert "三证.docx" in result.row_details[0][2]
    assert "图片 1/3" not in result.row_details[0][2]


def test_identical_image_in_image_and_docx_are_both_kept(vfs_fixture: VirtualFsService) -> None:
    """
    图片和 Word 即使插的是同一张图，也各报一条。

    Word 的结论还包含正文和表格，按图片字节把它和旁边的 png 合并会丢掉这些文字。
    """
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    payload = _png_bytes("white")
    make_png(vfs, folder.id, "身份证.png", payload)
    vfs.create_file(folder.id, "身份证.docx", _docx_with_images([payload]))

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.duplicate_skipped == 0
    assert result.docx_file_count == 1


def test_distinct_images_with_same_content_are_kept(vfs_fixture: VirtualFsService) -> None:
    """内容相同但文件名不同的图片是两份材料，不能合并。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    payload = _png_bytes("white")
    make_png(vfs, folder.id, "正面.png", payload)
    make_png(vfs, folder.id, "反面.png", payload)

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.duplicate_skipped == 0


def test_same_stem_docx_kept_when_content_differs(vfs_fixture: VirtualFsService) -> None:
    """
    同名 Word 与图片若内容不同，必须各自上报。

    实际归档中 ``参保证明.png`` 往往是整页扫描、``参保证明.docx`` 里是裁切
    后的局部，两者是**不同的一次扫描**。按名字合并会直接丢掉一张，属漏检。
    """
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "参保证明.png", _png_bytes("white", (40, 30)))
    vfs.create_file(
        folder.id, "参保证明.docx", _docx_with_images([_png_bytes("white", (44, 33))])
    )

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.duplicate_skipped == 0


def test_multi_image_docx_not_deduped_against_same_stem_image(
    vfs_fixture: VirtualFsService,
) -> None:
    """多图文档不与同名图片合并：一份 Word 里塞了多份证件时无法判断对应关系。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "材料.png", _png_bytes("white"))
    vfs.create_file(
        folder.id,
        "材料.docx",
        _docx_with_images([_png_bytes("gray"), _png_bytes("black")]),
    )

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.duplicate_skipped == 0
    assert result.docx_file_count == 1


def test_same_name_in_different_folders_are_kept(vfs_fixture: VirtualFsService) -> None:
    """不同文件夹里的同名材料互不影响（即使内容相同也不跨文件夹合并）。"""
    vfs = vfs_fixture
    first = vfs.ensure_folder("root", "甲")
    second = vfs.ensure_folder("root", "乙")
    payload = _png_bytes("white")
    make_png(vfs, first.id, "身份证.png", payload)
    make_png(vfs, second.id, "身份证.png", payload)

    result = run_cert_scan(vfs, vfs.root_id(), RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 2
    assert result.duplicate_skipped == 0


def test_corrupt_docx_does_not_break_batch(vfs_fixture: VirtualFsService) -> None:
    """坏 Word 文件跳过即可，不影响其它图片的扫描。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    vfs.create_file(folder.id, "坏文件.docx", b"not a zip at all")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.total == 1
    assert result.expired_count == 1


def test_scan_progress_mentions_docx_scope(vfs_fixture: VirtualFsService) -> None:
    """首条进度要说明有多少张来自 Word，避免用户以为漏扫。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    vfs.create_file(folder.id, "b.docx", _docx_with_images([_png_bytes("white")]))
    calls: list[tuple[int, int, str]] = []

    run_cert_scan(
        vfs,
        folder.id,
        RuleSet(),
        ocr=fake_ocr_expired,
        today=TODAY,
        progress=lambda d, t, n: calls.append((d, t, n)),
    )

    assert "Word" in calls[0][2]


def test_payment_rule_marks_not_qualified_in_details(vfs_fixture: VirtualFsService) -> None:
    """缴费不满足要求 → 状态「不合格」并进明细。"""
    from fx_certscan.rules import default_rules

    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "参保证明.png")

    def ocr_missing_month(data: bytes) -> list[dict]:
        return [
            {
                "box": [[0, 0], [400, 30], [0, 30]],
                "score": 0.95,
                "text": "基本养老保险参保缴费证明 打印时间：2026年10月10日 "
                "202606 202607 202609",
            }
        ]

    result = run_cert_scan(
        vfs, folder.id, default_rules(), ocr=ocr_missing_month, today=TODAY
    )

    assert result.not_qualified_count == 1
    assert len(result.row_details) == 1
    assert result.row_details[0][1] == "不合格"
    assert "2026-10" in result.row_details[0][2]


def _docx_with_pay_table(months: list[str], *, note: str = "") -> bytes:
    """生成带缴费月份列的 Word。不插入图片，用来确认正文和表格单独就能判定。"""
    import io

    import docx

    document = docx.Document()
    document.add_paragraph("四川省社会保险个人参保证明")
    if note:
        document.add_paragraph(note)
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "缴费月份"
    table.rows[0].cells[1].text = "金额"
    for code in months:
        row = table.add_row()
        row.cells[0].text = code
        row.cells[1].text = "100"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_docx_pay_table_is_judged_without_images(vfs_fixture: VirtualFsService) -> None:
    """Word 里只有缴费表格、没有图片时，仍然按参保证明核对最近三个月。"""
    from fx_certscan.rules import default_rules

    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    vfs.create_file(
        folder.id,
        "参保证明.docx",
        _docx_with_pay_table(["202608", "202609", "202610"]),
    )

    def fail_if_called(_data: bytes) -> list[dict]:
        raise AssertionError("没有内嵌图片时不应调用 OCR")

    result = run_cert_scan(
        vfs, folder.id, default_rules(), ocr=fail_if_called, today=TODAY
    )

    assert result.total == 1
    assert result.valid_count == 1
    assert result.docx_file_count == 1
    assert result.docx_image_count == 0


def test_docx_stated_expiry_expires_even_when_months_cover(
    vfs_fixture: VirtualFsService,
) -> None:
    """表格月份齐了，但正文写明本证明有效期已过 → 已过期。"""
    from fx_certscan.rules import default_rules

    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    vfs.create_file(
        folder.id,
        "过期证明.docx",
        _docx_with_pay_table(
            ["202609", "202610", "202611"],
            note="本证明有效期至2025年01月01日",
        ),
    )

    result = run_cert_scan(
        vfs, folder.id, default_rules(), ocr=fake_ocr_expired, today=TODAY
    )

    assert result.expired_count == 1
    assert "2025-01-01" in result.row_details[0][2]
