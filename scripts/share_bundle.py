"""把源码和同事运行所需资源打成 zip。

Cargo 的 ``target`` / ``build`` 中间文件不进入压缩包。OCR 只携带
``runtime/oar-ocr-json`` 里的可执行文件，以及同目录下非空 DLL。
"""

from __future__ import annotations

import argparse
import os
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from layer.paths import system_directml_path


@dataclass(frozen=True)
class ShareLayout:
    """同事分发包要带走的目录与文件。"""

    source_dirs: tuple[str, ...] = (
        "src",
        "tests",
        "scripts",
        "hooks",
        "docs",
        "layer",
        "fx-license",
        "fx-certscan",
        "fx-docxtpl",
        "thirdparty",
    )
    """要带走的目录。``thirdparty`` 是 pyproject 里 path 依赖的预编译 wheel，
    缺了它 ``uv sync`` 会直接失败。"""
    resource_dirs: tuple[str, ...] = (
        "runtime/oar-ocr-json",
        "poppler-24.02.0",
    )
    root_files: tuple[str, ...] = (
        "main.py",
        "pyproject.toml",
        "uv.lock",
        "noxfile.py",
        "icon.png",
        "config.toml.example",
        ".env.example",
        ".python-version",
        ".gitignore",
        "README.md",
        "export_soft_copyright_source.py",
        "make_cert_samples.py",
    )
    required_root_files: tuple[str, ...] = ("main.py", "pyproject.toml", "uv.lock")
    excluded_dir_names: frozenset[str] = frozenset(
        {
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            ".mypy_cache",
            ".git",
            ".venv",
            "venv",
            "target",
            "build",
        }
    )
    excluded_suffixes: frozenset[str] = frozenset({".pyc", ".pyo", ".pdb"})
    # 只按文件名排除密钥。Cargo 的 ``.cargo/config.toml`` 不在此列，
    # 仓库根的 ``config.toml`` 本来就不在打包清单里。
    excluded_file_names: frozenset[str] = frozenset({".env"})


class OarRuntimeSync:
    """把 Cargo release 目录中的可执行文件同步到 ``runtime/oar-ocr-json``。"""

    EXE_NAME = "oar-ocr-json.exe"

    def sync(self, release_dir: Path, runtime_dir: Path) -> Path:
        """复制 exe 与非空 DLL，并清掉运行时目录里过期的 exe / DLL / PDB。

        Args:
            release_dir: ``cargo build --release`` 的输出目录。
            runtime_dir: 同事包与开发机共用的运行时目录。

        Returns:
            ``runtime_dir``。

        Raises:
            FileNotFoundError: release 目录里没有可执行文件。
        """
        release_dir = release_dir.resolve()
        runtime_dir = runtime_dir.resolve()
        exe = release_dir / self.EXE_NAME
        if not exe.is_file():
            raise FileNotFoundError(f"release 目录缺少 {self.EXE_NAME}: {release_dir}")

        runtime_dir.mkdir(parents=True, exist_ok=True)
        wanted = {exe.name}
        self._copy_runtime_file(exe, runtime_dir / exe.name)
        for dll in sorted(release_dir.glob("*.dll")):
            if not dll.is_file():
                continue
            if not dll.exists() or dll.stat().st_size <= 0:
                # 空文件或断开的链接不能带进运行时：它会挡住系统库。
                # DirectML 可用 ort 缓存或系统自带的那份补上。
                donor = system_directml_path() if dll.name.lower() == "directml.dll" else None
                if donor is None:
                    print(f"跳过空 DLL（避免挡住系统库）: {dll}", file=sys.stderr)
                    continue
                print(f"release 里的 {dll.name} 是空文件，改用系统库: {donor}", file=sys.stderr)
                self._copy_runtime_file(donor, runtime_dir / dll.name)
                wanted.add(dll.name)
                continue
            self._copy_runtime_file(dll, runtime_dir / dll.name)
            wanted.add(dll.name)

        for existing in runtime_dir.iterdir():
            if not existing.is_file():
                continue
            if existing.suffix.lower() not in {".exe", ".dll", ".pdb"}:
                continue
            if existing.name not in wanted:
                existing.unlink()
        return runtime_dir

    @staticmethod
    def _copy_runtime_file(src: Path, dst: Path) -> None:
        dst.write_bytes(src.read_bytes())
        # 保留修改时间，便于核对是否同步过最新构建。
        os.utime(dst, (src.stat().st_atime, src.stat().st_mtime))


