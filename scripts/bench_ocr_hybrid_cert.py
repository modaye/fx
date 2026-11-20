"""证件场景：纯 small vs tiny+small 混合 —— 速度与正确率。

混合策略（贴近证件扫描）：
1. 先用 tiny 识别并跑有效期判定；
2. 若判定为未识别 / 需人工，或最低行置信度过低 → 再用 small 重跑。

正确率以 **small 的有效期判定状态** 为金标准（同图一致率）。

用法::

    uv run python scripts/bench_ocr_hybrid_cert.py
    uv run python scripts/bench_ocr_hybrid_cert.py --count 200 --rounds 1
"""

from __future__ import annotations

import argparse
import shutil
import statistics
import time
from dataclasses import dataclass
from pathlib import Path

from fx_certscan.ocr import lines_from_paddle_rows
from fx_certscan.rules import default_rules, evaluate
from fx_certscan.types import CertStatus
from layer.ocr.engine import _rows_from_pipe_data
from layer.ocr.pool import OarWorkerPool
from layer.paths import resolve_oarocr_exe

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


@dataclass(frozen=True)
class Sample:
    path: Path
    payload: bytes
    gold_key: str


def _collect_sources(folder: Path) -> list[Path]:
    files = sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    )
    if not files:
        raise FileNotFoundError(f"未找到样图: {folder}")
    return files


def prepare_corpus(sources: list[Path], out_dir: Path, count: int) -> list[Sample]:
    """把有限样图复制到约 ``count`` 张，保留原名作为金标准键。"""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    samples: list[Sample] = []
    index = 0
    while len(samples) < count:
        src = sources[index % len(sources)]
        copy_id = len(samples) // len(sources)
        name = f"{src.stem}__c{copy_id:03d}{src.suffix}"
        dest = out_dir / name
        data = src.read_bytes()
        dest.write_bytes(data)
        samples.append(Sample(path=dest, payload=data, gold_key=src.stem))
        index += 1
    return samples


def _make_pool(size: str, *, device: str, intra: int | None) -> OarWorkerPool:
    extra = ["--device", device]
    if intra is not None:
        extra.extend(["--intra-threads", str(intra)])
    return OarWorkerPool(
        exe_path=str(resolve_oarocr_exe()),
        model_size=size,
        worker_count=1,
        extra_args=extra,
    )


def _ocr_rows(pool: OarWorkerPool, payload: bytes) -> list[dict]:
    return _rows_from_pipe_data(pool.run_bytes(payload))


def _status_from_rows(rows: list[dict], *, stem: str) -> CertStatus:
    lines = lines_from_paddle_rows(rows)
    if not lines:
        return CertStatus.UNRECOGNIZED
    verdict = evaluate(lines, default_rules(), extra_text=stem)
    return verdict.status


def _min_score(rows: list[dict]) -> float:
    scores = [float(r.get("score", 0.0)) for r in rows if r.get("score") is not None]
    return min(scores) if scores else 0.0


def _should_escalate(rows: list[dict], status: CertStatus, *, min_score: float) -> bool:
    if status in {CertStatus.UNRECOGNIZED, CertStatus.NEEDS_REVIEW, CertStatus.ERROR}:
        return True
    if not rows:
        return True
    return _min_score(rows) < min_score


@dataclass
class ModeResult:
    name: str
    total_s: float
    per_image_ms: float
    throughput: float
    status_match: float
    escalate_rate: float
    mismatches: list[tuple[str, str, str]]


def _run_small(
    samples: list[Sample],
    pool: OarWorkerPool,
    gold: dict[str, CertStatus],
) -> ModeResult:
    t0 = time.perf_counter()
    match = 0
    mismatches: list[tuple[str, str, str]] = []
    for sample in samples:
        rows = _ocr_rows(pool, sample.payload)
        status = _status_from_rows(rows, stem=sample.gold_key)
        expected = gold[sample.gold_key]
        if status == expected:
            match += 1
        else:
            mismatches.append((sample.path.name, expected.value, status.value))
    total = time.perf_counter() - t0
    n = len(samples)
    return ModeResult(
        name="small",
        total_s=total,
        per_image_ms=total / n * 1000,
        throughput=n / total if total else 0.0,
        status_match=match / n if n else 0.0,
        escalate_rate=0.0,
        mismatches=mismatches[:10],
    )


