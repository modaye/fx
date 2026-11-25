"""大规模对比 oar tiny / small / medium：速度与识别文本一致性。

用法（仓库根目录）::

    uv run python scripts/bench_ocr_models.py
    uv run python scripts/bench_ocr_models.py --folder D:/证件样例 --limit 50
    uv run python scripts/bench_ocr_models.py --sizes tiny,small --repeats 1

输出每位模型的耗时，以及相对「均衡(small)」的行文本重合率（粗略准确率代理）。
若仓库内有 ``_certscan_samples``，未指定 ``--folder`` 时自动使用。
"""

from __future__ import annotations

import argparse
import statistics
import time
from collections.abc import Iterable
from pathlib import Path

from layer.ocr.ppocr_api import GetOcrApi
from layer.paths import resolve_oarocr_exe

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


def _texts_from_result(result: object) -> tuple[str, ...]:
    if not isinstance(result, dict):
        return ()
    data = result.get("data")
    if not isinstance(data, list):
        return ()
    out: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if text:
            out.append(text)
    return tuple(out)


def _jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    left = {x for x in a if x}
    right = {x for x in b if x}
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def _run_size(size: str, images: list[Path], repeats: int) -> dict:
    exe = resolve_oarocr_exe()
    if exe is None:
        raise FileNotFoundError("找不到 oar-ocr-json 可执行文件")
    engine = GetOcrApi(str(exe), extraArgs=[size])
    try:
        engine.run(str(images[0]))
        timings: list[float] = []
        texts_by_image: list[tuple[str, ...]] = []
        for _ in range(repeats):
            texts_by_image = []
            for image in images:
                started = time.perf_counter()
                result = engine.run(str(image))
                timings.append(time.perf_counter() - started)
                texts_by_image.append(_texts_from_result(result))
        return {
            "size": size,
            "mean_ms": statistics.mean(timings) * 1000,
            "median_ms": statistics.median(timings) * 1000,
            "total_s": sum(timings),
            "texts": texts_by_image,
            "avg_lines": statistics.mean(len(t) for t in texts_by_image) if texts_by_image else 0.0,
        }
    finally:
        engine.exit()


def main() -> None:
    parser = argparse.ArgumentParser(description="对比 oar OCR 各尺寸速度与文本一致性")
    parser.add_argument("--folder", type=Path, default=None, help="样例图片目录")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少张（0=全部）")
    parser.add_argument("--repeats", type=int, default=1, help="整组重复次数（计时用）")
    parser.add_argument(
        "--sizes",
        default="tiny,small,medium",
        help="逗号分隔的尺寸列表，默认 tiny,small,medium",
    )
    parser.add_argument(
        "--baseline",
        default="small",
        help="作为准确率参照的尺寸（默认 small）",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    folder = args.folder or (root / "_certscan_samples")
    images = _collect_images(folder, args.limit)
    sizes = [part.strip() for part in str(args.sizes).split(",") if part.strip()]
    print(f"目录={folder}  图片={len(images)}  repeats={args.repeats}  sizes={sizes}")

    rows: dict[str, dict] = {}
    for size in sizes:
        print(f"\n== 运行 {size} ==")
        row = _run_size(size, images, max(1, args.repeats))
        rows[size] = row
        print(
            f"  mean={row['mean_ms']:.1f} ms  median={row['median_ms']:.1f} ms  "
            f"total={row['total_s']:.2f}s  avg_lines={row['avg_lines']:.1f}"
        )

    baseline = args.baseline if args.baseline in rows else (sizes[0] if sizes else "")
    if baseline and baseline in rows:
        base_texts = rows[baseline]["texts"]
        print(f"\n相对「{baseline}」的文本 Jaccard（逐图平均）:")
        for size, row in rows.items():
            if size == baseline:
                print(f"  {size:<8} 1.000  (baseline)")
                continue
            scores = [
                _jaccard(base_texts[i], row["texts"][i])
                for i in range(min(len(base_texts), len(row["texts"])))
            ]
            mean = statistics.mean(scores) if scores else 0.0
            print(f"  {size:<8} {mean:.3f}")


if __name__ == "__main__":
    main()
