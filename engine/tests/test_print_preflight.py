"""Tests for CONV-03 print preflight and vector print spool preservation."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import subprocess
import sys

import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter, legal, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine import print_preflight as pf
from workpaper_engine.print_preflight import (
    PreflightRefusal,
    classify_pages,
    print_preflight,
    verify_vector_spool,
)

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"


def _make_vector_hairline_pdf(path: Path) -> None:
    font_name = "LibSansPreflight"
    if font_name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font_name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=font_name, initialFontSize=5.0)
    # Page 1: Letter portrait with 0.25pt hairline grid and 5pt / 6pt small type
    c.setLineWidth(0.25)
    c.setStrokeColorRGB(0.1, 0.2, 0.3)
    for x in range(72, 540, 36):
        c.line(x, 72, x, 720)
    for y in range(72, 720, 36):
        c.line(72, y, 540, y)
    c.setFont(font_name, 5.0)
    c.drawString(76, 700, "Hairline 0.25pt grid — 5pt small vector type test $1,234.56")
    c.setFont(font_name, 6.0)
    c.drawString(76, 688, "6pt accounting caption — exact vector outlines preserved")
    c.showPage()

    # Page 2: Landscape legal with CMYK stroke and clipping path
    c.setPageSize(landscape(legal))
    c.saveState()
    p = c.beginPath()
    p.rect(50, 50, 800, 480)
    c.clipPath(p, stroke=0, fill=0)
    c.setStrokeColorCMYK(0.2, 0.4, 0.0, 0.1)
    c.setLineWidth(0.25)
    c.rect(60, 60, 780, 460)
    c.setFont(font_name, 6.0)
    c.drawString(72, 500, "Page 2 Landscape Legal — CMYK + Clipping Path")
    c.restoreState()
    c.showPage()
    c.save()


def _make_unembedded_font_pdf(path: Path) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Unembedded Standard-14 Helvetica")
    c.save()


def _make_raster_wrapped_pdf(path: Path) -> None:
    from PIL import Image
    img = Image.new("RGB", (612, 792), (255, 255, 255))
    img.save(str(path), "PDF", resolution=72.0)


def test_preflight_mixed_vector_hairline_pdf(tmp_path: Path):
    pdf_path = tmp_path / "vector_hairline.pdf"
    _make_vector_hairline_pdf(pdf_path)

    report = print_preflight({"path": str(pdf_path)})
    assert report["pageCount"] == 2
    assert report["mixedPageSizes"] is True
    assert len(report["distinctSizesPt"]) == 2
    assert report["unembeddedFonts"] == 0
    assert report["vectorReady"] is True
    assert "DeviceRGB" in report["colorSpaces"]
    assert "DeviceCMYK" in report["colorSpaces"]

    codes = {f["code"] for f in report["findings"]}
    assert "MIXED_PAGE_SIZES" in codes
    assert "CMYK_NO_OUTPUT_INTENT" in codes
    assert "CLIP_PATHS_PRESENT" in codes

    p1 = report["pages"][0]
    assert p1["hasTextOps"] is True
    assert p1["hasPathOps"] is True
    assert any(f["embedded"] for f in p1["fonts"])

    p2 = report["pages"][1]
    assert p2["clipOpCount"] >= 1


def test_preflight_detects_unembedded_font_and_clipping_risk_and_rotation(tmp_path: Path):
    pdf_path = tmp_path / "issues.pdf"
    _make_unembedded_font_pdf(pdf_path)
    with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
        page = pdf.pages[0].obj
        page[Name("/Rotate")] = 90
        # CropBox extending beyond MediaBox triggers clipping risk
        page[Name("/CropBox")] = Array([0, 0, 700, 900])
        pdf.save(pdf_path)

    report = print_preflight({"path": str(pdf_path)})
    assert report["unembeddedFonts"] == 1
    assert report["pages"][0]["rotate"] == 90
    assert report["pages"][0]["clippingRisks"]
    codes = {f["code"] for f in report["findings"]}
    assert "FONT_NOT_EMBEDDED" in codes
    assert "BOX_CLIPPING_RISK" in codes


def test_preflight_refuses_stale_sha(tmp_path: Path):
    pdf_path = tmp_path / "simple.pdf"
    _make_unembedded_font_pdf(pdf_path)
    with pytest.raises(PreflightRefusal, match="SOURCE_CHANGED"):
        print_preflight({"path": str(pdf_path), "expected_sha256": "0" * 64})


def test_vector_spool_verification_accepts_vector_and_rejects_raster(tmp_path: Path):
    vec_pdf = tmp_path / "vec.pdf"
    _make_vector_hairline_pdf(vec_pdf)
    vec_res = verify_vector_spool({"path": str(vec_pdf)})
    assert vec_res["isVectorPreserved"] is True
    assert vec_res["rasterWrappedPages"] == []
    assert vec_res["vectorPages"] == [1, 2]

    ras_pdf = tmp_path / "ras.pdf"
    _make_raster_wrapped_pdf(ras_pdf)
    ras_res = verify_vector_spool({"path": str(ras_pdf)})
    assert ras_res["isVectorPreserved"] is False
    assert ras_res["rasterWrappedPages"] == [1]
    # A blank scan paints only the paper color, but it is still an image page and never vector.
    assert ras_res["vectorPages"] == []
    assert ras_res["unknownPages"] == []


# ---------------------------------------------------------------------------
# Content classification from rendered evidence. Synthetic pages are written
# with raw content streams so each hidden or visible element is exact.

PATH = "0 0 0 rg 100 100 200 200 re f\n"
TEXT = "BT /F1 36 Tf 100 600 Td (Visible) Tj ET\n"
IMAGE = "q 300 0 0 300 100 400 cm /Im1 Do Q\n"
FULL_IMAGE = "q 612 0 0 792 0 0 cm /Im1 Do Q\n"
# The searchable-copy writer's OCR layer: text render mode 3 over a scanned page image.
OCR_LAYER = (
    "q\nBT /F1 12.00000 Tf 3 Tr 0 Tc 0 Tw 0 Ts 100.00000 Tz "
    "1 0 0 1 72.00000 700.00000 Tm (Hidden words ) Tj ET\nQ\n"
)


def _image(pdf, font, rgb=(90, 130, 170)):
    stream = pdf.make_stream(bytes(rgb) * 16)
    stream["/Type"] = Name.XObject
    stream["/Subtype"] = Name.Image
    stream["/Width"] = 4
    stream["/Height"] = 4
    stream["/ColorSpace"] = Name.DeviceRGB
    stream["/BitsPerComponent"] = 8
    return stream


def _form(pdf, content, resources=None):
    stream = pdf.make_stream(content.encode("ascii"))
    stream["/Type"] = Name.XObject
    stream["/Subtype"] = Name.Form
    stream["/BBox"] = Array([0, 0, 612, 792])
    if resources is not None:
        stream["/Resources"] = resources
    return stream


def _form_with(content):
    def make(pdf, font):
        return _form(pdf, content, Dictionary(Font=Dictionary(F1=font)))
    return make


def _nested_form(content, depth):
    def make(pdf, font):
        form = _form(pdf, content, Dictionary(Font=Dictionary(F1=font)))
        for level in range(depth):
            form = _form(pdf, "q /Inner Do Q\n", Dictionary(XObject=Dictionary(Inner=form)))
        return form
    return make


def _image_form(pdf, font):
    image = _image(pdf, font)
    return _form(pdf, "q 300 0 0 300 100 400 cm /Im1 Do Q\n", Dictionary(XObject=Dictionary(Im1=image)))


def _build(path: Path, pages) -> bytes:
    """pages: (content, {xobject name: factory(pdf, font)}, rotate) tuples."""
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    for content, factories, rotate in pages:
        page = pdf.add_blank_page(page_size=(612, 792))
        xobjects = Dictionary()
        for name, factory in factories.items():
            xobjects[f"/{name}"] = factory(pdf, font)
        page.obj["/Resources"] = Dictionary(
            Font=Dictionary(F1=font),
            XObject=xobjects,
            ExtGState=Dictionary(Zero=Dictionary(Type=Name.ExtGState, ca=0, CA=0)),
        )
        page.obj["/Contents"] = pdf.make_stream(content.encode("ascii"))
        if rotate:
            page.obj["/Rotate"] = rotate
    pdf.save(path)
    return path.read_bytes()


def _one(content: str, factories=None, rotate: int = 0):
    return (content, factories or {}, rotate)


IM = {"Im1": _image}

CLASSIFICATION_CASES = {
    # Painted vector content.
    "visible path": ([_one(PATH)], "vector"),
    "visible text": ([_one(TEXT)], "vector"),
    "visible path and text": ([_one(PATH + TEXT)], "vector"),
    "nested form path": ([_one("q /Fm1 Do Q\n", {"Fm1": _nested_form(PATH, 2)})], "vector"),
    "form text": ([_one("q /Fm1 Do Q\n", {"Fm1": _form_with(TEXT)})], "vector"),
    "visible vector on a turned page": ([_one(PATH + TEXT, rotate=90)], "vector"),
    # Scanned images with content that does not paint.
    "image only": ([_one(FULL_IMAGE, IM)], "raster"),
    "image with mode 3 text": ([_one(FULL_IMAGE + OCR_LAYER, IM)], "raster"),
    "image with mode 7 text": ([_one(FULL_IMAGE + "BT /F1 12 Tf 7 Tr 72 700 Td (Clip) Tj ET\n", IM)], "raster"),
    "image with nonpainting path": ([_one(FULL_IMAGE + "100 100 200 200 re n\n", IM)], "raster"),
    "image with clip only": ([_one(FULL_IMAGE + "q 100 100 300 300 re W n Q\n", IM)], "raster"),
    "image with clipped ocr text": (
        [_one(FULL_IMAGE + "q 50 50 500 700 re W n\n" + OCR_LAYER + "Q\n", IM)],
        "raster",
    ),
    "image with zero alpha path": ([_one(FULL_IMAGE + "/Zero gs\n" + PATH, IM)], "raster"),
    "image form": ([_one("q /Fm1 Do Q\n", {"Fm1": _image_form})], "raster"),
    "image form with mode 3 text": ([_one("q /Fm1 Do Q\n" + OCR_LAYER, {"Fm1": _image_form})], "raster"),
    "scanned page turned": ([_one(FULL_IMAGE + OCR_LAYER, IM, rotate=270)], "raster"),
    # Visible vector content together with visible images.
    "path over image": ([_one(IMAGE + "1 0 0 rg 100 100 200 200 re f\n", IM)], "hybrid"),
    "text over image": ([_one(IMAGE + TEXT, IM)], "hybrid"),
    "nested form path with image": (
        [_one(IMAGE + "q /Fm1 Do Q\n", {**IM, "Fm1": _nested_form("1 0 0 rg 400 100 100 100 re f\n", 2)})],
        "hybrid",
    ),
    "image form with vector": (
        [_one("q /Fm1 Do Q\n" + "1 0 0 rg 400 100 100 100 re f\n", {"Fm1": _image_form})],
        "hybrid",
    ),
    "hybrid page turned": ([_one(IMAGE + "1 0 0 rg 100 100 200 200 re f\n", IM, rotate=90)], "hybrid"),
    # Nothing confirmed. These are never vector and never scanned.
    "blank page": ([_one("")], "unknown"),
    "mode 3 text only": ([_one(OCR_LAYER)], "unknown"),
    "mode 7 text only": ([_one("BT /F1 12 Tf 7 Tr 72 700 Td (Clip) Tj ET\n")], "unknown"),
    "nonpainting path only": ([_one("100 100 200 200 re n\n")], "unknown"),
    "clip only": ([_one("q 100 100 300 300 re W n Q\n")], "unknown"),
    "zero alpha path only": ([_one("/Zero gs\n" + PATH)], "unknown"),
    "zero alpha text only": ([_one("/Zero gs\n" + TEXT)], "unknown"),
    "zero alpha image only": ([_one("/Zero gs\n" + FULL_IMAGE, IM)], "unknown"),
    "image outside its clip": ([_one("q 0 0 1 1 re W n 300 0 0 300 400 400 cm /Im1 Do Q\n", IM)], "unknown"),
    "paper colored fill only": ([_one("1 1 1 rg 0 0 612 792 re f\n")], "unknown"),
    "form with only hidden text": ([_one("q /Fm1 Do Q\n", {"Fm1": _form_with(OCR_LAYER)})], "unknown"),
    "form with zero alpha path": ([_one("/Zero gs\nq /Fm1 Do Q\n", {"Fm1": _nested_form(PATH, 1)})], "unknown"),
}


@pytest.mark.parametrize("name", list(CLASSIFICATION_CASES))
def test_page_content_classification(tmp_path: Path, name: str):
    pages, expected = CLASSIFICATION_CASES[name]
    data = _build(tmp_path / "case.pdf", pages)
    result = classify_pages(data, len(pages))
    assert [item["classification"] for item in result] == [expected] * len(pages), result
    assert all(item["analysisComplete"] is True for item in result)


def test_visible_vector_pdf_still_classifies_as_vector(tmp_path: Path):
    pdf_path = tmp_path / "vector_hairline.pdf"
    _make_vector_hairline_pdf(pdf_path)
    result = classify_pages(pdf_path.read_bytes(), 2)
    assert [item["classification"] for item in result] == ["vector", "vector"]
    assert all(item["vectorPainted"] is True and item["imagePainted"] is False for item in result)


def test_verify_vector_spool_reports_mixed_pages_and_turns(tmp_path: Path):
    pages = [
        _one(PATH + TEXT),
        _one(FULL_IMAGE + OCR_LAYER + "q 50 50 500 700 re W n Q\n", IM),
        _one(IMAGE + "1 0 0 rg 100 100 200 200 re f\n", IM),
        _one(""),
        _one(PATH, rotate=90),
        _one(FULL_IMAGE + "/Zero gs\n" + PATH, IM, rotate=270),
        _one("q /Fm1 Do Q\n", {"Fm1": _nested_form(PATH, 3)}),
    ]
    pdf_path = tmp_path / "mixed.pdf"
    _build(pdf_path, pages)
    report = verify_vector_spool({"path": str(pdf_path)})
    assert report["pageCount"] == 7
    assert report["vectorPages"] == [1, 5, 7]
    assert report["rasterWrappedPages"] == [2, 6]
    assert report["hybridPages"] == [3]
    assert report["unknownPages"] == [4]
    assert report["isVectorPreserved"] is False
    assert report["classificationComplete"] is True
    assert [p["contentClass"] for p in report["pages"]] == [
        "vector", "raster", "hybrid", "unknown", "vector", "raster", "vector"
    ]
    assert [c["pageNumber"] for c in report["pageClassifications"]] == list(range(1, 8))
    # Existing response fields stay present and operator facts are unchanged.
    assert report["pages"][0]["hasTextOps"] is True
    assert report["pages"][1]["imageCount"] == 1
    assert report["spool_sha256"] == sha256(pdf_path.read_bytes()).hexdigest()
    notes = " ".join(report["limitations"])
    assert "not measured" in notes and "Annotations" in notes


def test_verify_vector_spool_ocr_raster_is_not_vector(tmp_path: Path):
    pdf_path = tmp_path / "ocr.pdf"
    _build(pdf_path, [_one(FULL_IMAGE + OCR_LAYER + "q 10 10 100 100 re W n Q\n", IM)])
    report = verify_vector_spool({"path": str(pdf_path)})
    assert report["isVectorPreserved"] is False
    assert report["vectorPages"] == []
    assert report["rasterWrappedPages"] == [1]


def test_verify_vector_spool_blank_page_is_never_vector(tmp_path: Path):
    pdf_path = tmp_path / "blank.pdf"
    _build(pdf_path, [_one(PATH), _one("")])
    report = verify_vector_spool({"path": str(pdf_path)})
    assert report["vectorPages"] == [1]
    assert report["rasterWrappedPages"] == []
    assert report["unknownPages"] == [2]
    assert report["isVectorPreserved"] is False
    assert report["classificationComplete"] is True


def test_classification_does_not_modify_source_bytes_or_file(tmp_path: Path):
    pdf_path = tmp_path / "source.pdf"
    data = _build(pdf_path, [
        _one(IMAGE + "q /Fm1 Do Q\n", {**IM, "Fm1": _nested_form(PATH, 2)}),
        _one(FULL_IMAGE + OCR_LAYER, IM),
    ])
    stat_before = pdf_path.stat()
    digest = sha256(data).hexdigest()
    snapshot = bytes(data)
    first = verify_vector_spool({"path": str(pdf_path)})
    second = verify_vector_spool({"path": str(pdf_path)})
    assert first == second
    assert data == snapshot and sha256(data).hexdigest() == digest
    assert pdf_path.read_bytes() == data
    stat_after = pdf_path.stat()
    assert (stat_after.st_size, stat_after.st_mtime_ns) == (stat_before.st_size, stat_before.st_mtime_ns)
    assert first["spool_sha256"] == digest


def test_classification_restores_every_switched_object(tmp_path: Path):
    data = _build(tmp_path / "state.pdf", [
        _one(IMAGE + "q /Fm1 Do Q\n" + TEXT, {**IM, "Fm1": _nested_form(PATH, 2)}),
    ])
    with pdfium.PdfDocument(data) as doc:
        page = doc[0]

        def snapshot() -> bytes:
            bitmap = page.render(scale=1, draw_annots=False)
            try:
                return bitmap.to_pil().convert("RGB").tobytes()
            finally:
                bitmap.close()

        before = snapshot()
        first = pf._classify_page(page, pf._Budget())
        assert snapshot() == before
        assert first["classification"] == "hybrid"
        assert pf._classify_page(page, pf._Budget()) == first
        assert snapshot() == before
        page.close()


def test_classification_fails_closed_when_incomplete(tmp_path: Path, monkeypatch):
    data = _build(tmp_path / "limits.pdf", [_one(PATH + TEXT), _one(PATH + TEXT)])

    def unknown_incomplete(result):
        assert [item["classification"] for item in result] == ["unknown"] * len(result)
        assert all(item["analysisComplete"] is False for item in result)
        assert all(item["vectorPainted"] is None and item["imagePainted"] is None for item in result)

    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_TOTAL_OBJECTS", 1)
        unknown_incomplete(classify_pages(data, 2))
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_PAGE_OBJECTS", 1)
        unknown_incomplete(classify_pages(data, 2))
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_PAGE_PIXELS", 100)
        unknown_incomplete(classify_pages(data, 2))
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_TOTAL_RENDER_PIXELS", 100)
        unknown_incomplete(classify_pages(data, 2))
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_CLASSIFY_SECONDS", -1.0)
        unknown_incomplete(classify_pages(data, 2))
    # A page count that disagrees with the file, and bytes PDFium cannot open.
    unknown_incomplete(classify_pages(data, 5))
    unknown_incomplete(classify_pages(b"%PDF-not really", 2))

    # Only the pages inside the page limit are classified.
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_CLASSIFY_PAGES", 1)
        result = classify_pages(data, 2)
        assert [item["classification"] for item in result] == ["vector", "unknown"]
        assert result[1]["analysisComplete"] is False

    # Nesting beyond the depth limit is unknown, not vector.
    deep = _build(tmp_path / "deep.pdf", [_one("q /Fm1 Do Q\n", {"Fm1": _nested_form(PATH, 3)})])
    assert classify_pages(deep, 1)[0]["classification"] == "vector"
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_FORM_DEPTH", 1)
        result = classify_pages(deep, 1)
        assert result[0]["classification"] == "unknown" and result[0]["analysisComplete"] is False

    pdf_path = tmp_path / "limited.pdf"
    pdf_path.write_bytes(data)
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_TOTAL_OBJECTS", 1)
        report = verify_vector_spool({"path": str(pdf_path)})
    assert report["isVectorPreserved"] is False
    assert report["classificationComplete"] is False
    assert report["unknownPages"] == [1, 2]
    assert report["vectorPages"] == []


# ---------------------------------------------------------------------------
# PRINT-AP-1: printable annotation and form-field appearances. The page renders
# in classify_pages leave annotations out, so a printable appearance can hide the
# vector ink the renders confirm. Such a page is unknown, never vector.

# The black square in PATH spans 100..300 on both axes. Each stamp is 300 x 300 and opaque red.
COVERING_RECT = (50, 50, 350, 350)
PARTIAL_RECT = (200, 200, 500, 500)
PRINT = 4


def _stamp_appearance(pdf):
    image = _image(pdf, None, (255, 0, 0))
    form = pdf.make_stream(b"q 300 0 0 300 0 0 cm /Im1 Do Q\n")
    form["/Type"] = Name.XObject
    form["/Subtype"] = Name.Form
    form["/BBox"] = Array([0, 0, 300, 300])
    form["/Resources"] = Dictionary(XObject=Dictionary(Im1=image))
    return form


def _annot(subtype, flags=None, rect=COVERING_RECT, appearance=True, **extra):
    def make(pdf):
        annot = Dictionary(Type=Name("/Annot"), Subtype=Name(f"/{subtype}"), Rect=Array(list(rect)), **extra)
        if flags is not None:
            annot["/F"] = flags
        if appearance:
            annot["/AP"] = Dictionary(N=_stamp_appearance(pdf))
        return annot
    return make


def _annotated(data: bytes, by_page: dict[int, list]) -> bytes:
    with pikepdf.open(BytesIO(data)) as pdf:
        fields = []
        for index, makers in by_page.items():
            annots = [pdf.make_indirect(make(pdf)) for make in makers]
            fields.extend(a for a in annots if a.get("/Subtype") == Name("/Widget"))
            pdf.pages[index].obj["/Annots"] = Array(annots)
        if fields:
            pdf.Root["/AcroForm"] = Dictionary(Fields=Array(fields))
        out = BytesIO()
        pdf.save(out)
        return out.getvalue()


def _page_with(tmp_path: Path, content: str, *annots, factories=None, name: str = "annotated.pdf") -> bytes:
    data = _build(tmp_path / name, [_one(content, factories)])
    return _annotated(data, {0: list(annots)}) if annots else data


def _first(data: bytes) -> dict:
    return classify_pages(data, 1)[0]


def _render_bytes(data: bytes, annots: bool) -> bytes:
    with pdfium.PdfDocument(data) as doc:
        page = doc[0]
        bitmap = page.render(scale=1, draw_annots=annots, may_draw_forms=False)
        try:
            return bitmap.to_pil().convert("RGB").tobytes()
        finally:
            bitmap.close()
            page.close()


def test_print_ap_1_fixture_hides_the_vector_ink_when_annotations_draw(tmp_path: Path):
    covered = _page_with(tmp_path, PATH, _annot("Stamp", PRINT), name="covered.pdf")
    stamp_only = _page_with(tmp_path, "", _annot("Stamp", PRINT), name="stamp_only.pdf")
    # With annotations drawn the page looks the same with or without the rectangle behind the stamp.
    assert _render_bytes(covered, True) == _render_bytes(stamp_only, True)
    # With annotations off, which is how the check renders, the rectangle shows.
    assert _render_bytes(covered, False) != _render_bytes(covered, True)


def test_covered_printable_stamp_is_unknown_with_reason(tmp_path: Path):
    assert _first(_page_with(tmp_path, PATH))["classification"] == "vector"
    item = _first(_page_with(tmp_path, PATH, _annot("Stamp", PRINT)))
    assert item["classification"] == "unknown"
    assert item["vectorPainted"] is None and item["imagePainted"] is None
    assert item["analysisComplete"] is False
    assert "printable annotation" in item["reason"] and "Stamp" in item["reason"]
    assert "no vector claim" in item["reason"]


def test_partially_covered_printable_stamp_is_unknown_with_reason(tmp_path: Path):
    item = _first(_page_with(tmp_path, PATH, _annot("Stamp", PRINT, rect=PARTIAL_RECT)))
    assert item["classification"] == "unknown"
    assert item["vectorPainted"] is None and item["analysisComplete"] is False
    assert "Stamp" in item["reason"]


def test_printable_stamp_on_hybrid_or_scanned_page_is_unknown_not_a_scan(tmp_path: Path):
    for content in (IMAGE + "1 0 0 rg 100 100 200 200 re f\n", FULL_IMAGE):
        item = _first(_page_with(tmp_path, content, _annot("Stamp", PRINT), factories=IM))
        assert item["classification"] == "unknown", content
        assert item["imagePainted"] is None and item["vectorPainted"] is None


def _script():
    return Dictionary(S=Name("/JavaScript"), JS=pikepdf.String("app.alert('never runs')"))


def test_printable_widget_is_unknown_even_with_a_script_attached(tmp_path: Path):
    widget = _annot("Widget", PRINT, FT=Name("/Btn"), Ff=65536, T=pikepdf.String("b1"), AA=Dictionary(E=_script()), A=_script())
    data = _page_with(tmp_path, PATH, widget)
    item = _first(data)
    assert item["classification"] == "unknown" and item["analysisComplete"] is False
    assert "Widget" in item["reason"]
    # A printable widget with no appearance stream is not assumed to paint nothing either.
    bare = _page_with(tmp_path, PATH, _annot("Widget", PRINT, appearance=False, FT=Name("/Tx")), name="bare.pdf")
    assert _first(bare)["classification"] == "unknown"


NOT_PRINTED_VECTOR = [
    ("Stamp", None),
    ("Stamp", 0),
    ("Stamp", 1),  # Invisible alone does not print either: no Print flag
    ("Stamp", 2),
    ("Stamp", 2 | PRINT),  # Hidden wins over Print
    ("Stamp", 1 | 2 | PRINT),
    ("Stamp", 32),
    ("Widget", None),
    ("Widget", 0),
    ("Widget", 2 | PRINT),
    ("Text", None),
    ("Popup", PRINT),
    ("UnknownKind", 1 | PRINT),  # Invisible hides a type the viewer does not know
]
PRINTED_UNKNOWN = [
    ("Stamp", PRINT),
    ("Stamp", PRINT | 32),  # NoView hides it on screen only; it still prints
    ("Stamp", 1 | PRINT),  # Invisible does not hide a standard type that viewers draw
    ("Widget", PRINT),
    ("Widget", PRINT | 32),
    ("Text", PRINT),
    ("FreeText", PRINT),
    ("Square", PRINT),
    ("UnknownKind", PRINT),
]


@pytest.mark.parametrize(("subtype", "flags"), NOT_PRINTED_VECTOR)
def test_annotation_that_cannot_print_keeps_the_page_vector(tmp_path: Path, subtype, flags):
    item = _first(_page_with(tmp_path, PATH, _annot(subtype, flags)))
    assert item["classification"] == "vector", item
    assert item["analysisComplete"] is True and item["vectorPainted"] is True


@pytest.mark.parametrize(("subtype", "flags"), PRINTED_UNKNOWN)
def test_annotation_that_prints_makes_the_page_unknown(tmp_path: Path, subtype, flags):
    item = _first(_page_with(tmp_path, PATH, _annot(subtype, flags)))
    assert item["classification"] == "unknown", item
    assert item["analysisComplete"] is False and item["vectorPainted"] is None
    assert "printable annotation" in item["reason"]


def test_ordinary_invisible_links_and_nonprinting_controls_stay_vector(tmp_path: Path):
    def uri():
        return Dictionary(S=Name("/URI"), URI=pikepdf.String("https://example.com/"))

    goto = Dictionary(S=Name("/GoTo"), D=Array([0, Name("/Fit")]))
    controls = [
        _annot("Link", None, rect=(72, 700, 200, 720), appearance=False, Border=Array([0, 0, 0]), A=uri()),
        _annot("Link", PRINT, rect=(72, 680, 200, 700), appearance=False, Border=Array([0, 0, 0]), A=goto),
        _annot("Link", PRINT, rect=(72, 660, 200, 680), appearance=False, BS=Dictionary(W=0), A=uri()),
        _annot("Link", 0, rect=(72, 640, 200, 660), appearance=False, A=uri()),
        _annot("Widget", None, rect=(300, 700, 400, 720), FT=Name("/Btn")),
        _annot("Widget", 2 | PRINT, rect=(300, 680, 400, 700), FT=Name("/Tx")),
        _annot("Text", None, rect=(300, 660, 320, 680)),
        _annot("Popup", PRINT, rect=(300, 640, 400, 660), appearance=False),
    ]
    item = _first(_page_with(tmp_path, PATH + TEXT, *controls))
    assert item["classification"] == "vector"
    assert item["analysisComplete"] is True


def test_printable_link_with_a_visible_border_is_unknown(tmp_path: Path):
    for extra in ({}, {"Border": Array([0, 0, 2])}, {"BS": Dictionary(W=1)}, {"Border": Array([0, 0, Name("/Bad")])}):
        link = _annot("Link", PRINT, rect=(72, 700, 200, 720), appearance=False, **extra)
        item = _first(_page_with(tmp_path, PATH, link))
        assert item["classification"] == "unknown", extra
        assert "Link" in item["reason"]


def test_annotation_on_one_page_does_not_change_other_pages(tmp_path: Path):
    data = _build(tmp_path / "mixed.pdf", [_one(PATH), _one(PATH + TEXT), _one(PATH), _one(FULL_IMAGE, IM)])
    data = _annotated(data, {
        1: [_annot("Stamp", PRINT)],
        2: [_annot("Stamp", 2 | PRINT), _annot("Link", None, appearance=False)],
    })
    path = tmp_path / "spool.pdf"
    path.write_bytes(data)
    report = verify_vector_spool({"path": str(path)})
    assert report["vectorPages"] == [1, 3]
    assert report["unknownPages"] == [2]
    assert report["rasterWrappedPages"] == [4]
    assert report["isVectorPreserved"] is False
    assert report["classificationComplete"] is False
    assert [p["contentClass"] for p in report["pages"]] == ["vector", "unknown", "vector", "raster"]
    assert "printable annotation" in report["pages"][1]["contentClassReason"]
    notes = " ".join(report["limitations"])
    assert "printable annotation" in notes


def test_verify_vector_spool_reports_covered_stamp_as_not_vector(tmp_path: Path):
    for name, rect in (("covered", COVERING_RECT), ("partial", PARTIAL_RECT)):
        path = tmp_path / f"{name}.pdf"
        path.write_bytes(_page_with(tmp_path, PATH, _annot("Stamp", PRINT, rect=rect), name=f"src_{name}.pdf"))
        report = verify_vector_spool({"path": str(path)})
        assert report["isVectorPreserved"] is False, name
        assert report["vectorPages"] == [] and report["hybridPages"] == [], name
        assert report["rasterWrappedPages"] == [] and report["unknownPages"] == [1], name
        assert report["classificationComplete"] is False, name


def test_unreadable_annotations_fail_closed(tmp_path: Path, monkeypatch):
    base = _build(tmp_path / "base.pdf", [_one(PATH)])

    def with_annots(value) -> bytes:
        with pikepdf.open(BytesIO(base)) as pdf:
            pdf.pages[0].obj["/Annots"] = value
            out = BytesIO()
            pdf.save(out)
            return out.getvalue()

    for label, value in (
        ("annots is not an array", Dictionary(A=1)),
        ("entry is not a dictionary", Array([5])),
    ):
        item = _first(with_annots(value))
        assert item["classification"] == "unknown" and item["analysisComplete"] is False, label

    for flags in (pikepdf.String("4"), -4, 4.5, True):
        item = _first(_page_with(tmp_path, PATH, _annot("Stamp", flags), name="badflags.pdf"))
        assert item["classification"] == "unknown" and item["analysisComplete"] is False, flags

    two_hidden = _page_with(tmp_path, PATH, _annot("Stamp", 2), _annot("Stamp", 2), name="two.pdf")
    assert _first(two_hidden)["classification"] == "vector"
    with monkeypatch.context() as limit:
        limit.setattr(pf, "MAX_PAGE_ANNOTATIONS", 1)
        item = _first(two_hidden)
        assert item["classification"] == "unknown" and item["analysisComplete"] is False


def test_annotation_warning_filter_ignores_unrelated_warnings():
    class Fake:
        def __init__(self, warnings=None, error=False):
            self.warnings, self.error = warnings, error

        def get_warnings(self):
            if self.error:
                raise RuntimeError("unreadable")
            return self.warnings

    assert pf._has_annotation_warning(Fake(["x.pdf (page object 4 0): Annots is not an array; removing"])) is True
    assert pf._has_annotation_warning(Fake(["page 1: /ANNOTS dropped"])) is True
    assert pf._has_annotation_warning(Fake(error=True)) is True
    assert pf._has_annotation_warning(Fake([])) is False
    assert pf._has_annotation_warning(Fake(["object 7 0: stream length is wrong; recovered"])) is False


def test_malformed_annots_is_unknown_and_warning_text_is_not_exposed(tmp_path: Path):
    base = _build(tmp_path / "base.pdf", [_one(PATH), _one(PATH)])
    with pikepdf.open(BytesIO(base)) as pdf:
        pdf.pages[0].obj["/Annots"] = Dictionary(A=1)
        out = BytesIO()
        pdf.save(out)
        data = out.getvalue()
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as check:
        assert "/Annots" not in check.pages[0].obj
    items = classify_pages(data, 2)
    assert [i["classification"] for i in items] == ["unknown", "unknown"]
    assert all(i["analysisComplete"] is False and i["vectorPainted"] is None for i in items)
    assert all("not an array" not in i["reason"] and ".pdf" not in i["reason"] for i in items)
    path = tmp_path / "spool.pdf"
    path.write_bytes(data)
    assert verify_vector_spool({"path": str(path)})["isVectorPreserved"] is False


def test_late_annotation_warning_downgrades_every_page(tmp_path: Path, monkeypatch):
    data = _build(tmp_path / "late.pdf", [_one(PATH), _one(PATH)])
    answers = iter([False, True])
    monkeypatch.setattr(pf, "_has_annotation_warning", lambda pdf: next(answers, True))
    items = classify_pages(data, 2)
    assert [i["classification"] for i in items] == ["unknown", "unknown"]
    assert all(i["analysisComplete"] is False for i in items)


def test_well_formed_annotations_still_classify_as_vector(tmp_path: Path):
    data = _page_with(tmp_path, PATH, _annot("Link", None, appearance=False), name="clean.pdf")
    item = _first(data)
    assert item["classification"] == "vector" and item["analysisComplete"] is True


def test_annotation_checks_do_not_change_the_file_or_bytes(tmp_path: Path):
    data = _page_with(
        tmp_path, PATH,
        _annot("Stamp", PRINT),
        _annot("Widget", PRINT, FT=Name("/Btn"), AA=Dictionary(E=_script())),
        _annot("Link", None, appearance=False, A=_script()),
    )
    path = tmp_path / "source.pdf"
    path.write_bytes(data)
    stat_before = path.stat()
    digest = sha256(data).hexdigest()
    snapshot = bytes(data)
    first = verify_vector_spool({"path": str(path)})
    second = verify_vector_spool({"path": str(path)})
    assert first == second
    assert first["unknownPages"] == [1] and first["spool_sha256"] == digest
    assert data == snapshot and path.read_bytes() == snapshot
    stat_after = path.stat()
    assert (stat_after.st_size, stat_after.st_mtime_ns) == (stat_before.st_size, stat_before.st_mtime_ns)
    with pikepdf.open(BytesIO(data)) as pdf:
        assert len(pdf.pages[0].obj["/Annots"]) == 3


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/sbin/cupsfilter").exists(),
    reason="macOS cupsfilter virtual spool check",
)
def test_virtual_cupsfilter_vector_print_two_resolutions(tmp_path: Path):
    vec_pdf = tmp_path / "hairline_src.pdf"
    _make_vector_hairline_pdf(vec_pdf)
    rendered_sizes = {}
    for dpi in (300, 600):
        spool = tmp_path / f"spool_{dpi}dpi.pdf"
        proc = subprocess.run(
            ["/usr/sbin/cupsfilter", "-m", "application/pdf", "-o", f"Resolution={dpi}dpi", str(vec_pdf)],
            capture_output=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
        assert proc.stdout.startswith(b"%PDF-")
        spool.write_bytes(proc.stdout)

        check = verify_vector_spool({"path": str(spool)})
        assert check["isVectorPreserved"] is True
        assert check["unembeddedFonts"] == 0
        assert check["mixedPageSizes"] is True

        # Independent Poppler pdffonts check confirms embedded vector fonts remain
        if shutil.which("pdffonts"):
            fonts_out = subprocess.run(["pdffonts", str(spool)], capture_output=True, text=True, check=True).stdout
            assert "yes" in fonts_out
        if shutil.which("pdfimages"):
            imgs_out = subprocess.run(["pdfimages", "-list", str(spool)], capture_output=True, text=True, check=True).stdout
            # Header + separator lines only; zero rasterized page images
            data_lines = [line for line in imgs_out.splitlines()[2:] if line.strip()]
            assert data_lines == [], f"Unexpected raster images in vector spool: {data_lines}"

        # Render at target resolution to confirm crisp scaling without clipping
        with pdfium.PdfDocument(str(spool)) as doc:
            assert len(doc) == 2
            scale = dpi / 72.0
            img = doc[0].render(scale=scale).to_pil()
            rendered_sizes[dpi] = img.size
            img.close()

    # 600 DPI rasterization of the same vector spool must yield ~2x pixels per axis vs 300 DPI
    assert rendered_sizes[600][0] > rendered_sizes[300][0] * 1.9
    assert rendered_sizes[600][1] > rendered_sizes[300][1] * 1.9
