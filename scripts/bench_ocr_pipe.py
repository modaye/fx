"""对比 PaddleOCR-json 与 oar-ocr-json 常驻管道的识别速度。

用法（在仓库根目录）::

    uv run python scripts/bench_ocr_pipe.py
    uv run python scripts/bench_ocr_pipe.py --repeats 5 --size small
"""

from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path

from layer.ocr.ppocr_api import GetOcrApi
from layer.paths import resolve_oarocr_exe, resolve_paddleocr_exe


def _sample_images(root: Path) -> list[Path]:
    """收集证件样例图，按文件名排序。"""
    samples = root / "_certscan_samples"
    files = sorted(
        p
        for p in samples.iterdir()
        if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    )
    if not files:
        raise FileNotFoundError(f"未找到样例图: {samples}")
    return files


def _bench_engine(label: str, engine, images: list[Path], repeats: int) -> dict:
    """对已初始化引擎做 warmup + 计时。"""
    # 热身：排除首次图解码/ORT 图编译抖动
    engine.run(str(images[0]))

    per_image: list[float] = []
    texts_total = 0
    for _ in range(repeats):
        for image in images:
            started = time.perf_counter()
            result = engine.run(str(image))
            elapsed = time.perf_counter() - started
            per_image.append(elapsed)
            data = result.get("data")
            if isinstance(data, list):
                texts_total += len(data)

    return {
        "label": label,
        "n": len(per_image),
        "mean_ms": statistics.mean(per_image) * 1000,
        "median_ms": statistics.median(per_image) * 1000,
        "p95_ms": statistics.quantiles(per_image, n=20)[-1] * 1000
        if len(per_image) >= 20
        else max(per_image) * 1000,
        "total_s": sum(per_image),
        "avg_lines": texts_total / len(per_image),
    }


def _print_row(row: dict) -> None:
    print(
        f"{row['label']:<18} "
        f"mean={row['mean_ms']:7.1f} ms  "
        f"median={row['median_ms']:7.1f} ms  "
        f"p95={row['p95_ms']:7.1f} ms  "
        f"total={row['total_s']:6.2f}s  "
        f"avg_lines={row['avg_lines']:.1f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="PaddleOCR-json vs oar-ocr-json 速度对比")
    parser.add_argument("--repeats", type=int, default=3, help="整组样例重复次数")
    parser.add_argument(
        "--size",
        default="small",
        choices=("tiny", "small", "medium"),
        help="oar-ocr-json 模型尺寸",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="只取前 N 张样例（0=全部）",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    images = _sample_images(root)
    if args.limit > 0:
        images = images[: args.limit]

    print(f"样例数={len(images)}  repeats={args.repeats}  oar_size={args.size}")
    print("图片:")
    for path in images:
        print(f"  - {path.name}")

    paddle_exe = resolve_paddleocr_exe()
    oar_exe = resolve_oarocr_exe()
    print(f"\nPaddleOCR-json: {paddle_exe}")
    print(f"oar-ocr-json:   {oar_exe}")

    print("\n启动 PaddleOCR-json ...")
    t0 = time.perf_counter()
    paddle = GetOcrApi(str(paddle_exe))
    paddle_init = time.perf_counter() - t0
    print(f"  init={paddle_init:.2f}s")

    print("启动 oar-ocr-json ...")
    t0 = time.perf_counter()
    oar = GetOcrApi(str(oar_exe), extraArgs=[args.size])
    oar_init = time.perf_counter() - t0
    print(f"  init={oar_init:.2f}s")

    print("\n推理（含 warmup，不计 warmup）:")
    paddle_row = _bench_engine("paddle", paddle, images, args.repeats)
    oar_row = _bench_engine(f"oar/{args.size}", oar, images, args.repeats)
    _print_row(paddle_row)
    _print_row(oar_row)

    ratio = paddle_row["mean_ms"] / oar_row["mean_ms"] if oar_row["mean_ms"] else float("inf")
    faster = "oar" if ratio > 1 else "paddle"
    print(
        f"\n相对速度: oar mean 约为 paddle 的 {oar_row['mean_ms'] / paddle_row['mean_ms']:.2f}x "
        f"（{faster} 更快，paddle/oar mean 比 = {ratio:.2f}）"
    )
    print(
        f"冷启动: paddle={paddle_init:.2f}s  oar={oar_init:.2f}s  "
        f"（oar/paddle = {oar_init / paddle_init:.2f}x）"
    )

    paddle.exit()
    oar.exit()


if __name__ == "__main__":
    main()
