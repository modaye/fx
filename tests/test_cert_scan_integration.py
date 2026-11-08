"""证件扫描的 fx 集成测试：子树遍历、跳过回收站、报告写回与任务结果。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.services.cert_scan import collect_image_files_in_subtree, run_cert_scan
from fx.services.cert_scan_result import CertScanTaskResult, status_label
from fx.services.virtual_fs import VirtualFsService
from fx.storage.port import StoragePort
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


def test_run_cert_scan_writes_report_to_sibling(vfs_fixture: VirtualFsService) -> None:
    """报告写在被扫描目录的**同级**（父节点下），而不是目录内部。"""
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
    # 同级：报告在 root 下，与「证件」文件夹并列
    assert report.parent_id == "root"
    assert folder.parent_id == "root"


def test_report_result_carries_parent_id_for_tree_refresh(vfs_fixture: VirtualFsService) -> None:
    """
    报告是扫描过程中新建的节点，结果必须带父节点 id。

    否则 UI 无法增量刷新目录，用户就「在树里看不到报告」。
    """
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")

    result = run_cert_scan(vfs, folder.id, RuleSet(), ocr=fake_ocr_expired, today=TODAY)

    assert result.report_parent_id == "root"
    # 报告确实出现在该父节点下
    names = [c.name for c in vfs.list_children(result.report_parent_id)]
    assert result.report_display_path in names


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
    path_value = sheet["I2"].value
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
    assert [c[0] for c in calls[1:]] == [1, 2, 3]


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
