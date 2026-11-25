"""对比 oar OCR worker 池：冷启动、连续识别耗时与内存。

要点：oar-ocr-json **不是每张图都冷启动**。池在首次识别时拉起 N 个常驻子进程，
之后连续识别只是向已就绪的管道送图。本脚本会分开打印：

- ``cold_start_s``：首次建池 + 首张热身
- ``warm_batch_s``：池已就绪后整批识别（可多轮取平均）
- 内存：本进程 RSS + oar 子进程 RSS 合计

用法::

    uv run python scripts/bench_ocr_workers.py
    uv run python scripts/bench_ocr_workers.py --workers 1,2,4 --rounds 3 --size small
"""

from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path

import psutil

from layer.ocr import engine as ocr_engine
from layer.ocr.engine import configure_ocr, get_oar_pool, ocr_many, reset_ocr_engines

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


def _rss_mb() -> tuple[float, float, int]:
    """返回 ``(本进程 RSS MiB, 子进程 RSS 合计 MiB, 子进程数)``。"""
    proc = psutil.Process()
    self_rss = proc.memory_info().rss / (1024 * 1024)
    children = proc.children(recursive=True)
    child_rss = 0.0
    for child in children:
        try:
            child_rss += child.memory_info().rss / (1024 * 1024)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return self_rss, child_rss, len(children)


def _bench(workers: int, payloads: list[bytes], rounds: int, size: str) -> dict:
    reset_ocr_engines()
    configure_ocr(backend="oar", oar_size=size, workers=workers)

    before_self, before_child, before_n = _rss_mb()

    # —— 冷启动：建池 + 首张（管道就绪）——
    cold_started = time.perf_counter()
    with ocr_engine.lock:
        pool = get_oar_pool()
    assert pool.worker_count == workers
    ocr_many(payloads[:1], max_workers=workers)
    cold_s = time.perf_counter() - cold_started

    after_start_self, after_start_child, after_start_n = _rss_mb()

    # —— 连续识别：池保持存活，多轮整批 ——
    warm_totals: list[float] = []
    peak_child = after_start_child
    for _ in range(rounds):
        started = time.perf_counter()
        rows = ocr_many(payloads, max_workers=workers)
        warm_totals.append(time.perf_counter() - started)
        assert len(rows) == len(payloads)
        _self, child, _n = _rss_mb()
        peak_child = max(peak_child, child)

    after_self, after_child, after_n = _rss_mb()
    reset_ocr_engines()

    warm_mean = statistics.mean(warm_totals)
    return {
        "workers": workers,
        "cold_start_s": cold_s,
        "warm_batch_s": warm_mean,
        "warm_per_image_ms": warm_mean / len(payloads) * 1000,
        "throughput": len(payloads) / warm_mean if warm_mean else 0.0,
        "rss_before_self_mb": before_self,
        "rss_before_child_mb": before_child,
        "rss_after_start_self_mb": after_start_self,
        "rss_after_start_child_mb": after_start_child,
        "rss_after_warm_self_mb": after_self,
        "rss_after_warm_child_mb": after_child,
        "rss_peak_child_mb": peak_child,
        "child_procs_start": after_start_n,
        "child_procs_before": before_n,
        "child_procs_after": after_n,
        "warm_rounds": list(warm_totals),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="oar OCR 多 worker：冷启动 / 连续识别 / 内存")
    parser.add_argument("--folder", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--rounds", type=int, default=3, help="池就绪后连续整批轮数")
    parser.add_argument("--size", default="small", choices=("tiny", "small", "medium"))
    parser.add_argument("--workers", default="1,2,4", help="逗号分隔的 worker 数")
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    folder = args.folder or (root / "_certscan_samples")
    images = _collect_images(folder, args.limit)
    payloads = [path.read_bytes() for path in images]
    worker_list = [max(1, int(part.strip())) for part in str(args.workers).split(",") if part.strip()]

    print("说明: oar worker 为常驻子进程；冷启动只发生在建池时，连续识别不重拉引擎。")
    print(f"目录={folder}  图片={len(images)}  size={args.size}  warm_rounds={args.rounds}")
    print(f"workers={worker_list}\n")

    rows: list[dict] = []
    for count in worker_list:
        print(f"== workers={count} ==")
        row = _bench(count, payloads, max(1, args.rounds), args.size)
        rows.append(row)
        print(
            f"  cold_start={row['cold_start_s']:.2f}s  "
            f"(建池+首张热身；子进程={row['child_procs_start']})"
        )
        print(
            f"  warm_batch={row['warm_batch_s']:.2f}s  "
            f"per_image={row['warm_per_image_ms']:.1f} ms  "
            f"throughput={row['throughput']:.2f} img/s"
        )
        print(
            f"  warm_rounds_s={[round(x, 2) for x in row['warm_rounds']]}  "
            f"(应接近，说明未反复冷启动)"
        )
        print(
            f"  mem: before child={row['rss_before_child_mb']:.0f} MiB → "
            f"after_start child={row['rss_after_start_child_mb']:.0f} MiB → "
            f"warm peak child={row['rss_peak_child_mb']:.0f} MiB  "
            f"(self {row['rss_after_warm_self_mb']:.0f} MiB)"
        )
        print()

    if rows:
        baseline = rows[0]["warm_batch_s"] or 1.0
        print("相对 workers=首项 的连续识别加速比（不含冷启动）:")
        for row in rows:
            speedup = baseline / row["warm_batch_s"] if row["warm_batch_s"] else 0.0
            print(f"  workers={row['workers']:<2}  {speedup:.2f}x")


if __name__ == "__main__":
    main()
