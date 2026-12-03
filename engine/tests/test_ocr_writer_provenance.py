"""OCR provenance stays attached to its physical page through binder writers."""
from __future__ import annotations

from hashlib import sha256
from PIL import Image, ImageDraw
import pikepdf
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine import binder, searchable_copy, session_store
from workpaper_engine.ocr_provenance import PAGE_MARKER
from workpaper_engine.text import extract_text


def _scan(path):
    image = Image.new("RGB", (800, 1000), "white")
    ImageDraw.Draw(image).text((100, 100), "SCANNED SAMPLE", fill="black")
    canvas = Canvas(str(path), pagesize=(612, 792), invariant=1)
    canvas.drawImage(ImageReader(image), 0, 0, 612, 792)
    canvas.showPage()
    canvas.drawString(72, 700, "NATIVE PAGE")
    canvas.showPage()
    canvas.save()


def _saved_ocr(tmp_path, monkeypatch):
    source, marked = tmp_path / "scan.pdf", tmp_path / "ocr.pdf"
    _scan(source)
    # Provenance writer is real; only the inherently variable recognizer is
    # deterministic so this test checks transfer, rather than OCR quality.
    monkeypatch.setattr(searchable_copy, "_backends",
                        lambda *_: [("tesseract", lambda *_: None)])
    monkeypatch.setattr(searchable_copy, "_recognize", lambda *_: [{
        "text": "SCAN", "confidence": 98.0, "rect": [.12, .14, .22, .17]
    }])
    digest = sha256(source.read_bytes()).hexdigest()
    command = {"path": str(source), "page_index": 0, "source_sha256": digest,
               "backend": "tesseract"}
    preview = searchable_copy.searchable_copy_preview(command)
    searchable_copy.searchable_copy_apply({**command, "preview_id": preview["preview_id"],
                                           "output_path": str(marked)})
    with pikepdf.open(marked) as pdf:
        assert PAGE_MARKER in pdf.pages[0].obj
        assert PAGE_MARKER not in pdf.pages[1].obj
    return marked


def _read(path, index):
    raw = extract_text({"path": str(path), "pages": [index]})["pages"][0]
    linked = extract_text({"path": str(path), "pages": [index],
                           "validated_pdf_words": True})["pages"][0]
    return raw, linked


def _assert_estimate(path, index, rotation):
    with pikepdf.open(path) as pdf:
        page = pdf.pages[index]
        assert PAGE_MARKER in page.obj
        assert str(page.obj[PAGE_MARKER]["/Backend"]) == "tesseract"
        assert int(page.obj.get("/Rotate", 0)) % 360 == rotation
    raw, linked = _read(path, index)
    assert raw["source"] == "ocr" and raw["ocr_layer_saved"]
    assert raw["ocr_engine"] == "tesseract" and "SCAN" in raw["text"]
    assert linked["words"] == [] and linked["source"] == "none"


def test_ocr_origin_survives_reorder_rotation_editable_clean_and_flatten(tmp_path, monkeypatch):
    marked = _saved_ocr(tmp_path, monkeypatch)
    editable, clean, flat = (tmp_path / name for name in ("editable.pdf", "clean.pdf", "flat.pdf"))
    spec = {"sources": {"a": str(marked)},
            "pages": [{"id": "native", "source": "a", "index": 1},
                      {"id": "scan", "source": "a", "index": 0, "rotate": 90}],
            "annotations": [], "output": str(editable),
            "session": {"formatVersion": 8, "pages": []}}
    binder.export_binder(spec)
    _assert_estimate(editable, 1, 90)
    assert _read(editable, 0)[0]["source"] == "pdf"
    session_store.clean_copy(str(editable), str(clean))
    _assert_estimate(clean, 1, 90)
    # A send-out copy reorders again, carries no editable session, and paints
    # its own annotations into page content. The OCR layer must stay estimated.
    binder.export_binder({"sources": {"binder": str(clean)},
                          "pages": [{"id": "scan", "source": "binder", "index": 1},
                                    {"id": "native", "source": "binder", "index": 0}],
                          "annotations": [{"kind": "tick", "page": "native",
                                           "nx": .5, "ny": .5}],
                          "flatten": True, "output": str(flat)})
    _assert_estimate(flat, 0, 90)
    assert _read(flat, 1)[0]["source"] == "pdf"
    with pikepdf.open(flat) as pdf:
        result = session_store.read_session(pdf)
        assert result["found"] is False and result["flattened"] is True


def test_stripped_marker_is_unverified_and_never_linkable(tmp_path, monkeypatch):
    marked = _saved_ocr(tmp_path, monkeypatch)
    stripped = tmp_path / "stripped.pdf"
    with pikepdf.open(marked) as pdf:
        del pdf.pages[0].obj[PAGE_MARKER]
        pdf.save(stripped)
    raw, linked = _read(stripped, 0)
    assert raw["source"] == "unverified" and "SCAN" in raw["text"]
    assert linked["words"] == [] and linked["source"] == "none"
