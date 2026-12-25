"""符号库：内置图标 + 用户自定义图标。

## 内置图标为什么画几何而不是用图片

内置符号要在**导出图**和**画布**两处、任意尺寸下都清晰。位图一放大就糊，
SVG 又要引入渲染依赖。这几个符号（房子、叉车、五角星、圆点）用几十行
``QPainterPath`` 就能画准，且任意尺寸都不失真。

## 自定义图标的落地位置

用户上传的图片不能只记原始路径：原文件可能被删、被移动，或者在一台别人的机器上。
因此上传时**复制到应用数据目录**，符号里存副本的绝对路径。
副本名带内容哈希，同一张图重复上传不会产生多个副本。
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from fx.paths import get_app_data_dir
from fx.features.map.infrastructure.map_annotations.model import SymbolDefinition

__all__ = [
    "BUILTIN_ICONS",
    "SymbolLibrary",
    "builtin_symbols",
    "default_symbol_library",
    "reset_default_symbol_library",
]

#: 内置图标名。绘制实现见 :mod:`fx.features.map.drawing.annotation_painter`。
BUILTIN_ICONS: tuple[str, ...] = (
    "office",
    "forklift",
    "house",
    "star",
    "flag",
    "tower",
    "marker",
    "warning",
    "custom",
)
"""``office`` 项目部、``forklift`` 材料站、``house`` 施工班组、``star`` 重点位置、
``flag`` 起点/终点、``tower`` 塔位、``marker`` 通用标记、``warning`` 关注点、
``custom`` 自定义图片。"""

#: 允许上传的图片后缀。SVG 暂不支持——``QImage`` 不认，需要额外渲染器。
ALLOWED_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp"})

_MAX_SIDE_PX = 256
"""自定义图标的最大边长。超过就等比缩到这个尺寸——画布上最大也就几十像素，
存原图纯浪费空间，还拖慢导出。"""


def builtin_symbols() -> tuple[SymbolDefinition, ...]:
    """内置符号，顺序即图例面板里的顺序。对应参考图的三种工地对象。"""
    return (
        SymbolDefinition(key="office", label="项目部", color="#2E7D32", icon="office", size_px=22),
        SymbolDefinition(key="material", label="中心材料站", color="#F9A825", icon="forklift", size_px=22),
        SymbolDefinition(key="team", label="施工班组", color="#C62828", icon="house", size_px=20),
        SymbolDefinition(key="key-point", label="重点位置", color="#D32F2F", icon="star", size_px=20),
        SymbolDefinition(key="start", label="起点", color="#1565C0", icon="flag", size_px=20),
        SymbolDefinition(key="tower", label="塔位", color="#00897B", icon="tower", size_px=18),
        SymbolDefinition(key="note", label="标注点", color="#616161", icon="marker", size_px=18),
        SymbolDefinition(key="warning", label="关注点", color="#EF6C00", icon="warning", size_px=20),
    )


class SymbolLibrary:
    """
    内置符号 + 用户自定义符号。

    自定义符号存在应用数据目录下的 ``symbols/``，一份 ``symbols.json`` 记元信息。
    这个库是**应用级**的，不随单个地图文件变化：用户传过一次的项目部图标，
    换个工程也该还在。
    """

    def __init__(self, root: Path | None = None) -> None:
        """
        参数:
            root: 自定义符号存放目录。默认 ``<应用数据>/symbols``。
                测试时传临时目录，避免污染真实数据。
        """
        self._root = root if root is not None else get_app_data_dir() / "symbols"
        self._builtin = builtin_symbols()
        self._custom: list[SymbolDefinition] = []
        self._overrides: dict[str, dict[str, str | int]] = {}
        self._load_custom()

    @property
    def root(self) -> Path:
        """自定义符号目录。"""
        return self._root

    def _manifest_path(self) -> Path:
        """元信息文件路径。"""
        return self._root / "symbols.json"

    def all_symbols(self) -> tuple[SymbolDefinition, ...]:
        """全部符号：内置在前，自定义在后。图例改过的名称和图标已经套上。"""
        return tuple(self._apply_override(symbol) for symbol in (*self._builtin, *self._custom))

    def custom_symbols(self) -> tuple[SymbolDefinition, ...]:
        """只取自定义符号。面板要把它们放在单独一组里，方便删除。"""
        return tuple(self._apply_override(symbol) for symbol in self._custom)

    def find(self, key: str) -> SymbolDefinition | None:
        """按 key 查符号。找不到返回 ``None``——调用方要能容忍符号被删的情况。"""
        for symbol in self.all_symbols():
            if symbol.key == key:
                return symbol
        return None

    def apply_legend_symbol(
        self,
        key: str,
        *,
        label: str,
        image_path: str,
        size_px: int | None = None,
    ) -> bool:
        """
        把导出图例里改过的名称和图标写回符号库。

        内置符号不能改 key，只覆盖显示名和自定义图片。空图片路径表示回到内置几何。
        """
        token = (key or "").strip()
        if not token or self.find(token) is None:
            return False
        current = dict(self._overrides.get(token, {}))
        text = label.strip()
        if text:
            current["label"] = text
        else:
            current.pop("label", None)
        path = image_path.strip()
        if path:
            current["image_path"] = path
        else:
            current.pop("image_path", None)
        if size_px is not None and size_px > 0:
            current["size_px"] = int(size_px)
        if current:
            self._overrides[token] = current
        else:
            self._overrides.pop(token, None)
        self._save_custom()
        return True

    def _apply_override(self, symbol: SymbolDefinition) -> SymbolDefinition:
        """套上图例改过的名称和图标。没有覆盖时原样返回。"""
        override = self._overrides.get(symbol.key)
        if not override:
            return symbol
        image_path = override.get("image_path") or symbol.image_path
        size_px = symbol.size_px
        raw_size = override.get("size_px")
        if isinstance(raw_size, (int, float)) and not isinstance(raw_size, bool) and raw_size > 0:
            size_px = int(raw_size)
        return SymbolDefinition(
            key=symbol.key,
            label=override.get("label") or symbol.label,
            color=symbol.color,
            # 图片读失败时还要退回内置几何，所以这里保留原来的 office / forklift / house。
            icon=symbol.icon,
            image_path=image_path,
            size_px=size_px,
        )

    def fallback(self, key: str) -> SymbolDefinition:
        """
        取符号，找不到时给一个占位。

        符号被删、旧文件引用了不存在的符号时用这个。**不能返回 ``None``**：
        一个图钉画不出来会让整张导出图少一个点，而且用户不知道少了什么。
        """
        found = self.find(key)
        if found is not None:
            return found
        return SymbolDefinition(
            key=key,
            label=f"未知符号（{key}）",
            color="#9E9E9E",
            icon="warning",
            size_px=30,
        )

    def add_custom(self, source: Path, *, label: str) -> SymbolDefinition:
        """
        上传一张图片作为自定义符号。

        会复制到应用数据目录，不引用原文件。同内容图片复用已有副本。

        参数:
            source: 用户选择的图片路径。
            label: 符号显示名。

        返回:
            新建（或复用的）符号定义。

        异常:
            ValueError: 后缀不支持，或图片读不出来。
        """
        suffix = source.suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            allowed = "、".join(sorted(ALLOWED_SUFFIXES))
            raise ValueError(f"不支持的图片格式 {suffix}。可用：{allowed}")

        raw = source.read_bytes()
        if not raw:
            raise ValueError("图片文件是空的。")

        image = QImage()
        if not image.loadFromData(raw):
            raise ValueError("这张图片无法解析，可能已损坏。")

        digest = hashlib.sha1(raw).hexdigest()[:12]
        target = self._root / f"custom-{digest}{suffix}"
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            if not target.is_file():
                self._write_icon(image, source, target)
        except OSError as exc:
            raise ValueError(f"无法保存图标：{exc}") from exc

        key = f"custom-{digest}"
        existing = self.find(key)
        if existing is not None:
            return existing

        symbol = SymbolDefinition(
            key=key,
            label=label or source.stem,
            color="#455A64",
            icon="custom",
            image_path=str(target),
            size_px=34,
        )
        self._custom.append(symbol)
        self._save_custom()
        logger.info("新增自定义图标: {} -> {}", symbol.label, target)
        return symbol

    @staticmethod
    def _write_icon(image: QImage, source: Path, target: Path) -> None:
        """把图标落到磁盘。大图等比缩小，小图直接复制保持原始字节。"""
        if max(image.width(), image.height()) <= _MAX_SIDE_PX:
            shutil.copyfile(source, target)
            return
        scaled = image.scaled(
            _MAX_SIDE_PX,
            _MAX_SIDE_PX,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.save(str(target))

    def rename_custom(self, key: str, label: str) -> bool:
        """改自定义符号的显示名。内置符号不参与。"""
        for index, symbol in enumerate(self._custom):
            if symbol.key != key:
                continue
            self._custom[index] = SymbolDefinition(
                key=symbol.key,
                label=label,
                color=symbol.color,
                icon=symbol.icon,
                image_path=symbol.image_path,
                size_px=symbol.size_px,
            )
            self._save_custom()
            return True
        return False

    def remove_custom(self, key: str) -> bool:
        """
        删除自定义符号。

        只删定义与副本文件，**不动已落在图上的图钉**：这些图钉会回退成占位图标。
        悄悄删掉用户摆好的点比留一个灰占位更糟。
        """
        for index, symbol in enumerate(self._custom):
            if symbol.key != key:
                continue
            self._custom.pop(index)
            self._save_custom()
            if symbol.image_path:
                Path(symbol.image_path).unlink(missing_ok=True)
            return True
        return False

    def _load_custom(self) -> None:
        """从元信息文件恢复自定义符号。文件缺失或损坏时当作没有。"""
        path = self._manifest_path()
        if not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("自定义符号清单读取失败 {}: {}", path, exc)
            return
        overrides = payload.get("overrides")
        if isinstance(overrides, dict):
            cleaned: dict[str, dict[str, str | int]] = {}
            for key, item in overrides.items():
                if not isinstance(item, dict):
                    continue
                entry: dict[str, str | int] = {}
                label = str(item.get("label", "")).strip()
                path = str(item.get("image_path", "")).strip()
                if label:
                    entry["label"] = label
                if path:
                    entry["image_path"] = path
                raw_size = item.get("size_px")
                if isinstance(raw_size, (int, float)) and not isinstance(raw_size, bool) and raw_size > 0:
                    entry["size_px"] = int(raw_size)
                if entry:
                    cleaned[str(key)] = entry
            self._overrides = cleaned
        restored: list[SymbolDefinition] = []
        for item in payload.get("symbols", []):
            if not isinstance(item, dict):
                continue
            try:
                symbol = SymbolDefinition(
                    key=str(item["key"]),
                    label=str(item.get("label", "")),
                    color=str(item.get("color", "#455A64")),
                    icon=str(item.get("icon", "custom")),
                    image_path=item.get("image_path"),
                    size_px=int(item.get("size_px", 34)),
                )
            except (KeyError, TypeError, ValueError):
                continue
            # 副本文件可能被用户手动删了。这时保留定义但降级成占位图标，
            # 比整条记录消失、图钉变未知符号要好。
            if symbol.image_path and not Path(symbol.image_path).is_file():
                symbol = SymbolDefinition(
                    key=symbol.key,
                    label=f"{symbol.label}（图片丢失）",
                    color=symbol.color,
                    icon="warning",
                    image_path=None,
                    size_px=symbol.size_px,
                )
            restored.append(symbol)
        self._custom = restored

    def _save_custom(self) -> None:
        """写元信息文件。失败只记日志，不影响调用方。"""
        payload = {
            "symbols": [
                {
                    "key": symbol.key,
                    "label": symbol.label,
                    "color": symbol.color,
                    "icon": symbol.icon,
                    "image_path": symbol.image_path,
                    "size_px": symbol.size_px,
                }
                for symbol in self._custom
            ],
            "overrides": self._overrides,
        }
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            self._manifest_path().write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("自定义符号清单写入失败: {}", exc)


_default_library: SymbolLibrary | None = None


def default_symbol_library() -> SymbolLibrary:
    """进程级符号库。自定义符号是应用级的，不该每个页签都重新读一遍磁盘。"""
    global _default_library
    if _default_library is None:
        _default_library = SymbolLibrary()
    return _default_library


def reset_default_symbol_library(root: Path | None = None) -> SymbolLibrary:
    """
    换掉进程级符号库。

    测试传入临时目录，避免预览同步图例时写到真实应用数据。
    ``root`` 为空则回到默认目录。
    """
    global _default_library
    _default_library = SymbolLibrary(root)
    return _default_library
