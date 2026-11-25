"""对比 oar：多进程 pool vs 单进程 batch（控线程）。

用法::

    uv run python scripts/bench_ocr_dispatch.py
    uv run python scripts/bench_ocr_dispatch.py --copies 4 --rounds 2
"""

from __future__ import annotations

import argparse
import os
import statistics
import time
from pathlib import Path

import psutil

from layer.ocr.engine import configure_ocr, ocr_many, reset_ocr_engines

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def _collect_images(folder: Path, limit: int) -> list[Path]:
    files = sorted(
        p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in _IMAGE_SUFFIXES
    )
    if not files:
        raise FileNotFoundError(f"未找到图片: {folder}")
    if limit > 0:
        files = files[:limit]
    return files


def _rss_child_mb() -> float:
    proc = psutil.Process()
    total = 0.0
    for child in proc.children(recursive=True):
        try:
            total += child.memory_info().rss / (1024 * 1024)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total


def _bench(
    *,
    label: str,
    payloads: list[bytes],
    rounds: int,
    size: str,
    dispatch: str,
    workers: int,
    intra_threads: int | None,
    image_batch: int,
) -> dict:
    reset_ocr_engines()
    configure_ocr(
        backend="oar",
        oar_size=size,
        dispatch=dispatch,
        workers=workers,
        intra_threads=intra_threads,
        image_batch=image_batch,
    )
    # 冷启动：首张（或首批）热身
    cold_t0 = time.perf_counter()
    ocr_many(payloads[:1])
    cold_s = time.perf_counter() - cold_t0
    after_start = _rss_child_mb()

    warm: list[float] = []
    peak = after_start
    for _ in range(rounds):
        t0 = time.perf_counter()
        rows = ocr_many(payloads)
        warm.append(time.perf_counter() - t0)
        assert len(rows) == len(payloads)
        peak = max(peak, _rss_child_mb())

    reset_ocr_engines()
    mean = statistics.mean(warm)
    return {
        "label": label,
        "cold_s": cold_s,
        "warm_s": mean,
        "per_image_ms": mean / len(payloads) * 1000,
        "throughput": len(payloads) / mean if mean else 0.0,
        "warm_rounds": warm,
        "child_mb_start": after_start,
        "child_mb_peak": peak,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="oar pool vs batch 调度对比")
    parser.add_argument("--folder", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--copies", type=int, default=3, help="样图复制倍数，放大批量信号")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--size", default="small", choices=("tiny", "small", "medium"))
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    folder = args.folder or (root / "_certscan_samples")
    images = _collect_images(folder, args.limit)
    payloads = [path.read_bytes() for path in images] * max(1, args.copies)
    cpu = os.cpu_count() or 4

    print(
        f"目录={folder}  唯一图={len(images)}  批量={len(payloads)}  "
        f"size={args.size}  cpu={cpu}  rounds={args.rounds}\n"
    )

    cases = [
        dict(
            label="pool/w1 (基线串行)",
            dispatch="pool",
            workers=1,
            intra_threads=None,
            image_batch=1,
        ),
        dict(
            label="pool/w4 (多进程)",
            dispatch="pool",
            workers=4,
            intra_threads=None,
            image_batch=1,
        ),
        dict(
            label=f"batch/intra={cpu}/ib=8",
            dispatch="batch",
            workers=1,
            intra_threads=cpu,
            image_batch=8,
        ),
        dict(
            label="batch/intra=4/ib=8",
            dispatch="batch",
            workers=1,
            intra_threads=4,
            image_batch=8,
        ),
        dict(
            label="batch/intra=8/ib=16",
            dispatch="batch",
            workers=1,
            intra_threads=min(8, cpu),
            image_batch=16,
        ),
    ]

    rows: list[dict] = []
    for case in cases:
        print(f"== {case['label']} ==")
        row = _bench(
            label=case["label"],
            payloads=payloads,
            rounds=max(1, args.rounds),
            size=args.size,
            dispatch=case["dispatch"],
            workers=case["workers"],
            intra_threads=case["intra_threads"],
            image_batch=case["image_batch"],
        )
        rows.append(row)
        print(
            f"  cold={row['cold_s']:.2f}s  warm={row['warm_s']:.2f}s  "
            f"per_image={row['per_image_ms']:.1f}ms  "
            f"throughput={row['throughput']:.2f} img/s"
        )
        print(
            f"  rounds={[round(x, 2) for x in row['warm_rounds']]}  "
            f"mem_child start={row['child_mb_start']:.0f} peak={row['child_mb_peak']:.0f} MiB\n"
        )

    if rows:
        baseline = rows[0]["warm_s"] or 1.0
        print("相对 pool/w1 加速比（连续识别，不含冷启动）:")
        for row in rows:
            print(f"  {row['label']:<28}  {baseline / row['warm_s']:.2f}x")


if __name__ == "__main__":
    main()
