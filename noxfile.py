"""
Nox 会话：使用 uv 后端与 PyInstaller CLI 构建多文件发行包，以及同事源码分发包。

用法（在项目根目录）::

    uv run --with nox nox -s exe
    uv run --with nox nox -s share
    uv run --with nox nox -s share -- --build-ocr

``exe`` 的结果目录是 ``dist/fx/``。``fx.exe`` 与依赖在同一文件夹；
``oar-ocr-json.exe``（及同目录非空 DLL）、``poppler-24.02.0`` 及配置示例会复制到
该目录（与 exe 同级，非 PyInstaller 内嵌资源）。

``share`` 把源码、``runtime/oar-ocr-json`` 和 poppler 打成 ``dist/fx-share-<时间>.zip``，
发给不编译 Rust 的同事。Cargo 中间目录 ``build/oar-ocr-json`` 不进入压缩包。

应用依赖使用 ``uv sync --no-dev``，不包含 pytest 等开发依赖。
打包参数在 :data:`PYINSTALLER_BASE_ARGS` 中维护；应用图标默认取项目根 ``icon.png``（非
``.ico`` 时构建过程会通过 Pillow 转为临时 ``.ico``，构建结束即删除）。

PyInstaller 的工作目录仍由它自己管理（默认 ``build/``）。OCR 的 Cargo 输出
单独放在 ``build/oar-ocr-json``，见 ``layer/oar-ocr-json/.cargo/config.toml``。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime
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
EXTERNAL_DIR_NAMES: tuple[str, ...] = ("poppler-24.02.0",)

# Cargo release 与同步后的运行时。release 优先用迁出 layer 之后的新路径。
OAR_RELEASE_CANDIDATES: tuple[Path, ...] = (
    ROOT / "build" / "oar-ocr-json" / "release",
    ROOT / "layer" / "oar-ocr-json" / "target" / "release",
)
OAR_RUNTIME_DIR = ROOT / "runtime" / "oar-ocr-json"
OAR_CRATE_MANIFEST = ROOT / "layer" / "oar-ocr-json" / "Cargo.toml"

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
    "fx",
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
    "--collect-all",
    "cadcore",
    "--collect-all",
    "cad_editor",
    "--hidden-import",
    "cadcore",
    "--hidden-import",
    "cad_editor",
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


def _import_share_bundle():
    """延迟导入，避免 nox 收集会话时依赖脚本包的副作用。"""
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from scripts.share_bundle import ColleagueShareArchive, OarRuntimeSync

    return ColleagueShareArchive, OarRuntimeSync


def _oar_release_dir() -> Path | None:
    """返回已有 ``oar-ocr-json.exe`` 的 Cargo release 目录。"""
    for directory in OAR_RELEASE_CANDIDATES:
        if (directory / "oar-ocr-json.exe").is_file():
            return directory
    return None


def _sync_oar_runtime(session: nox.Session) -> Path:
    """把 Cargo release 里的 exe 与非空 DLL 同步到 ``runtime/oar-ocr-json``。"""
    _, runtime_sync_type = _import_share_bundle()
    release = _oar_release_dir()
    if release is not None:
        runtime_sync_type().sync(release, OAR_RUNTIME_DIR)
        session.log(f"已同步 OCR 运行时: {release} -> {OAR_RUNTIME_DIR}")
    return OAR_RUNTIME_DIR


def _stage_oar_runtime(session: nox.Session) -> None:
    """把已构建的 oar-ocr-json 及其同目录 DLL 放到 ``dist/fx/``。"""
    runtime = _sync_oar_runtime(session)
    exe = runtime / "oar-ocr-json.exe"
    if not exe.is_file():
        session.warn(
            "未找到 oar-ocr-json.exe，发行包将无法做 OCR。"
            "请先在 layer/oar-ocr-json 执行 cargo build --release，"
            "或执行 nox -s share -- --build-ocr。"
        )
        return
    _copy_file(session, exe, DIST_DIR / exe.name)
    for dll in sorted(runtime.glob("*.dll")):
        if dll.stat().st_size <= 0:
            continue
        _copy_file(session, dll, DIST_DIR / dll.name)


def _stage_external_assets(session: nox.Session) -> None:
    """将 oar-ocr-json、poppler 与配置文件复制到 ``dist/fx/``（与 exe 同级）。"""
    if not DIST_DIR.is_dir():
        session.error(f"未找到 PyInstaller 输出目录: {DIST_DIR}")
    _stage_oar_runtime(session)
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
    3. 复制 oar-ocr-json、poppler 与配置文件
    """
    session.run("uv", "sync", "--no-dev", "--frozen", external=True)
    _run_pyinstaller(session)
    _stage_external_assets(session)
    session.log(f"完成。运行: {DIST_DIR / 'fx.exe'}")


@nox.session(name="share")
def share_with_colleagues(session: nox.Session) -> None:
    """打包源码与运行资源，生成可发给同事的 zip。

    默认使用已经编好的 Cargo release，并先同步到 ``runtime/oar-ocr-json``。
    传入 ``--build-ocr`` 时会先 ``cargo build --release``。

    压缩包在 ``dist/fx-share-<时间>.zip``。不含虚拟环境、Cargo 中间文件和本地密钥。
    """
    unknown = [arg for arg in session.posargs if arg != "--build-ocr"]
    if unknown:
        session.error("无法识别的参数: " + " ".join(unknown) + "。仅支持 --build-ocr")
    if "--build-ocr" in session.posargs:
        session.log("编译 oar-ocr-json release")
        session.run(
            "cargo",
            "build",
            "--release",
            "--manifest-path",
            str(OAR_CRATE_MANIFEST),
            external=True,
        )

    archive_type, runtime_sync_type = _import_share_bundle()
    release = _oar_release_dir()
    exe = OAR_RUNTIME_DIR / "oar-ocr-json.exe"
    if release is not None:
        runtime_sync_type().sync(release, OAR_RUNTIME_DIR)
        session.log(f"已同步 OCR 运行时: {release} -> {OAR_RUNTIME_DIR}")
    elif not exe.is_file():
        session.error(
            "未找到 oar-ocr-json.exe。请先 cargo build --release，"
            "或执行 nox -s share -- --build-ocr。"
        )

    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    destination = ROOT / "dist" / f"fx-share-{stamp}.zip"
    written = archive_type(ROOT).write(destination)
    session.log(f"同事分发包: {written}")
