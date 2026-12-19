"""Tests for CONV-04 PDF/A-2b archival copy export and validation controls."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.pdfa_export import (
    PdfARefusal,
    _find_verapdf,
    export_pdfa_copy,
    validate_pdfa_structural,
)

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "app" / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf"


def _make_embedded_pdf(path: Path) -> None:
    name = "LibSansPdfA"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=name, initialFontSize=10)
    c.setTitle("Synthetic Workpaper A-1")
    c.setAuthor("LedgerPDF Synthetic Test")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    c.drawString(72, 720, "PDF/A-2b Archival Workpaper — Balance $12,345.67")
    c.save()


def test_pdfa_2b_export_valid_and_preserves_source(tmp_path: Path):
    src = tmp_path / "source.pdf"
    out = tmp_path / "archive_pdfa2b.pdf"
    _make_embedded_pdf(src)
    src_bytes_before = src.read_bytes()

    result = export_pdfa_copy({"path": str(src), "output_path": str(out)})
    assert result["profile"] == "PDF/A-2b"
    assert result["standard"] == "ISO 19005-2:2011"
    assert result["structuralValidation"]["passed"] is True
    assert result["output_sha256"] == sha256(out.read_bytes()).hexdigest()
    assert src.read_bytes() == src_bytes_before
    # Honest validator status when veraPDF is absent or ran
    assert result["independentValidator"]["status"] in ("RAN", "NOT_RUN")

    with pikepdf.open(out) as pdf:
        assert "/OutputIntents" in pdf.Root
        assert "/Metadata" in pdf.Root
        xmp = bytes(pdf.Root["/Metadata"].read_bytes()).decode("utf-8")
        assert "<pdfaid:part>2</pdfaid:part>" in xmp
        assert "<pdfaid:conformance>B</pdfaid:conformance>" in xmp


def test_pdfa_invalid_controls_fail_structural_validator(tmp_path: Path):
    src = tmp_path / "source.pdf"
    out = tmp_path / "valid.pdf"
    _make_embedded_pdf(src)
    export_pdfa_copy({"path": str(src), "output_path": str(out)})

    # Control 1: Missing OutputIntent
    bad_oi = tmp_path / "bad_oi.pdf"
    with pikepdf.open(out) as pdf:
        del pdf.Root[Name("/OutputIntents")]
        pdf.save(bad_oi)
    r_oi = validate_pdfa_structural(bad_oi.read_bytes())
    assert r_oi["passed"] is False
    assert any(c["rule"] == "output_intent_icc" and not c["passed"] for c in r_oi["checks"])

    # Control 2: Missing XMP pdfaid declaration
    bad_xmp = tmp_path / "bad_xmp.pdf"
    with pikepdf.open(out) as pdf:
        del pdf.Root[Name("/Metadata")]
        pdf.save(bad_xmp)
    r_xmp = validate_pdfa_structural(bad_xmp.read_bytes())
    assert r_xmp["passed"] is False
    assert any(c["rule"] == "xmp_pdfaid_2b" and not c["passed"] for c in r_xmp["checks"])


def test_pdfa_refuses_unembedded_font_js_cmyk_and_overwrite(tmp_path: Path):
    # Unembedded font
    unemb = tmp_path / "unemb.pdf"
    c = canvas.Canvas(str(unemb), pagesize=letter)
    c.setFont("Helvetica", 10)
    c.drawString(72, 720, "Not embedded")
    c.save()
    with pytest.raises(PdfARefusal, match="UNEMBEDDED_FONT"):
        export_pdfa_copy({"path": str(unemb), "output_path": str(tmp_path / "o1.pdf")})
    assert not (tmp_path / "o1.pdf").exists()

    # Overwrite refusal
    src = tmp_path / "src.pdf"
    _make_embedded_pdf(src)
    with pytest.raises(PdfARefusal, match="OVERWRITE_REFUSED"):
        export_pdfa_copy({"path": str(src), "output_path": str(src)})

    # JavaScript OpenAction refusal
    js_pdf = tmp_path / "js.pdf"
    with pikepdf.open(src) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS="app.alert('hi')")
        pdf.save(js_pdf)
    with pytest.raises(PdfARefusal, match="UNSUPPORTED_CONTENT"):
        export_pdfa_copy({"path": str(js_pdf), "output_path": str(tmp_path / "o2.pdf")})
    assert not (tmp_path / "o2.pdf").exists()

    # DeviceCMYK without CMYK OutputIntent refusal
    cmyk_pdf = tmp_path / "cmyk.pdf"
    name = "LibSansPdfA"
    c2 = canvas.Canvas(str(cmyk_pdf), pagesize=letter, initialFontName=name, initialFontSize=10)
    c2.setFillColorCMYK(0.1, 0.2, 0.3, 0.4)
    c2.drawString(72, 720, "CMYK figure")
    c2.save()
    with pytest.raises(PdfARefusal, match="CMYK_WITHOUT_INTENT"):
        export_pdfa_copy({"path": str(cmyk_pdf), "output_path": str(tmp_path / "o3.pdf")})
    assert not (tmp_path / "o3.pdf").exists()


def test_find_verapdf_uses_path_only_no_tmp_fallback(monkeypatch: pytest.MonkeyPatch):
    """LPDF-DP-5: _find_verapdf must only check PATH and never fall back to /tmp."""
    import workpaper_engine.pdfa_export as pa

    monkeypatch.setattr(pa.shutil, "which", lambda _name: None)
    orig_exists = Path.exists

    def fake_exists(self: Path) -> bool:
        if str(self) == "/tmp/ledgerpdf-delivery-tools/verapdf/verapdf":
            return True
        return orig_exists(self)

    monkeypatch.setattr(Path, "exists", fake_exists)
    assert _find_verapdf() is None


def test_pdfa_info_xmp_sync_annotation_flags_and_required_ap(tmp_path: Path):
    """LPDF-DP-12: Info/XMP sync, clearing flags 1/2/32, and requiring /AP on visible annotations."""
    from pikepdf import Stream

    src = tmp_path / "rich_src.pdf"
    out = tmp_path / "rich_pdfa.pdf"
    _make_embedded_pdf(src)

    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.docinfo[Name("/Creator")] = "Synthetic Creator App"
        pdf.docinfo[Name("/Subject")] = "Synthetic Tax Schedule"
        pdf.docinfo[Name("/Keywords")] = "workpaper, synthetic"
        pdf.docinfo[Name("/CustomUnsynced")] = "ShouldBeDropped"
        ap_stream = pdf.make_indirect(Stream(
            pdf,
            b"q 0 0 1 rg 0 0 20 20 re f Q",
            Type=Name("/XObject"),
            Subtype=Name("/Form"),
            BBox=Array([0, 0, 20, 20]),
        ))
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 100, 120, 120]),
            Contents="Synthetic note",
            F=1 | 2 | 32,  # Invisible | Hidden | NoView
            AP=Dictionary(N=ap_stream),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(src)

    res = export_pdfa_copy({"path": str(src), "output_path": str(out)})
    assert res["structuralValidation"]["passed"] is True

    with pikepdf.open(out) as pdf:
        assert "/CustomUnsynced" not in pdf.docinfo
        xmp = bytes(pdf.Root["/Metadata"].read_bytes()).decode("utf-8")
        assert "<xmp:CreatorTool>Synthetic Creator App</xmp:CreatorTool>" in xmp
        assert "<dc:description><rdf:Alt><rdf:li xml:lang=\"x-default\">Synthetic Tax Schedule</rdf:li></rdf:Alt></dc:description>" in xmp
        assert "<pdf:Keywords>workpaper, synthetic</pdf:Keywords>" in xmp
        flags = int(pdf.pages[0].obj["/Annots"][0]["/F"])
        assert (flags & (1 | 2 | 32)) == 0
        assert (flags & 4) == 4

    # Control: unsynchronized /Info key fails validate_pdfa_structural
    bad_info = tmp_path / "bad_info.pdf"
    with pikepdf.open(out) as pdf:
        pdf.docinfo[Name("/Keywords")] = "Mismatched Keywords"
        pdf.save(bad_info)
    r_info = validate_pdfa_structural(bad_info.read_bytes())
    assert r_info["passed"] is False
    assert any(c["rule"] == "info_xmp_sync" and not c["passed"] for c in r_info["checks"])

    # Control: Hidden annotation flag fails validate_pdfa_structural
    bad_flag = tmp_path / "bad_flag.pdf"
    with pikepdf.open(out) as pdf:
        pdf.pages[0].obj["/Annots"][0][Name("/F")] = 2 | 4
        pdf.save(bad_flag)
    r_flag = validate_pdfa_structural(bad_flag.read_bytes())
    assert r_flag["passed"] is False
    assert any(c["rule"] == "annotation_flags" and not c["passed"] for c in r_flag["checks"])

    # Control: visible annotation lacking /AP is refused by export_pdfa_copy and fails structural validation
    no_ap_src = tmp_path / "no_ap.pdf"
    with pikepdf.open(out) as pdf:
        del pdf.pages[0].obj["/Annots"][0][Name("/AP")]
        pdf.save(no_ap_src)
    r_ap = validate_pdfa_structural(no_ap_src.read_bytes())
    assert r_ap["passed"] is False
    assert any(c["rule"] == "annotation_appearances" and not c["passed"] for c in r_ap["checks"])

    no_ap_out = tmp_path / "no_ap_out.pdf"
    with pytest.raises(PdfARefusal, match="MISSING_ANNOTATION_AP"):
        export_pdfa_copy({"path": str(no_ap_src), "output_path": str(no_ap_out)})
    assert not no_ap_out.exists()


def test_pdfa_exempts_link_annotation_from_ap_requirement(tmp_path: Path):
    """LPDF-DP-12 round 2: /Link without /AP exports cleanly (clearing forbidden flags); visible /Text without /AP is refused."""
    src = tmp_path / "with_link.pdf"
    out = tmp_path / "with_link_pdfa.pdf"
    _make_embedded_pdf(src)

    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        link_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Link"),
            Rect=Array([72, 700, 200, 725]),
            F=2,  # Hidden flag should be cleared
            Dest=Array([pdf.pages[0].obj, Name("/Fit")]),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([link_annot])
        pdf.save(src)

    res = export_pdfa_copy({"path": str(src), "output_path": str(out)})
    assert res["structuralValidation"]["passed"] is True
    with pikepdf.open(out) as pdf:
        exported_link = pdf.pages[0].obj["/Annots"][0]
        assert exported_link.get("/Subtype") == Name("/Link")
        assert "/AP" not in exported_link
        assert (int(exported_link.get("/F", 0)) & (1 | 2 | 32 | 256)) == 0
        assert (int(exported_link.get("/F", 0)) & 4) == 4

    # A visible /Text annotation without /AP is still refused
    bad_src = tmp_path / "link_and_text_no_ap.pdf"
    with pikepdf.open(src) as pdf:
        text_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 100, 120, 120]),
            Contents="Missing AP",
        ))
        pdf.pages[0].obj["/Annots"].append(text_annot)
        pdf.save(bad_src)
    with pytest.raises(PdfARefusal, match="MISSING_ANNOTATION_AP"):
        export_pdfa_copy({"path": str(bad_src), "output_path": str(tmp_path / "refused.pdf")})
    assert not (tmp_path / "refused.pdf").exists()


def test_pdfa_link_flags_and_toggle_noview(tmp_path: Path):
    """LPDF-DP-15: Link without /F gets Print flag; ToggleNoView (256) is cleared; validator flags Link lacking Print."""
    from pikepdf import Stream

    # 1. Link annotation with no /F key exports with Print (4) set and passes structural validation
    src_link = tmp_path / "link_no_f.pdf"
    out_link = tmp_path / "link_no_f_pdfa.pdf"
    _make_embedded_pdf(src_link)
    with pikepdf.open(src_link, allow_overwriting_input=True) as pdf:
        link_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Link"),
            Rect=Array([72, 700, 200, 725]),
            Dest=Array([pdf.pages[0].obj, Name("/Fit")]),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([link_annot])
        pdf.save(src_link)

    res_link = export_pdfa_copy({"path": str(src_link), "output_path": str(out_link)})
    assert res_link["structuralValidation"]["passed"] is True
    with pikepdf.open(out_link) as pdf:
        exported_link = pdf.pages[0].obj["/Annots"][0]
        assert "/F" in exported_link
        assert (int(exported_link["/F"]) & 4) == 4
        assert (int(exported_link["/F"]) & (1 | 2 | 32 | 256)) == 0

    # 2. Annotation with ToggleNoView (256) has bit 256 cleared on export
    src_tnv = tmp_path / "toggle_noview.pdf"
    out_tnv = tmp_path / "toggle_noview_pdfa.pdf"
    _make_embedded_pdf(src_tnv)
    with pikepdf.open(src_tnv, allow_overwriting_input=True) as pdf:
        ap_stream = pdf.make_indirect(Stream(
            pdf,
            b"q 0 0 1 rg 0 0 20 20 re f Q",
            Type=Name("/XObject"),
            Subtype=Name("/Form"),
            BBox=Array([0, 0, 20, 20]),
        ))
        text_annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 100, 120, 120]),
            Contents="ToggleNoView test",
            F=256 | 4,
            AP=Dictionary(N=ap_stream),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([text_annot])
        pdf.save(src_tnv)

    res_tnv = export_pdfa_copy({"path": str(src_tnv), "output_path": str(out_tnv)})
    assert res_tnv["structuralValidation"]["passed"] is True
    with pikepdf.open(out_tnv) as pdf:
        flags = int(pdf.pages[0].obj["/Annots"][0]["/F"])
        assert (flags & 256) == 0
        assert (flags & 4) == 4

    # 3. validate_pdfa_structural reports annotation_flags failed for Link lacking Print (F=0 or missing /F)
    bad_link_f0 = tmp_path / "bad_link_f0.pdf"
    with pikepdf.open(out_link) as pdf:
        pdf.pages[0].obj["/Annots"][0][Name("/F")] = 0
        pdf.save(bad_link_f0)
    r_f0 = validate_pdfa_structural(bad_link_f0.read_bytes())
    assert r_f0["passed"] is False
    assert any(c["rule"] == "annotation_flags" and not c["passed"] for c in r_f0["checks"])

    bad_link_no_f = tmp_path / "bad_link_no_f.pdf"
    with pikepdf.open(out_link) as pdf:
        del pdf.pages[0].obj["/Annots"][0][Name("/F")]
        pdf.save(bad_link_no_f)
    r_no_f = validate_pdfa_structural(bad_link_no_f.read_bytes())
    assert r_no_f["passed"] is False
    assert any(c["rule"] == "annotation_flags" and not c["passed"] for c in r_no_f["checks"])

    bad_tnv = tmp_path / "bad_tnv.pdf"
    with pikepdf.open(out_tnv) as pdf:
        pdf.pages[0].obj["/Annots"][0][Name("/F")] = 256 | 4
        pdf.save(bad_tnv)
    r_tnv = validate_pdfa_structural(bad_tnv.read_bytes())
    assert r_tnv["passed"] is False
    assert any(c["rule"] == "annotation_flags" and not c["passed"] for c in r_tnv["checks"])
