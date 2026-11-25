"""运行时资源与 OCR 可执行文件路径解析。"""

from __future__ import annotations

import os
import pathlib
import sys
from collections.abc import Sequence

from loguru import logger

_EXE_NAME = "oar-ocr-json.exe"


def layer_project_root() -> pathlib.Path:
    """返回 ``layer`` 项目根（包含 ``pyproject.toml`` 的目录）。"""
    return pathlib.Path(__file__).resolve().parents[2]


def oarocr_candidate_paths(
    workspace_root: pathlib.Path,
    layer_root: pathlib.Path,
    extra_roots: Sequence[pathlib.Path] = (),
) -> list[pathlib.Path]:
    """按查找优先级列出 oar-ocr-json 可执行文件。

    本机 Cargo 产物优先于已同步的 ``runtime/``，这样重新编译后不用先打包
    也会用到新的 exe。同事机器上没有 ``build/``，会落到 ``runtime/``。
    """
    ordered = [
        workspace_root / "build" / "oar-ocr-json" / "release" / _EXE_NAME,
        workspace_root / "build" / "oar-ocr-json" / "debug" / _EXE_NAME,
        layer_root / "oar-ocr-json" / "target" / "release" / _EXE_NAME,
        layer_root / "oar-ocr-json" / "target" / "debug" / _EXE_NAME,
        workspace_root / "runtime" / "oar-ocr-json" / _EXE_NAME,
    ]
    for root in extra_roots:
        ordered.append(root / "runtime" / "oar-ocr-json" / _EXE_NAME)
        ordered.append(root / _EXE_NAME)
    return _unique_paths(ordered)


def first_existing_file(candidates: Sequence[pathlib.Path]) -> pathlib.Path | None:
    """返回候选列表中第一个真实存在的文件。"""
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _unique_paths(paths: Sequence[pathlib.Path]) -> list[pathlib.Path]:
    seen: set[pathlib.Path] = set()
    unique: list[pathlib.Path] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        unique.append(path)
    return unique


def get_runtime_root() -> pathlib.Path:
    """返回运行时资源根目录（PyInstaller 解压目录或 layer 项目根）。"""
    if hasattr(sys, "_MEIPASS"):
        return pathlib.Path(getattr(sys, "_MEIPASS"))
    return layer_project_root()


def resource_path(*parts: str) -> pathlib.Path:
    """返回 ``resources/`` 目录下资源文件的路径（若存在该约定目录）。"""
    return get_runtime_root().joinpath("resources", *parts)


def _search_roots() -> list[pathlib.Path]:
    """除仓库根以外、还要单独找 exe 的目录（当前目录、冻结包目录）。"""
    roots: list[pathlib.Path] = [pathlib.Path.cwd()]
    if getattr(sys, "frozen", False):
        roots.insert(0, pathlib.Path(sys.executable).resolve().parent)
    if hasattr(sys, "_MEIPASS"):
        roots.insert(0, pathlib.Path(getattr(sys, "_MEIPASS")))
    return _unique_paths(roots)


def resolve_oarocr_exe() -> pathlib.Path:
    """
    解析 oar-ocr-json 可执行文件路径（stdin/stdout JSON 管道协议）。

    解析顺序：

    1. 环境变量 ``LAYER_OAROCR_EXE`` / ``FX_LAYER_OAROCR_EXE``；
    2. ``build/oar-ocr-json/{release,debug}/oar-ocr-json.exe``；
    3. 旧布局 ``layer/oar-ocr-json/target/{release,debug}/``；
    4. ``runtime/oar-ocr-json/oar-ocr-json.exe``（同事分发包）；
    5. 冻结程序同目录下的 ``oar-ocr-json.exe``。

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

    layer_root = layer_project_root()
    candidates = oarocr_candidate_paths(layer_root.parent, layer_root, _search_roots())

    logger.debug("oar-ocr-json 候选路径:")
    found = first_existing_file(candidates)
    for cand in candidates:
        logger.debug("  exists={} -> {}", cand.is_file(), cand)
    if found is not None:
        logger.info("oar-ocr-json（自动发现）: {}", found)
        return found

    lines = "\n".join(f"    - {c}" for c in candidates)
    raise FileNotFoundError(
        "未找到 oar-ocr-json.exe。\n"
        "请在 layer/oar-ocr-json 下执行 cargo build --release（产物在 build/oar-ocr-json/release），\n"
        "或执行 uv run --with nox nox -s share 同步到 runtime/oar-ocr-json 并打同事包。\n"
        "也可以设置环境变量 LAYER_OAROCR_EXE 或 FX_LAYER_OAROCR_EXE 为 exe 的完整路径。\n"
        f"已尝试的路径：\n{lines}"
    )


__all__ = [
    "first_existing_file",
    "get_runtime_root",
    "layer_project_root",
    "oarocr_candidate_paths",
    "resource_path",
    "resolve_oarocr_exe",
]
