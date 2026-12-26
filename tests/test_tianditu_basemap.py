"""出图底图可在白底、天地图矢量、天地图影像之间切换。"""

from __future__ import annotations

from fx.features.map.drawing.tile_sources import (
    TIANDITU_IMAGERY,
    TIANDITU_IMAGERY_LABELS,
    TIANDITU_VECTOR,
    TIANDITU_VECTOR_LABELS,
    TileGrid,
    format_tile_url,
    paired_label_overlay,
    tianditu_token,
)
from fx.features.map.presentation.dialogs.export_settings_dialog import (
    MapExportSettingsPanel,
)


def test_tianditu_sources_use_wgs84_web_mercator() -> None:
    """天地图 _w 瓦片和线路同网格，纠偏会把线路拉离道路。"""
    for source in (
        TIANDITU_VECTOR,
        TIANDITU_VECTOR_LABELS,
        TIANDITU_IMAGERY,
        TIANDITU_IMAGERY_LABELS,
    ):
        assert source.grid is TileGrid.WGS84
        assert source.grid.needs_correction is False
        assert "{z}" in source.url_template
        assert "{x}" in source.url_template
        assert "{y}" in source.url_template
        assert "{tk}" in source.url_template
        assert "tianditu.gov.cn" in source.url_template


def test_tianditu_token_is_found_when_cwd_is_not_the_app_root(tmp_path, monkeypatch) -> None:
    """从工作空间目录启动时，仍要读到程序目录里的密钥，否则底图会整片留白。"""
    monkeypatch.delenv("TIANDITU_TK", raising=False)
    monkeypatch.delenv("FX_TIANDITU_TK", raising=False)
    monkeypatch.chdir(tmp_path)
    app_root = tmp_path / "app"
    app_root.mkdir()
    (app_root / ".env").write_text("TIANDITU_TK=from-app-root\n", encoding="utf-8")
    monkeypatch.setattr(
        "fx.features.map.drawing.tile_sources._token_roots",
        lambda: [tmp_path, app_root],
    )
    assert tianditu_token() == "from-app-root"


def test_tianditu_url_fills_token_without_hardcoding_secret(monkeypatch) -> None:
    """请求地址带运行时密钥，源码模板里不出现真实密钥。"""
    monkeypatch.setenv("TIANDITU_TK", "test-token-not-a-real-key")
    url = format_tile_url(TIANDITU_VECTOR, 12, 3248, 1686)
    assert "T=vec_w" in url
    assert "x=3248" in url
    assert "y=1686" in url
    assert "l=12" in url
    assert "tk=test-token-not-a-real-key" in url
    assert "test-token-not-a-real-key" not in TIANDITU_VECTOR.url_template
    assert tianditu_token() == "test-token-not-a-real-key"


def test_vector_and_imagery_pair_their_own_labels() -> None:
    """选天地图时自动带上对应注记，白底不带。"""
    assert paired_label_overlay(TIANDITU_VECTOR) is TIANDITU_VECTOR_LABELS
    assert paired_label_overlay(TIANDITU_IMAGERY) is TIANDITU_IMAGERY_LABELS
    assert paired_label_overlay(None) is None


def test_export_panel_can_choose_blank_vector_or_imagery(qapp) -> None:
    """出图设置里三种底图都能选，选天地图时注记跟着换。"""
    panel = MapExportSettingsPanel(default_title="线路", initial_basemap_key="")
    labels = [panel._basemap.itemText(index) for index in range(panel._basemap.count())]
    assert "不铺底图（只在底色上画要素）" in labels
    assert "天地图矢量" in labels
    assert "天地图影像" in labels

    panel._basemap.setCurrentText("天地图矢量")
    settings = panel.settings()
    assert settings.basemap is TIANDITU_VECTOR
    assert settings.overlay is TIANDITU_VECTOR_LABELS

    panel._basemap.setCurrentText("天地图影像")
    settings = panel.settings()
    assert settings.basemap is TIANDITU_IMAGERY
    assert settings.overlay is TIANDITU_IMAGERY_LABELS

    panel._basemap.setCurrentText("不铺底图（只在底色上画要素）")
    settings = panel.settings()
    assert settings.basemap is None
    assert settings.overlay is None

    panel._overlay.setCurrentText("中文注记（天地图影像）")
    settings = panel.settings()
    assert settings.basemap is TIANDITU_IMAGERY
    assert settings.overlay is TIANDITU_IMAGERY_LABELS
