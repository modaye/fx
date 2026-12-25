"""跨越封网 Feature 边界。"""

from __future__ import annotations

from pathlib import Path

FEATURE = Path(__file__).resolve().parents[1] / "src" / "fx" / "features" / "crossing_net"


def test_feature_does_not_import_excel_private_helper() -> None:
    offenders: list[str] = []
    for path in FEATURE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "_restore_untouched_formula_caches_after_openpyxl_save" in text:
            offenders.append(str(path.relative_to(FEATURE)))
    assert offenders == []


def test_panel_uses_application_api() -> None:
    text = (FEATURE / "presentation" / "panel.py").read_text(encoding="utf-8")
    assert "fx.features.crossing_net.application.api" in text
    assert "fx.features.crossing_net.infrastructure" not in text
    assert "fx.services.crossing_net" not in text
    assert "fx.features.cad.infrastructure" not in text
