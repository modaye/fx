"""运行时资源与 PaddleOCR-json 可执行文件路径解析。"""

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


def get_runtime_root() -> pathlib.Path:
    """返回运行时资源根目录（PyInstaller 解压目录或 layer 项目根）。"""
    if hasattr(sys, "_MEIPASS"):
        return pathlib.Path(getattr(sys, "_MEIPASS"))
    pkg_dir = pathlib.Path(__file__).resolve().parent
    return pkg_dir.parent.parent


def resource_path(*parts: str) -> pathlib.Path:
    """返回 ``resources/`` 目录下资源文件的路径（若存在该约定目录）。"""
    return get_runtime_root().joinpath("resources", *parts)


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

    if getattr(sys, "frozen", False):
        exe_dir = pathlib.Path(sys.executable).resolve().parent
        exe_cand = exe_dir / rel
        if exe_cand.is_file():
            logger.info("PaddleOCR-json（exe 同级目录）: {}", exe_cand)
            return exe_cand
        logger.debug("exe 同级未找到 PaddleOCR-json: {}", exe_cand)

    if hasattr(sys, "_MEIPASS"):
        bundle_cand = pathlib.Path(getattr(sys, "_MEIPASS")) / rel
        if bundle_cand.is_file():
            logger.info("PaddleOCR-json（打包资源 _MEIPASS）: {}", bundle_cand)
            return bundle_cand
        logger.warning("打包模式下未在 _MEIPASS 找到 PaddleOCR-json.exe：{}", bundle_cand)

    for env_key in ("LAYER_PADDLEOCR_EXE", "FX_LAYER_PADDLEOCR_EXE"):
        raw = (os.environ.get(env_key) or "").strip()
        if not raw:
            continue
        env_cand = pathlib.Path(raw).expanduser().resolve()
        if env_cand.is_file():
            logger.info("PaddleOCR-json（环境变量 {}）: {}", env_key, env_cand)
            return env_cand
        logger.error("环境变量 {} 指向的路径不是可执行文件: {}", env_key, env_cand)

    pkg_dir = pathlib.Path(__file__).resolve().parent
    layer_project_root = pkg_dir.parent.parent
    cwd = pathlib.Path.cwd()
    exe_dir = (
        pathlib.Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else None
    )
    candidates: list[pathlib.Path] = []
    if exe_dir is not None:
        candidates.append(exe_dir / rel)
    candidates.extend(
        [
            pkg_dir / rel,
            layer_project_root / rel,
            resource_path(*rel.parts),
            cwd / rel,
        ],
    )

    logger.debug("PaddleOCR-json 候选路径（layer 包目录={}）:", pkg_dir)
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


__all__ = [
    "get_runtime_root",
    "resource_path",
    "resolve_paddleocr_exe",
]