def _run_tiny(
    samples: list[Sample],
    pool: OarWorkerPool,
    gold: dict[str, CertStatus],
) -> ModeResult:
    t0 = time.perf_counter()
    match = 0
    mismatches: list[tuple[str, str, str]] = []
    for sample in samples:
        rows = _ocr_rows(pool, sample.payload)
        status = _status_from_rows(rows, stem=sample.gold_key)
        expected = gold[sample.gold_key]
        if status == expected:
            match += 1
        else:
            mismatches.append((sample.path.name, expected.value, status.value))
    total = time.perf_counter() - t0
    n = len(samples)
    return ModeResult(
        name="tiny",
        total_s=total,
        per_image_ms=total / n * 1000,
        throughput=n / total if total else 0.0,
        status_match=match / n if n else 0.0,
        escalate_rate=0.0,
        mismatches=mismatches[:10],
    )


def _run_hybrid(
    samples: list[Sample],
    tiny_pool: OarWorkerPool,
    small_pool: OarWorkerPool,
    gold: dict[str, CertStatus],
    *,
    min_score: float,
) -> ModeResult:
    t0 = time.perf_counter()
    match = 0
    escalated = 0
    mismatches: list[tuple[str, str, str]] = []
    for sample in samples:
        tiny_rows = _ocr_rows(tiny_pool, sample.payload)
        tiny_status = _status_from_rows(tiny_rows, stem=sample.gold_key)
        if _should_escalate(tiny_rows, tiny_status, min_score=min_score):
            escalated += 1
            rows = _ocr_rows(small_pool, sample.payload)
            status = _status_from_rows(rows, stem=sample.gold_key)
        else:
            status = tiny_status
        expected = gold[sample.gold_key]
        if status == expected:
            match += 1
        else:
            mismatches.append((sample.path.name, expected.value, status.value))
    total = time.perf_counter() - t0
    n = len(samples)
    return ModeResult(
        name="tiny+small",
        total_s=total,
        per_image_ms=total / n * 1000,
        throughput=n / total if total else 0.0,
        status_match=match / n if n else 0.0,
        escalate_rate=escalated / n if n else 0.0,
        mismatches=mismatches[:10],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="证件 OCR：small vs tiny+small 混合")
    parser.add_argument("--folder", type=Path, default=None, help="源样图目录")
    parser.add_argument("--count", type=int, default=200, help="准备测图数量")
    parser.add_argument("--device", default="auto", choices=("auto", "cpu", "directml"))
    parser.add_argument("--min-score", type=float, default=0.80, help="混合升级置信度阈值")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="测图输出目录（默认 _certscan_bench_200）",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    src_dir = args.folder or (root / "_certscan_samples")
    out_dir = args.out or (root / "_certscan_bench_200")
    sources = _collect_sources(src_dir)
    samples = prepare_corpus(sources, out_dir, max(1, args.count))
    print(
        f"源图={len(sources)}  测图={len(samples)}  目录={out_dir}  "
        f"device={args.device}  escalate_min_score={args.min_score}"
    )

    tiny_pool = _make_pool("tiny", device=args.device, intra=None)
    small_pool = _make_pool("small", device=args.device, intra=None)
    try:
        # 热身各一张
        _ocr_rows(tiny_pool, samples[0].payload)
        _ocr_rows(small_pool, samples[0].payload)

        # 金标准：每种原始样图用 small 判一次
        gold: dict[str, CertStatus] = {}
        unique_payloads = {s.gold_key: s.payload for s in samples}
        for key, payload in unique_payloads.items():
            gold[key] = _status_from_rows(_ocr_rows(small_pool, payload), stem=key)
        print("金标准(small 状态):")
        for key in sorted(gold):
            print(f"  {key}: {gold[key].value}")

        results = [
            _run_small(samples, small_pool, gold),
            _run_tiny(samples, tiny_pool, gold),
            _run_hybrid(
                samples,
                tiny_pool,
                small_pool,
                gold,
                min_score=args.min_score,
            ),
        ]
    finally:
        tiny_pool.close()
        small_pool.close()

    print("\n=== 结果（正确率 = 与 small 判定状态一致）===")
    baseline = results[0].total_s or 1.0
    for row in results:
        print(
            f"{row.name:<12}  total={row.total_s:.2f}s  "
            f"per_image={row.per_image_ms:.1f}ms  "
            f"throughput={row.throughput:.2f} img/s  "
            f"speedup={baseline / row.total_s:.2f}x  "
            f"acc={row.status_match * 100:.1f}%  "
            f"escalate={row.escalate_rate * 100:.1f}%"
        )
        if row.mismatches:
            print(f"  不一致样例(最多10): {row.mismatches}")


if __name__ == "__main__":
    main()