class ColleagueShareArchive:
    """生成发给同事的源码与资源压缩包。"""

    ARCHIVE_ROOT = "fx"
    INSTRUCTIONS = """\
这是 fx 的源码与运行资源包。
不含虚拟环境、Cargo 编译缓存，也不含本机 .env / config.toml。

1. 安装 Python 3.13 与 uv
2. 在本目录执行：uv sync
3. 启动：uv run fx

OCR 程序在 runtime/oar-ocr-json/oar-ocr-json.exe。
PDF 工具在 poppler-24.02.0。
需要本地配置时，复制 .env.example 为 .env 后再填写。
"""

    def __init__(self, project_root: Path, layout: ShareLayout | None = None) -> None:
        """绑定要打包的仓库根目录。"""
        self.project_root = project_root.resolve()
        self.layout = layout or ShareLayout()

    def iter_members(self) -> Iterator[tuple[Path, str]]:
        """产出 ``(磁盘路径, zip 内路径)``，跳过缓存、密钥和编译中间文件。"""
        self._ensure_ready()
        for name in self.layout.root_files:
            path = self.project_root / name
            if path.is_file():
                yield path, self._arcname(Path(name))
        for name in (*self.layout.source_dirs, *self.layout.resource_dirs):
            root = self.project_root / name
            for path in self._walk_files(root):
                relative = path.relative_to(self.project_root)
                yield path, self._arcname(relative)

    def write(self, destination: Path) -> Path:
        """写出 zip。目标的父目录不存在时会创建。

        Returns:
            写出的 zip 路径。
        """
        self._ensure_ready()
        destination = destination.resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(self._arcname(Path("同事使用说明.txt")), self.INSTRUCTIONS)
            for path, arcname in self.iter_members():
                archive.write(path, arcname=arcname)
        return destination

    def _ensure_ready(self) -> None:
        missing: list[str] = []
        for name in self.layout.required_root_files:
            if not (self.project_root / name).is_file():
                missing.append(name)
        for name in self.layout.source_dirs:
            if not (self.project_root / name).is_dir():
                missing.append(name + "/")
        exe = self.project_root / "runtime" / "oar-ocr-json" / OarRuntimeSync.EXE_NAME
        if not exe.is_file():
            missing.append(str(exe.relative_to(self.project_root)))
        poppler = self.project_root / "poppler-24.02.0"
        if not poppler.is_dir():
            missing.append("poppler-24.02.0/")
        if missing:
            lines = "\n".join(f"  - {item}" for item in missing)
            raise FileNotFoundError(f"同事分发包缺少必要内容:\n{lines}")

    def _walk_files(self, directory: Path) -> Iterator[Path]:
        for dirpath, dirnames, filenames in os.walk(directory):
            dirnames[:] = sorted(
                name
                for name in dirnames
                if name not in self.layout.excluded_dir_names and not name.endswith(".egg-info")
            )
            for name in sorted(filenames):
                if name in self.layout.excluded_file_names:
                    continue
                path = Path(dirpath) / name
                if path.suffix.lower() in self.layout.excluded_suffixes:
                    continue
                yield path

    def _arcname(self, relative: Path) -> str:
        return "/".join((self.ARCHIVE_ROOT, *relative.parts))


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="同步 OCR 运行时，或打包同事分发包")
    sub = parser.add_subparsers(dest="command", required=True)

    stage = sub.add_parser("stage", help="把 Cargo release 的 exe 与 DLL 复制到 runtime")
    stage.add_argument("--release", type=Path, required=True)
    stage.add_argument("--runtime", type=Path, default=None)

    pack = sub.add_parser("pack", help="打包源码与资源")
    pack.add_argument("--output", type=Path, required=True)
    pack.add_argument("--project-root", type=Path, default=None)
    pack.add_argument(
        "--release",
        type=Path,
        default=None,
        help="若提供，打包前先把该 release 目录同步到 runtime",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口。成功返回 0。"""
    args = _build_parser().parse_args(argv)
    root = (args.project_root if getattr(args, "project_root", None) else _project_root()).resolve()
    runtime = args.runtime if getattr(args, "runtime", None) else root / "runtime" / "oar-ocr-json"
    try:
        if args.command == "stage":
            OarRuntimeSync().sync(args.release, runtime)
            print(runtime)
            return 0
        if args.release is not None:
            OarRuntimeSync().sync(args.release, runtime)
        written = ColleagueShareArchive(root).write(args.output)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
