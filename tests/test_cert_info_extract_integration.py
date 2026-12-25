"""证件信息提取的集成测试：分类、字段落表与按类型分文件。"""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlmodel import Session

from fx.persistence.session import catalog_engine, init_catalog_db
from fx.features.certificates.application.info_extract import (
    CertInfoExtractOptions,
    collect_info_targets_in_subtree,
    run_cert_info_extract,
)
from fx.core.vfs.service import VirtualFsService
from fx.core.storage.blob_store import StoragePort
from fx_certscan.cert_profile import default_profile_set
from fx_certscan.rules import RuleSet, Strategy, ValidityRule, default_rules

TODAY = date(2026, 11, 14)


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


def _box(row_index: int) -> list[list[int]]:
    top = row_index * 20
    return [[0, top], [400, top], [400, top + 18], [0, top + 18]]


def ocr_lines(*texts: str) -> list[dict]:
    """把若干行文本包成 ``box`` / ``score`` / ``text`` 识别结果。"""
    return [
        {"box": _box(index), "score": 0.95, "text": text}
        for index, text in enumerate(texts)
    ]


BUILDER_LINES = (
    "一级建造师注册证书",
    "姓名：李四",
    "身份证号：500101199207075335",
    "证书编号：渝150201900001",
    "聘用企业：某某建设有限公司",
    "注册专业：建筑工程",
    "发证日期：2023年06月12日",
    "有效期至：2029年12月31日",
    "使用有效期至：2027年06月30日",
)

ID_CARD_LINES = (
    "中华人民共和国居民身份证",
    "姓 名 张三",
    "性 别 女",
    "公民身份号码 500101199207075335",
    "住 址 重庆市渝北区某路1号",
    "有效期限 2015.01.01-2035.01.01",
)


def ocr_builder(_data: bytes) -> list[dict]:
    return ocr_lines(*BUILDER_LINES)


def ocr_id_card(_data: bytes) -> list[dict]:
    return ocr_lines(*ID_CARD_LINES)


def make_png(vfs: VirtualFsService, parent_id: str, name: str, payload: bytes = b"png") -> str:
    return vfs.create_file(parent_id, name, payload).id


def _report(vfs: VirtualFsService, node_id: str) -> tuple[list, list]:
    """读回信息表，返回 (表头, 第一行数据)。"""
    payload = vfs.read_file_bytes(node_id)
    workbook = load_workbook(io.BytesIO(payload))
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    first_row = [cell.value for cell in sheet[2]]
    workbook.close()
    return headers, first_row


# --------------------------------------------------------------------------- #
# 目标收集
# --------------------------------------------------------------------------- #


def test_collect_targets_skips_recycle_bin(vfs_fixture: VirtualFsService) -> None:
    """回收站里的图片不参与提取。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    recycle = vfs.ensure_recycle_bin_folder()
    make_png(vfs, folder.id, "keep.png")
    make_png(vfs, recycle.id, "deleted.png")

    images, docs = collect_info_targets_in_subtree(vfs, folder.id)

    assert [node.name for node in images] == ["keep.png"]
    assert docs == []


def test_collect_targets_separates_docx(vfs_fixture: VirtualFsService) -> None:
    """图片与 Word 分开返回，各自按名称排序。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "b.png")
    make_png(vfs, folder.id, "a.jpg")
    vfs.create_file(folder.id, "c.docx", b"not really docx")

    images, docs = collect_info_targets_in_subtree(vfs, folder.id, include_docx=True)

    assert [node.name for node in images] == ["a.jpg", "b.png"]
    assert [node.name for node in docs] == ["c.docx"]


