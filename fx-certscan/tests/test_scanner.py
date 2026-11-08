"""扫描器测试：目录遍历、跳过规则、进度回调、取消与错误收敛。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from fx_certscan.ocr import is_supported_image, lines_from_paddle_rows
from fx_certscan.rules import RuleSet, ValidityRule, Strategy
from fx_certscan.scanner import ScanOptions, iter_image_files, scan_folder, scan_one
from fx_certscan.types import CertStatus

TODAY = date(2026, 11, 7)


def fake_ocr_ok(image_bytes: bytes) -> list[dict]:
    """返回固定「有效期至 2025-12-31」的 OCR 结果。"""
    return [
        {"box": [[0, 0], [400, 0], [400, 30], [0, 30]], "score": 0.95, "text": "某某证书"},
        {"box": [[0, 40], [400, 40], [400, 70], [0, 70]], "score": 0.96, "text": "有效期至：2025年12月31日"},
    ]


def fake_ocr_empty(image_bytes: bytes) -> list[dict]:
    return []


def fake_ocr_raises(image_bytes: bytes) -> list[dict]:
    raise RuntimeError("OCR 子进程崩溃")


def write_image(path: Path, content: bytes = b"fake-image") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_iter_image_files_respects_recursive_flag(tmp_path: Path) -> None:
    """非递归时只看顶层。"""
    write_image(tmp_path / "a.png")
    write_image(tmp_path / "sub" / "b.png")

    top_only = list(iter_image_files(tmp_path, ScanOptions(recursive=False)))
    deep = list(iter_image_files(tmp_path, ScanOptions(recursive=True)))

    assert [p.name for p in top_only] == ["a.png"]
    assert sorted(p.name for p in deep) == ["a.png", "b.png"]


@pytest.mark.parametrize("skip_name", [".fx-cache", "__pycache__", ".git", ".hidden"])
def test_iter_image_files_skips_noise_dirs(tmp_path: Path, skip_name: str) -> None:
    """回收站/缓存/隐藏目录都不应被扫描。"""
    write_image(tmp_path / "keep.png")
    write_image(tmp_path / skip_name / "skip.png")

    found = list(iter_image_files(tmp_path, ScanOptions(recursive=True)))

    assert [p.name for p in found] == ["keep.png"]


def test_iter_image_files_skips_explicit_paths(tmp_path: Path) -> None:
    """宿主指定的额外跳过目录（如回收站真实落盘位置）要生效。"""
    keep = tmp_path / "keep"
    recycle = tmp_path / "recycle"
    write_image(keep / "a.png")
    write_image(recycle / "b.png")

    options = ScanOptions(recursive=True, skip_dir_paths=frozenset({recycle.resolve()}))
    found = list(iter_image_files(tmp_path, options))

    assert [p.name for p in found] == ["a.png"]


def test_iter_image_files_ignores_non_images(tmp_path: Path) -> None:
    """只产出图片；txt/docx 等忽略。"""
    write_image(tmp_path / "a.png")
    (tmp_path / "note.txt").write_text("x", encoding="utf-8")
    (tmp_path / "doc.docx").write_bytes(b"pk")

    found = list(iter_image_files(tmp_path, ScanOptions(recursive=True)))

    assert [p.name for p in found] == ["a.png"]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.jpg", True),
        ("a.JPEG", True),
        ("a.png", True),
        ("a.tiff", True),
        ("a.webp", True),
        ("a.pdf", False),
        ("a.docx", False),
    ],
)
def test_is_supported_image(name: str, expected: bool) -> None:
    assert is_supported_image(Path(name)) is expected


def test_scan_one_success(tmp_path: Path) -> None:
    """正常识别出过期状态。"""
    image = tmp_path / "cert.png"
    write_image(image)

    result = scan_one(image, fake_ocr_ok, RuleSet(), today=TODAY)

    assert result.status is CertStatus.EXPIRED
    assert result.expires_text == "2025-12-31"
    assert result.line_count == 2
    assert result.error == ""


def test_scan_one_with_empty_ocr(tmp_path: Path) -> None:
    """OCR 无文本 → 未识别，而不是崩溃。"""
    image = tmp_path / "blank.png"
    write_image(image)

    result = scan_one(image, fake_ocr_empty, RuleSet(), today=TODAY)

    assert result.status is CertStatus.UNRECOGNIZED


def test_scan_one_collapses_ocr_exception(tmp_path: Path) -> None:
    """OCR 抛异常 → 单张标记为识别失败，不向上冒泡。"""
    image = tmp_path / "bad.png"
    write_image(image)

    result = scan_one(image, fake_ocr_raises, RuleSet(), today=TODAY)

    assert result.status is CertStatus.ERROR
    assert "OCR 失败" in result.verdict.reason


def test_scan_one_missing_file(tmp_path: Path) -> None:
    """文件不存在时返回识别失败。"""
    result = scan_one(tmp_path / "missing.png", fake_ocr_ok, RuleSet(), today=TODAY)

    assert result.status is CertStatus.ERROR


def test_scan_folder_aggregates_results(tmp_path: Path) -> None:
    """整目录扫描：汇总统计正确。"""
    for i in range(3):
        write_image(tmp_path / f"cert{i}.png")

    summary = scan_folder(tmp_path, fake_ocr_ok, RuleSet(), ScanOptions(), today=TODAY)

    assert summary.total == 3
    assert summary.count(CertStatus.EXPIRED) == 3
    assert summary.bad_count == 3
    assert summary.cancelled is False


def test_scan_folder_empty_directory(tmp_path: Path) -> None:
    """空目录返回空结果，不报错。"""
    summary = scan_folder(tmp_path, fake_ocr_ok, RuleSet(), ScanOptions(), today=TODAY)

    assert summary.total == 0
    assert summary.results == []


def test_scan_folder_reports_progress(tmp_path: Path) -> None:
    """进度回调按「总数为 0 → 逐张递增」的顺序触发。"""
    for i in range(3):
        write_image(tmp_path / f"c{i}.png")
    calls: list[tuple[int, int, str]] = []

    scan_folder(
        tmp_path,
        fake_ocr_ok,
        RuleSet(),
        ScanOptions(),
        today=TODAY,
        progress=lambda done, total, name: calls.append((done, total, name)),
    )

    assert calls[0] == (0, 3, calls[0][2])
    assert [c[0] for c in calls[1:]] == [1, 2, 3]
    assert all(c[1] == 3 for c in calls)


def test_scan_folder_can_be_cancelled(tmp_path: Path) -> None:
    """取消后保留已处理结果，并标记 ``cancelled``。"""
    for i in range(10):
        write_image(tmp_path / f"c{i}.png")

    state = {"count": 0}

    def should_stop() -> bool:
        state["count"] += 1
        return state["count"] > 3

    summary = scan_folder(
        tmp_path,
        fake_ocr_ok,
        RuleSet(),
        ScanOptions(),
        today=TODAY,
        should_stop=should_stop,
    )

    assert summary.cancelled is True
    assert 0 < summary.total < 10


def test_scan_folder_applies_rules(tmp_path: Path) -> None:
    """规则应参与整目录扫描的判定。"""
    write_image(tmp_path / "engineer.png")
    rules = RuleSet(
        rules=[
            ValidityRule(
                name="永久",
                match_substring="某某证书",
                strategy=Strategy.PERMANENT,
            )
        ]
    )

    summary = scan_folder(tmp_path, fake_ocr_ok, rules, ScanOptions(), today=TODAY)

    assert summary.results[0].status is CertStatus.PERMANENT


def test_lines_from_paddle_rows_parses_polygon_and_rect() -> None:
    """兼容 PaddleOCR 的四点多边形与矩形两种坐标格式。"""
    rows = [
        {"box": [[0, 0], [100, 0], [100, 30], [0, 30]], "score": 0.9, "text": "甲"},
        {"box": [0, 40, 100, 70], "score": 0.8, "text": "乙"},
        {"box": None, "score": 0.7, "text": "丙"},
        {"box": [[0, 80], [100, 80], [100, 110], [0, 110]], "score": 0.6, "text": ""},
    ]

    lines = lines_from_paddle_rows(rows)

    assert [line.text for line in lines] == ["甲", "乙"]
    assert lines[0].rect.height == 30.0
    assert lines[1].rect.top == 40.0
