"""Portable native PDF content inspection and editing engine.

Designed with clean, UI-independent interfaces so desktop Electron, the MCP
server, and future clients (such as iPad) can share one deterministic PDF
inspection and editing core.
"""

from .models import (
    SCHEMA_VERSION,
    Column,
    FontInfo,
    Glyph,
    ImageObject,
    NativeEditRefusal,
    PageModel,
    Paragraph,
    Rect,
    TextBoxObject,
    TextLine,
    TextRun,
    VectorObject,
)
from .content_parser import (
    hit_test,
    inspect_document,
    inspect_page,
)

__all__ = [
    "SCHEMA_VERSION",
    "Column",
    "FontInfo",
    "Glyph",
    "ImageObject",
    "NativeEditRefusal",
    "PageModel",
    "Paragraph",
    "Rect",
    "TextBoxObject",
    "TextLine",
    "TextRun",
    "VectorObject",
    "hit_test",
    "inspect_document",
    "inspect_page",
]
