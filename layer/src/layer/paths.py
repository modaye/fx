"""运行时资源与 OCR 可执行文件路径解析。"""

from __future__ import annotations

import os
import pathlib
import sys

from loguru import logger


def _paddleocr_relative_exe() -> pathlib.Path:
    """相对于资源根目录的 PaddleOCR-json 可执行文件路径。"""
    return pathlib.Path(
        "PaddleOCR-json_v1.4.1_windows_x64/PaddleOCR-json_v1.4.1/PaddleOCR-json.exe"
    )


def _oarocr_relative_candidates() -> tuple[pathlib.Path, ...]:
    """oar-ocr-json 常见相对路径（开发构建优先 release）。"""
    return (
        pathlib.Path("oar-ocr-json/target/release/oar-ocr-json.exe"),
        pathlib.Path("oar-ocr-json/target/debug/oar-ocr-json.exe"),
        pathlib.Path("oar-ocr-json.exe"),
    )


def get_runtime_root() -> pathlib.Path:
    """返回运行时资源根目录（PyInstaller 解压目录或 layer 项目根）。"""
    if hasattr(sys, "_MEIPASS"):
        return pathlib.Path(getattr(sys, "_MEIPASS"))
    pkg_dir = pathlib.Path(__file__).resolve().parent
    return pkg_dir.parent.parent


def resource_path(*parts: str) -> pathlib.Path:
    """返回 ``resources/`` 目录下资源文件的路径（若存在该约定目录）。"""
    return get_runtime_root().joinpath("resources", *parts)


def _layer_roots() -> list[pathlib.Path]:
    """用于搜索配套 exe 的根目录列表。"""
    pkg_dir = pathlib.Path(__file__).resolve().parent
    layer_project_root = pkg_dir.parent.parent
    cwd = pathlib.Path.cwd()
    roots: list[pathlib.Path] = [pkg_dir, layer_project_root, cwd]
    if getattr(sys, "frozen", False):
        roots.insert(0, pathlib.Path(sys.executable).resolve().parent)
    if hasattr(sys, "_MEIPASS"):
        roots.insert(0, pathlib.Path(getattr(sys, "_MEIPASS")))
    # 去重且保序
    seen: set[pathlib.Path] = set()
    unique: list[pathlib.Path] = []
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        unique.append(root)
    return unique


def resolve_paddleocr_exe() -> pathlib.Path:
    """
    解析 PaddleOCR-json.exe 的绝对路径（不依赖进程当前工作目录）。

    解析顺序：

    1. 环境变量 ``LAYER_PADDLEOCR_EXE`` 或 ``FX_LAYER_PADDLEOCR_EXE``；
    2. 冻结发行包可执行文件同级目录；
    3. PyInstaller ``_MEIPASS``；
    4. ``layer`` 包目录；
    5. ``layer`` 项目根目录；
    6. ``resources/`` 下的约定相对路径；
    7. 当前工作目录（兼容旧行为）。

    Returns:
        存在的可执行文件路径。

    Raises:
        FileNotFoundError: 所有候选路径均不存在。
    """
    rel = _paddleocr_relative_exe()

    for env_key in ("LAYER_PADDLEOCR_EXE", "FX_LAYER_PADDLEOCR_EXE"):
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        env_cand = pathlib.Path(raw).expanduser().resolve()
        if env_cand.is_file():
            logger.info("PaddleOCR-json（环境变量 {}）: {}", env_key, env_cand)
            return env_cand
        logger.error("环境变量 {} 指向的路径不是可执行文件: {}", env_key, env_cand)

    candidates: list[pathlib.Path] = []
    for root in _layer_roots():
        candidates.append(root / rel)
    candidates.append(resource_path(*rel.parts))

    logger.debug("PaddleOCR-json 候选路径:")
    for cand in candidates:
        ok = cand.is_file()
        logger.debug("  exists={} -> {}", ok, cand)
        if ok:
            logger.info("PaddleOCR-json（自动发现）: {}", cand)
            return cand

    lines = "\n".join(f"    - {c}" for c in candidates)
    raise FileNotFoundError(
        "未找到 PaddleOCR-json.exe（不应仅依赖当前工作目录）。\n"
        "请将 PaddleOCR-json 发行目录放到 layer 包或 layer 项目根下，或设置环境变量：\n"
        "  LAYER_PADDLEOCR_EXE 或 FX_LAYER_PADDLEOCR_EXE = exe 的完整路径\n"
        f"已尝试的路径：\n{lines}"
    )


def resolve_oarocr_exe() -> pathlib.Path:
    """
    解析 oar-ocr-json 可执行文件路径（PaddleOCR-json 兼容管道协议）。

    解析顺序：

    1. 环境变量 ``LAYER_OAROCR_EXE`` / ``FX_LAYER_OAROCR_EXE``；
    2. ``layer/oar-ocr-json/target/{release,debug}/oar-ocr-json.exe``；
    3. 各资源根下的 ``oar-ocr-json.exe``。

    Returns:
        存在的可执行文件路径。

    Raises:
        FileNotFoundError: 所有候选路径均不存在。
    """
    for env_key in ("LAYER_OAROCR_EXE", "FX_LAYER_OAROCR_EXE"):
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        env_cand = pathlib.Path(raw).expanduser().resolve()
        if env_cand.is_file():
            logger.info("oar-ocr-json（环境变量 {}）: {}", env_key, env_cand)
            return env_cand
        logger.error("环境变量 {} 指向的路径不是可执行文件: {}", env_key, env_cand)

    candidates: list[pathlib.Path] = []
    for root in _layer_roots():
        for rel in _oarocr_relative_candidates():
            candidates.append(root / rel)

    logger.debug("oar-ocr-json 候选路径:")
    for cand in candidates:
        ok = cand.is_file()
        logger.debug("  exists={} -> {}", ok, cand)
        if ok:
            logger.info("oar-ocr-json（自动发现）: {}", cand)
            return cand

    lines = "\n".join(f"    - {c}" for c in candidates)
    raise FileNotFoundError(
        "未找到 oar-ocr-json.exe。\n"
        "请先在 layer/oar-ocr-json 下执行 cargo build --release，或设置环境变量：\n"
        "  LAYER_OAROCR_EXE 或 FX_LAYER_OAROCR_EXE = exe 的完整路径\n"
        f"已尝试的路径：\n{lines}"
    )


__all__ = [
    "get_runtime_root",
    "resource_path",
    "resolve_oarocr_exe",
    "resolve_paddleocr_exe",
]
