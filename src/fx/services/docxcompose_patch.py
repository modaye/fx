"""
修补 docxcompose 在子文档节数多于主模板时 ``fix_section_types`` 的 IndexError。

docxtpl 通过 :class:`docxtpl.subdoc.SubdocComposer` 合并子文档时，若主模板与子文档均含多个
section，且子文档 section 数量大于主模板，``first_new_section_idx`` 会为负并触发
``IndexError: list index out of range``。此处在保持上游逻辑不变的前提下跳过无法安全调整的合并。
"""

from __future__ import annotations

from loguru import logger

_PATCHED = False


def ensure_docxcompose_section_fix() -> None:
    """幂等地为 :class:`docxcompose.composer.Composer.fix_section_types` 打上防护补丁。"""
    global _PATCHED  # noqa: PLW0603
    if _PATCHED:
        return

    from docxcompose.composer import Composer

    original = Composer.fix_section_types

    def safe_fix_section_types(self, doc) -> None:
        master_count = len(self.doc.sections)
        subdoc_count = len(doc.sections)
        if master_count == 1 or subdoc_count == 1:
            return
        first_new_section_idx = master_count - subdoc_count
        if first_new_section_idx < 0 or first_new_section_idx >= master_count:
            logger.debug(
                "docxcompose fix_section_types 跳过: master_sections={} subdoc_sections={} "
                "first_new_section_idx={}",
                master_count,
                subdoc_count,
                first_new_section_idx,
            )
            return
        original(self, doc)

    Composer.fix_section_types = safe_fix_section_types
    _PATCHED = True


__all__ = ["ensure_docxcompose_section_fix"]