def test_collect_targets_can_exclude_docx(vfs_fixture: VirtualFsService) -> None:
    """关闭 Word 处理时，Word 完全不参与。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "a.png")
    vfs.create_file(folder.id, "b.docx", b"x")

    images, docs = collect_info_targets_in_subtree(vfs, folder.id, include_docx=False)

    assert [node.name for node in images] == ["a.png"]
    assert docs == []


# --------------------------------------------------------------------------- #
# 分类与落表
# --------------------------------------------------------------------------- #


def test_builder_cert_is_written_to_builder_sheet(vfs_fixture: VirtualFsService) -> None:
    """建造师证进入「建造师证」表，12 列按样例表顺序。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    result = run_cert_info_extract(
        vfs, folder.id, ocr=ocr_builder, rule_set=default_rules(), today=TODAY
    )

    assert result.extracted == 1
    assert [item.type_name for item in result.info_files] == ["建造师证"]
    headers, row = _report(vfs, result.info_files[0].node_id)
    assert headers[:12] == [
        "姓名",
        "性别",
        "出生日期",
        "身份证号",
        "证书名称",
        "注册编号",
        "聘用企业",
        "注册专业",
        "有效期起始日期",
        "有效期终止日期",
        "使用有效期起始日期",
        "使用有效期终止日期",
    ]
    assert row[0] == "李四"
    assert row[1] == "男"
    assert row[2] == "1992-07-07"
    assert row[3] == "500101199207075335"
    assert row[5] == "渝150201900001"
    assert row[6] == "某某建设有限公司"
    assert row[7] == "建筑工程"
    assert row[9] == "2029-12-31"
    assert row[11] == "2027-06-30"


def test_id_card_goes_to_id_card_sheet(vfs_fixture: VirtualFsService) -> None:
    """身份证进入「身份证」表，7 列按样例表顺序。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "身份证.png")

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr_id_card, today=TODAY)

    assert [item.type_name for item in result.info_files] == ["身份证"]
    headers, row = _report(vfs, result.info_files[0].node_id)
    assert headers[:7] == [
        "姓名",
        "性别",
        "身份证号",
        "出生日期",
        "住址",
        "有效期起始日期",
        "有效期截止日期",
    ]
    assert row[0] == "张三"
    assert row[1] == "女"
    assert row[3] == "1992-07-07"
    assert row[5] == "2015-01-01"
    assert row[6] == "2035-01-01"


def test_social_insurance_report_includes_payment_months(vfs_fixture: VirtualFsService) -> None:
    """参保证明信息表带上缴费月份和缺失月份，数值来自同一套缴费核对。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "参保证明.png")

    def ocr(_data: bytes) -> list[dict]:
        return ocr_lines(
            "四川省社会保险个人参保证明",
            "企业职工基本养老保险 参保缴费",
            "姓名：王五",
            "缴费月份 缴费基数",
            "202608 22938",
            "202609 22938",
            "202610 22938",
        )

    result = run_cert_info_extract(
        vfs, folder.id, ocr=ocr, rule_set=default_rules(), today=TODAY
    )

    assert [item.type_name for item in result.info_files] == ["参保证明"]
    headers, row = _report(vfs, result.info_files[0].node_id)
    path_at = headers.index("工作区内路径")
    assert headers[path_at - 2 : path_at] == ["缴费月份", "缺失月份"]
    covered = row[headers.index("缴费月份")]
    assert "2026-08" in covered
    assert "2026-09" in covered
    assert "2026-10" in covered
    assert row[headers.index("缺失月份")] == "无"


