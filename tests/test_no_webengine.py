"""应用源码与文档不得再引用 Qt WebEngine。"""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SCAN_ROOTS = (_ROOT / "src", _ROOT / "tests", _ROOT / "docs")
_FORBIDDEN = (
    "QWebEngine",
    "QtWebEngine",
    "web_engine_preload",
    "WEB_ENGINE_SETHTML",
    "preview_base_url",
)
_REMOVED_FILES = (
    _ROOT / "src" / "fx" / "ui" / "web_engine_preload.py",
    _ROOT / "src" / "fx" / "ui" / "preview_base_url.py",
)


def test_webengine_leftover_files_are_removed() -> None:
    missing = [path for path in _REMOVED_FILES if path.exists()]
    assert missing == []


def test_project_text_does_not_mention_webengine() -> None:
    hits: list[str] = []
    for root in _SCAN_ROOTS:
        for path in root.rglob("*"):
            if path.suffix.lower() not in {".py", ".md"}:
                continue
            if path.name == "test_no_webengine.py":
                continue
            text = path.read_text(encoding="utf-8")
            for token in _FORBIDDEN:
                if token in text:
                    hits.append(f"{path.relative_to(_ROOT)}: {token}")
    assert hits == []
