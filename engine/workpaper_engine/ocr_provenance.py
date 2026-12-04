"""Recognize saved OCR estimates and preserve that status across page copies."""
import pikepdf

PAGE_MARKER = "/WPT_SearchableCopy"


def saved_ocr_backend(page):
    marker = page.get(PAGE_MARKER)
    backend = marker.get("/Backend") if isinstance(marker, pikepdf.Dictionary) else None
    return next((name for name in ("macos-vision", "tesseract")
                 if isinstance(backend, pikepdf.String) and backend == name), None)
