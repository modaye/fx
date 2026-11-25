#!/usr/bin/env python3
"""整理软件著作权申请所需的源代码前后各 1500 行。

按常见软著要求：
- 汇总项目主源码（默认 ``src/fx`` 下的 ``.py`` 文件）
- 去掉空行后顺序拼接
- 分别输出前 1500 行、后 1500 行到记事本可打开的 ``.txt`` 文件
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


# 默认每个片段行数（软著常见要求）
DEFAULT_LINE_COUNT = 1500

# 默认扫描的源码根目录（相对仓库根）
DEFAULT_SOURCE_ROOTS = ("src/fx",)

# 参与汇总的源码扩展名
SOURCE_SUFFIXES = {".py"}

# 排除目录名（避免把缓存、虚拟环境等拼进申请材料）
EXCLUDED_DIR_NAMES = {
    "__pycache__",
    ".git",
    ".venv",
    "venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}


class SoftCopyrightSourceExporter:
    """将项目源码整理为软著申请用的前/后固定行数文本。"""

    def __init__(
        self,
        project_root: Path,
        source_roots: tuple[str, ...] = DEFAULT_SOURCE_ROOTS,
        line_count: int = DEFAULT_LINE_COUNT,
        output_dir: Path | None = None,
        open_in_notepad: bool = True,
    ) -> None:
        """初始化导出器。

        Args:
            project_root: 仓库根目录。
            source_roots: 相对根目录的源码扫描路径。
            line_count: 前/后各截取的行数。
            output_dir: 输出目录；默认写到仓库根目录。
            open_in_notepad: 是否用系统记事本打开结果文件。
        """
        self.project_root = project_root.resolve()
        self.source_roots = source_roots
        self.line_count = line_count
        self.output_dir = (output_dir or self.project_root).resolve()
        self.open_in_notepad = open_in_notepad

    def collect_source_files(self) -> list[Path]:
        """按稳定路径顺序收集源码文件。"""
        files: list[Path] = []
        for root_name in self.source_roots:
            root = self.project_root / root_name
            if not root.exists():
                raise FileNotFoundError(f"源码目录不存在: {root}")
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                if path.suffix.lower() not in SOURCE_SUFFIXES:
                    continue
                if any(part in EXCLUDED_DIR_NAMES for part in path.parts):
                    continue
                files.append(path)
        return files

    def load_non_empty_lines(self, files: list[Path]) -> list[str]:
        """读取全部源码并去掉空行。

        行与行之间无空行，符合软著常见排版要求。
        """
        lines: list[str] = []
        for path in files:
            text = path.read_text(encoding="utf-8", errors="replace")
            for raw_line in text.splitlines():
                # 去掉仅含空白的行，保留有内容的代码行
                if raw_line.strip():
                    lines.append(raw_line.rstrip())
        return lines

    def export(self) -> tuple[Path, Path]:
        """导出前/后片段，返回两个输出文件路径。"""
        files = self.collect_source_files()
        if not files:
            raise RuntimeError("未找到任何源码文件，请检查 source_roots 配置。")

        all_lines = self.load_non_empty_lines(files)
        total = len(all_lines)
        if total < self.line_count * 2:
            raise RuntimeError(
                f"非空源码仅 {total} 行，不足前后各 {self.line_count} 行"
                f"（共需至少 {self.line_count * 2} 行）。"
            )

        head_lines = all_lines[: self.line_count]
        tail_lines = all_lines[-self.line_count :]

        self.output_dir.mkdir(parents=True, exist_ok=True)
        head_path = self.output_dir / f"前{self.line_count}.txt"
        tail_path = self.output_dir / f"后{self.line_count}.txt"

        # 使用 UTF-8 BOM，方便 Windows 记事本正确显示中文注释
        head_path.write_text("\n".join(head_lines) + "\n", encoding="utf-8-sig")
        tail_path.write_text("\n".join(tail_lines) + "\n", encoding="utf-8-sig")

        print(f"已扫描源码文件: {len(files)} 个")
        print(f"非空源码总行数: {total}")
        print(f"已写出: {head_path}")
        print(f"已写出: {tail_path}")
        print("说明: 文件内已去除空行；前/后片段各 "
              f"{self.line_count} 行。")

        if self.open_in_notepad and sys.platform == "win32":
            self._open_with_notepad(head_path)
            self._open_with_notepad(tail_path)

        return head_path, tail_path

    @staticmethod
    def _open_with_notepad(path: Path) -> None:
        """用 Windows 记事本打开指定文件。"""
        subprocess.Popen(["notepad.exe", str(path)], shell=False)


def build_arg_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="整理软著申请用源代码：前 N 行、后 N 行（无空行）。",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="项目根目录（默认：本脚本所在目录）",
    )
    parser.add_argument(
        "--source-root",
        action="append",
        dest="source_roots",
        help="相对根目录的源码路径，可多次指定（默认: src/fx）",
    )
    parser.add_argument(
        "--lines",
        type=int,
        default=DEFAULT_LINE_COUNT,
        help=f"前/后各截取行数（默认: {DEFAULT_LINE_COUNT}）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="输出目录（默认: 项目根目录）",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="只生成文件，不自动打开记事本",
    )
    return parser


def main() -> int:
    """脚本入口。"""
    args = build_arg_parser().parse_args()
    source_roots = tuple(args.source_roots) if args.source_roots else DEFAULT_SOURCE_ROOTS
    exporter = SoftCopyrightSourceExporter(
        project_root=args.root,
        source_roots=source_roots,
        line_count=args.lines,
        output_dir=args.output_dir,
        open_in_notepad=not args.no_open,
    )
    exporter.export()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
