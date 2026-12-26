"""Word 预览资源服务：包内静态文件与回环 HTTP。"""

from __future__ import annotations

from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from fx.features.document_ops.infrastructure.docx_preview_http import DocxPreviewAssetServer, docx_preview_asset_dir
from scripts.demo_qwebview_docx_preview import default_docx_path, resolve_docx_path

_DEFAULT_DOCX = default_docx_path()
requires_default_docx = pytest.mark.skipif(
    not _DEFAULT_DOCX.is_file(),
    reason=f"缺少样例文档 {_DEFAULT_DOCX.name}（examples/ 不入库）",
)


def test_package_preview_assets_exist() -> None:
    asset_dir = docx_preview_asset_dir()
    assert (asset_dir / "viewer.html").is_file()
    assert (asset_dir / "vendor" / "jszip.min.js").is_file()
    assert (asset_dir / "vendor" / "docx-preview.min.js").is_file()


@requires_default_docx
def test_default_docx_exists() -> None:
    path = default_docx_path()
    assert path.is_file()
    assert path.name == "安全目标.docx"


def test_resolve_docx_path_rejects_missing_and_wrong_suffix(tmp_path: Path) -> None:
    missing = tmp_path / "missing.docx"
    with pytest.raises(FileNotFoundError):
        resolve_docx_path(str(missing))

    other = tmp_path / "note.txt"
    other.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        resolve_docx_path(str(other))


@requires_default_docx
def test_preview_server_serves_assets_and_docx_only() -> None:
    docx_path = default_docx_path()
    server = DocxPreviewAssetServer(docx_path)
    server.start()
    try:
        origin = server.origin
        assert origin.startswith("http://127.0.0.1:")

        html = urlopen(f"{origin}/viewer.html", timeout=5).read().decode("utf-8")
        assert "docx.renderAsync" in html
        assert "/vendor/jszip.min.js" in html

        jszip = urlopen(f"{origin}/vendor/jszip.min.js", timeout=5).read()
        preview_js = urlopen(f"{origin}/vendor/docx-preview.min.js", timeout=5).read()
        assert jszip.startswith(b"/*!")
        assert b"docx-preview" in preview_js[:200]

        payload = urlopen(f"{origin}/document.docx", timeout=5).read()
        assert payload == docx_path.read_bytes()

        with pytest.raises(HTTPError) as blocked:
            urlopen(f"{origin}/../pyproject.toml", timeout=5)
        assert blocked.value.code == 404

        with pytest.raises(HTTPError) as unknown:
            urlopen(f"{origin}/secret.txt", timeout=5)
        assert unknown.value.code == 404
    finally:
        server.stop()
