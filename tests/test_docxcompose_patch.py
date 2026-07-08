"""docxcompose fix_section_types 在子文档节数多于主模板时的防护。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fx.services import docxcompose_patch


@pytest.fixture(autouse=True)
def _reset_docxcompose_patch() -> None:
    """各用例独立打补丁，避免全局状态串联。"""
    docxcompose_patch._PATCHED = False  # noqa: SLF001
    yield
    docxcompose_patch._PATCHED = False  # noqa: SLF001


def test_fix_section_types_skips_when_subdoc_has_more_sections_than_master() -> None:
    docxcompose_patch.ensure_docxcompose_section_fix()

    from docxcompose.composer import Composer

    composer = Composer.__new__(Composer)
    master_doc = MagicMock()
    master_doc.sections = [MagicMock(), MagicMock()]
    composer.doc = master_doc

    subdoc = MagicMock()
    subdoc.sections = [MagicMock(), MagicMock(), MagicMock()]

    Composer.fix_section_types(composer, subdoc)


def test_fix_section_types_delegates_when_index_is_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    from docxcompose.composer import Composer

    calls: list[tuple[int, int]] = []

    def _orig(self, doc) -> None:  # noqa: ANN001
        calls.append((len(self.doc.sections), len(doc.sections)))

    monkeypatch.setattr(Composer, "fix_section_types", _orig)
    docxcompose_patch.ensure_docxcompose_section_fix()

    composer = Composer.__new__(Composer)
    master_doc = MagicMock()
    master_doc.sections = [MagicMock(), MagicMock(), MagicMock()]
    composer.doc = master_doc

    subdoc = MagicMock()
    subdoc.sections = [MagicMock(), MagicMock()]

    Composer.fix_section_types(composer, subdoc)
    assert calls == [(3, 2)]
