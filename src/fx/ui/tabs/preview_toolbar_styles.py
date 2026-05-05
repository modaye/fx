"""与 py-tplx ``file_preview_tabs`` / ``template_editor_tab`` 一致的预览工具栏样式。"""

from __future__ import annotations

# py-tplx: file_preview_tabs.toolbar_button_style
TOOLBAR_BUTTON_STYLE = (
    "QPushButton {"
    " color: #212121;"
    " background: #FFFFFF;"
    " border: 1px solid #D0D0D0;"
    " border-radius: 4px;"
    " padding: 2px 8px;"
    "}"
    "QPushButton:hover { background: #F3F3F3; }"
    "QPushButton:pressed { background: #EAEAEA; }"
    "QPushButton:disabled { color: #9E9E9E; background: #F5F5F5; }"
)

# py-tplx: template_editor_tab primary open button
PRIMARY_OPEN_BUTTON_STYLE = (
    "QPushButton {"
    "background-color: #1565C0; color: #FFFFFF;"
    "border: 1px solid #1565C0; font-weight: 600;"
    "padding: 6px 16px; }"
    "QPushButton:hover {"
    "background-color: #0D47A1; color: #FFFFFF;"
    "border: 1px solid #0D47A1; }"
    "QPushButton:pressed {"
    "background-color: #08306B; color: #FFFFFF; }"
)

__all__ = ["PRIMARY_OPEN_BUTTON_STYLE", "TOOLBAR_BUTTON_STYLE"]