def test_extract_column_width_follows_preference(
    vfs_fixture: VirtualFsService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """信息表列宽听从「按内容适应」开关：关掉用类型里的列宽，打开则按内容收窄。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    def width_of(enabled: bool) -> float:
        monkeypatch.setattr(
            "fx.features.certificates.application.info_extract.cert_extract_fit_columns",
            lambda: enabled,
        )
        result = run_cert_info_extract(
            vfs,
            folder.id,
            ocr=ocr_builder,
            today=TODAY,
            options=CertInfoExtractOptions(stamp="on" if enabled else "off"),
        )
        payload = vfs.read_file_bytes(result.info_files[0].node_id)
        workbook = load_workbook(io.BytesIO(payload))
        width = float(workbook.active.column_dimensions["A"].width)
        workbook.close()
        return width

    assert width_of(False) == 12
    assert width_of(True) < 12


def test_report_appends_status_columns(vfs_fixture: VirtualFsService) -> None:
    """信息表末尾追加状态 / 到期日 / 剩余天数 / 路径四列，并保留过期着色。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    def expired_ocr(_data: bytes) -> list[dict]:
        return ocr_lines(
            "一级建造师注册证书",
            "姓名：李四",
            "有效期至：2025年01月01日",
        )

    result = run_cert_info_extract(
        vfs, folder.id, ocr=expired_ocr, rule_set=default_rules(), today=TODAY
    )

    headers, row = _report(vfs, result.info_files[0].node_id)
    assert headers[12:16] == ["状态", "到期日期", "剩余天数", "工作区内路径"]
    assert row[12] == "已过期"
    assert row[13] == "2025-01-01"
    assert row[14] < 0
    # 「工作区内路径」是相对工作区根显示的，带上所在文件夹，便于直接定位。
    assert row[15] == "证件 / 建造师.png"


def test_inspector_period_follows_configured_rule(vfs_fixture: VirtualFsService) -> None:
    """质检员的有效期限按规则年限输出，到期日期只出现一次，且与该规则同一天。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "质检员.png")

    def inspector_ocr(_data: bytes) -> list[dict]:
        return ocr_lines(
            "住房和城乡建设行业技能人员职业培训合格证",
            "质量检查员",
            "姓名：倩倩",
            "身份证号：513822198802160221",
            "专业：输电线路",
            "工作单位：四川送变电建设公司",
            "发证日期：2024年10月15日",
            "证书编号：（川XL）第2024063号",
            "本资格证书有效期5年",
        )

    rules = RuleSet(
        rules=[
            ValidityRule(
                name="质量检查员（发证日 + 3 年）",
                match_substring="质量检查员",
                strategy=Strategy.OFFSET_FROM_ISSUE,
                offset_years=3,
                priority=100,
            )
        ]
    )
    result = run_cert_info_extract(
        vfs, folder.id, ocr=inspector_ocr, rule_set=rules, today=TODAY
    )

    assert result.file_count == 1
    assert result.info_files[0].file_name == "质检员证.xlsx"
    payload = vfs.read_file_bytes(result.info_files[0].node_id)
    workbook = load_workbook(io.BytesIO(payload))
    sheet = workbook.active
    headers = [cell.value for cell in sheet[1]]
    row = [cell.value for cell in sheet[2]]
    assert headers.count("到期日期") == 1
    assert row[headers.index("有效期限")] == "3年"
    assert row[headers.index("到期日期")] == "2027-10-15"
    for cells in sheet.iter_rows(min_row=1, max_row=2, max_col=len(headers)):
        for cell in cells:
            assert cell.alignment.horizontal == "center"
            assert cell.alignment.vertical == "center"
    workbook.close()


def test_type_split_into_separate_files(vfs_fixture: VirtualFsService) -> None:
    """同一类型的多份材料合成一张表，行数等于材料数。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师甲.png", b"a")
    make_png(vfs, folder.id, "建造师乙.png", b"b")
    make_png(vfs, folder.id, "建造师丙.png", b"c")

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr_builder, today=TODAY)

    assert result.file_count == 1
    assert result.info_files[0].row_count == 3


def test_two_types_produce_two_files(vfs_fixture: VirtualFsService) -> None:
    """建造师证与身份证分别成文件。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png", b"builder")
    make_png(vfs, folder.id, "身份证.png", b"idcard")

    def dispatch(data: bytes) -> list[dict]:
        return ocr_id_card(data) if data == b"idcard" else ocr_builder(data)

    result = run_cert_info_extract(vfs, folder.id, ocr=dispatch, today=TODAY)

    names = sorted(item.file_name for item in result.info_files)
    assert names == ["建造师证.xlsx", "身份证.xlsx"]


def test_files_are_written_into_result_folder(vfs_fixture: VirtualFsService) -> None:
    """信息表写在被扫描目录同级的「证件扫描结果」里，不散落在上一级。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr_builder, today=TODAY)

    info = result.info_files[0]
    result_folder = vfs.get(info.parent_id)
    assert result_folder is not None
    assert result_folder.name == "证件扫描结果"
    assert result_folder.parent_id == "root"
    assert result.output_container_id == "root"
    names = [node.name for node in vfs.list_children(info.parent_id)]
    assert info.file_name in names
    root_names = [node.name for node in vfs.list_children("root")]
    assert info.file_name not in root_names


