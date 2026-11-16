"""
Nox 会话：使用 uv 后端与 PyInstaller CLI 构建多文件发行包。

用法（在项目根目录）::

    uv run --with nox nox -s exe

构建结果目录 ``dist/fx/``，其中 ``fx.exe`` 与依赖在同一文件夹；
``PaddleOCR-json_v1.4.1_windows_x64``、``poppler-24.02.0`` 及配置示例会复制到
该目录（与 exe 同级，非 PyInstaller 内嵌资源）。

应用依赖使用 ``uv sync --no-dev``，不包含 pytest 等开发依赖。
打包参数在 :data:`PYINSTALLER_BASE_ARGS` 中维护；应用图标默认取项目根 ``icon.png``（非
``.ico`` 时构建过程会通过 Pillow 转为临时 ``.ico``，构建结束即删除）。

中间产物目录（``build/``）完全交给 PyInstaller 自行管理，本文件不指定 ``--workpath``，
也不读写其中的任何资源。
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import nox

nox.options.default_venv_backend = "uv"
nox.options.reuse_existing_virtualenvs = True

ROOT = Path(__file__).resolve().parent
ENTRY_SCRIPT = ROOT / "main.py"
HOOKS_DIR = ROOT / "hooks"
APP_ICON_SOURCE = ROOT / "icon.png"
DIST_APP_NAME = "fx"
DIST_DIR = ROOT / "dist" / DIST_APP_NAME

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

# PyInstaller 命令行参数（不含 ``--icon``，图标在 :func:`_run_pyinstaller` 中按需追加）
PYINSTALLER_BASE_ARGS: tuple[str, ...] = (
    str(ENTRY_SCRIPT),
    "--name",
    DIST_APP_NAME,
    "--onedir",
    "--windowed",
    "--noconfirm",
    "--clean",
    "--additional-hooks-dir",
    str(HOOKS_DIR),
    "--collect-data",
    "docxcompose",
    "--collect-submodules",
    "PySide6",
    "--hidden-import",
    "docxcompose",
    "--hidden-import",
    "docxtpl",
    "--hidden-import",
    "sqlmodel",
    "--hidden-import",
    "pymupdf",
    "--hidden-import",
    "fitz",
    "--hidden-import",
    "mammoth",
    "--hidden-import",
    "openpyxl",
    "--hidden-import",
    "python_calamine",
    "--hidden-import",
    "win32com.client",
    "--hidden-import",
    "docx2pdf",
    "--hidden-import",
    "rapidocr",
    "--collect-data",
    "rapidocr",
)


_ICON_TO_ICO_SCRIPT = """\
from pathlib import Path
import sys

from PIL import Image

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
img = Image.open(src)
if img.mode not in ("RGBA", "LA"):
    img = img.convert("RGBA")
# Windows 图标必须是正方形：非正方形源图用透明画布居中补边，而不是拉伸变形。
side = max(img.size)
if img.size != (side, side):
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    img = canvas
sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
dst.parent.mkdir(parents=True, exist_ok=True)
img.save(dst, format="ICO", sizes=sizes)
"""


def _ensure_app_icon_ico(session: nox.Session, staging_dir: Path) -> Path | None:
    """
    返回可供 PyInstaller ``--icon`` 使用的 ``.ico`` 路径。

    源文件已是 ``.ico`` 时直接返回；否则借助 Pillow 转换到 ``staging_dir``（调用方创建的
    临时目录），从而不依赖也不污染项目内的 ``build/`` 目录。
    """
    src = APP_ICON_SOURCE
    if not src.is_file():
        session.warn(f"未找到应用图标: {src}，将跳过 --icon")
        return None
    if src.suffix.lower() == ".ico":
        session.log(f"使用 ICO 图标: {src}")
        return src.resolve()

    ico_path = staging_dir / "app_icon.ico"
    session.log(f"将 {src.name} 转为 ICO（需要 Pillow）: {ico_path}")
    session.run(
        "uv",
        "run",
        "--no-dev",
        "--with",
        "pillow",
        "python",
        "-c",
        _ICON_TO_ICO_SCRIPT,
        str(src.resolve()),
        str(ico_path),
        external=True,
    )
    if not ico_path.is_file():
        session.error(f"图标转换失败，未生成: {ico_path}")
    return ico_path.resolve()


def _pyinstaller_argv(icon_ico: Path | None) -> tuple[str, ...]:
    args = list(PYINSTALLER_BASE_ARGS)
    if icon_ico is not None:
        args.extend(["--icon", str(icon_ico)])
    return tuple(args)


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


def _run_pyinstaller(session: nox.Session) -> None:
    if not ENTRY_SCRIPT.is_file():
        session.error(f"未找到入口脚本: {ENTRY_SCRIPT}")
    # 图标转换的中间文件放在临时目录，构建结束自动清理，不在项目里留痕。
    with tempfile.TemporaryDirectory(prefix="fx-icon-") as tmp:
        icon_ico = _ensure_app_icon_ico(session, Path(tmp))
        argv = _pyinstaller_argv(icon_ico)
        session.log("PyInstaller: pyinstaller " + " ".join(argv))
        session.run(
            "uv",
            "run",
            "--no-dev",
            "--with",
            "pyinstaller>=6.11.0",
            "pyinstaller",
            *argv,
            external=True,
        )


@nox.session(name="exe")
def build_exe(session: nox.Session) -> None:
    """
    使用 PyInstaller onedir 打包，并复制外部资源到 ``dist/fx/``。

    1. ``uv sync --no-dev`` 同步运行时依赖（含 workspace ``layer``）
    2. ``uv run --no-dev --with pyinstaller pyinstaller <PYINSTALLER_ARGS>``
    3. 复制 PaddleOCR-json、poppler 与配置文件
    """
    session.run("uv", "sync", "--no-dev", "--frozen", external=True)
    _run_pyinstaller(session)
    _stage_external_assets(session)
    session.log(f"完成。运行: {DIST_DIR / 'fx.exe'}")
