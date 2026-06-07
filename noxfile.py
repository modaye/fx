"""
Nox 会话：使用 uv 后端构建 PyInstaller 多文件发行包。

用法（在项目根目录）::

    uv run --with nox nox -s build_exe

构建结果目录 ``dist/fx/``，其中 ``fx.exe`` 与依赖在同一文件夹；
``PaddleOCR-json_v1.4.1_windows_x64``、``poppler-24.02.0`` 及配置示例会复制到
该目录（与 exe 同级，非 PyInstaller 内嵌资源）。

应用依赖使用 ``uv sync --no-dev``，不包含 pytest 等开发依赖。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import nox

nox.options.default_venv_backend = "uv"
nox.options.reuse_existing_virtualenvs = True

ROOT = Path(__file__).resolve().parent
SPEC_FILE = ROOT / "build" / "fx.spec"
DIST_APP_NAME = "fx"
DIST_DIR = ROOT / "dist" / DIST_APP_NAME
WORK_DIR = ROOT / "build" / "pyinstaller"

# 与 fx.exe 同级的外部目录（相对路径引用，不由 PyInstaller 收集）
EXTERNAL_DIR_NAMES: tuple[str, ...] = (
    "PaddleOCR-json_v1.4.1_windows_x64",
    "poppler-24.02.0",
)

# 复制到发行目录的配置模板（存在才复制）
CONFIG_FILE_NAMES: tuple[str, ...] = (
    "config.toml.example",
    ".env.example",
    "config.toml",
    ".env",
)


def _copy_tree(session: nox.Session, src: Path, dst: Path) -> None:
    if not src.is_dir():
        session.warn(f"跳过缺失目录: {src}")
        return
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    session.log(f"已复制目录: {src.name} -> {dst}")


def _copy_file(session: nox.Session, src: Path, dst: Path) -> None:
    if not src.is_file():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    session.log(f"已复制文件: {src.name} -> {dst}")


def _stage_external_assets(session: nox.Session) -> None:
    """将 OCR / poppler 与配置文件复制到 ``dist/fx/``（与 exe 同级）。"""
    if not DIST_DIR.is_dir():
        session.error(f"未找到 PyInstaller 输出目录: {DIST_DIR}")
    for name in EXTERNAL_DIR_NAMES:
        _copy_tree(session, ROOT / name, DIST_DIR / name)
    for name in CONFIG_FILE_NAMES:
        _copy_file(session, ROOT / name, DIST_DIR / name)


@nox.session(name="exe")
def build_exe(session: nox.Session) -> None:
    """
  使用 PyInstaller onedir 打包，并复制外部资源到 ``dist/fx/``。

  1. ``uv sync --no-dev`` 同步运行时依赖（含 workspace ``layer``）
  2. ``uv run --no-dev --with pyinstaller pyinstaller ...``
  3. 复制 PaddleOCR-json、poppler 与配置文件
    """
    session.run("uv", "sync", "--no-dev", "--frozen", external=True)
    session.run(
        "uv",
        "run",
        "--no-dev",
        "--with",
        "pyinstaller>=6.11.0",
        "pyinstaller",
        str(SPEC_FILE),
        "--noconfirm",
        "--clean",
        "--distpath",
        str(ROOT / "dist"),
        "--workpath",
        str(WORK_DIR),
        external=True,
    )
    _stage_external_assets(session)
    session.log(f"完成。运行: {DIST_DIR / 'fx.exe'}")


@nox.session
def clean_build(session: nox.Session) -> None:
    """删除 ``build/pyinstaller`` 与 ``dist``。"""
    for path in (WORK_DIR, ROOT / "dist"):
        if path.exists():
            shutil.rmtree(path)
            session.log(f"已删除: {path}")