def test_stamp_in_file_name_when_requested(vfs_fixture: VirtualFsService) -> None:
    """给了时间戳时文件名带时间戳，避免多次提取互相覆盖。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    result = run_cert_info_extract(
        vfs,
        folder.id,
        ocr=ocr_builder,
        today=TODAY,
        options=CertInfoExtractOptions(stamp="20261114_2130"),
    )

    assert result.info_files[0].file_name == "建造师证_20261114_2130.xlsx"


# --------------------------------------------------------------------------- #
# 计数与容错
# --------------------------------------------------------------------------- #


def test_unrecognized_image_is_counted(vfs_fixture: VirtualFsService) -> None:
    """OCR 没有文字时计入「未识别」，不生成空表。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "空白.png")

    result = run_cert_info_extract(
        vfs, folder.id, ocr=lambda _data: [], today=TODAY
    )

    assert result.unrecognized_count == 1
    assert result.info_files == []
    assert result.row_details
    assert "未识别" in result.row_details[0][2]


def test_ocr_failure_does_not_break_batch(vfs_fixture: VirtualFsService) -> None:
    """单张 OCR 抛错只记失败，其余材料照常提取。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "坏.png", b"bad")
    make_png(vfs, folder.id, "好.png", b"good")

    def ocr(data: bytes) -> list[dict]:
        if data == b"bad":
            raise RuntimeError("engine down")
        return ocr_builder(data)

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr, today=TODAY)

    assert result.error_count == 1
    assert result.extracted == 1
    assert result.processed == 2


def test_empty_fields_counted_separately(vfs_fixture: VirtualFsService) -> None:
    """有文字但抽不到字段时计入「未抽到字段」，仍然出表（宁可留空也不丢件数）。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "杂项.png")

    result = run_cert_info_extract(
        vfs,
        folder.id,
        ocr=lambda _data: ocr_lines("这是一段与证件无关的文字"),
        today=TODAY,
    )

    assert result.empty_count == 1
    assert result.extracted == 0
    assert result.file_count == 1


def test_cancel_keeps_processed_part(vfs_fixture: VirtualFsService) -> None:
    """取消后停止处理，已处理部分照常出表。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    for index in range(5):
        make_png(vfs, folder.id, f"c{index}.png", f"bytes-{index}".encode())

    state = {"calls": 0}

    def should_stop() -> bool:
        state["calls"] += 1
        return state["calls"] > 2

    result = run_cert_info_extract(
        vfs,
        folder.id,
        ocr=ocr_builder,
        today=TODAY,
        should_stop=should_stop,
    )

    assert result.cancelled is True
    assert 0 < result.processed < 5
    assert "已取消" in result.summary_text()


def test_progress_reports_total(vfs_fixture: VirtualFsService) -> None:
    """进度从 0/总数 开始，逐项递增。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    for index in range(3):
        make_png(vfs, folder.id, f"c{index}.png", f"bytes-{index}".encode())
    calls: list[tuple[int, int]] = []

    run_cert_info_extract(
        vfs,
        folder.id,
        ocr=ocr_builder,
        today=TODAY,
        progress=lambda done, total, _name: calls.append((done, total)),
    )

    assert calls[0] == (0, 3)
    # 预取阶段会再报一次 0/N（加载 OCR 引擎），逐项进度从 1 递增到 3。
    done = [value for value, _total in calls]
    assert done[0] == 0
    assert done[-3:] == [1, 2, 3]


def test_empty_folder_produces_nothing(vfs_fixture: VirtualFsService) -> None:
    """空目录不出文件、不报错。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "空")

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr_builder, today=TODAY)

    assert result.total == 0
    assert result.info_files == []


def test_profile_set_is_configurable(vfs_fixture: VirtualFsService) -> None:
    """用户自定义类型档案生效：移除建造师档案后，该材料落到兜底「通用」。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "建造师.png")

    profiles = default_profile_set()
    without_builder = [p for p in profiles.profiles if p.key != "builder"]
    result = run_cert_info_extract(
        vfs,
        folder.id,
        ocr=ocr_builder,
        profile_set=type(profiles)(profiles=without_builder),
        today=TODAY,
    )

    assert result.info_files[0].type_name == "通用"


def test_duplicate_images_are_skipped(vfs_fixture: VirtualFsService) -> None:
    """内容完全相同的两张图片只处理一次。"""
    vfs = vfs_fixture
    folder = vfs.ensure_folder("root", "证件")
    make_png(vfs, folder.id, "甲.png", b"same-bytes")
    make_png(vfs, folder.id, "乙.png", b"same-bytes")

    result = run_cert_info_extract(vfs, folder.id, ocr=ocr_builder, today=TODAY)

    assert result.total == 1
    assert result.info_files[0].row_count == 1
