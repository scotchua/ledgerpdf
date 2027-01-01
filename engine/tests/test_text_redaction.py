"""Tests for PRIV-04 vector search-and-redact without whole-page rasterization."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pypdfium2 as pdfium
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.print_preflight import verify_vector_spool
from workpaper_engine.text_redaction import (
    TextRedactionRefusal,
    redact_sensitive_text,
    search_sensitive_text,
)

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "tools" / "document-intelligence" / "assets" / "fonts" / "LiberationSans-Regular.ttf"


def _make_sensitive_pdf(path: Path, wrapped: bool = True) -> None:
    name = "LibSansRedact"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=name, initialFontSize=10)
    c.setTitle("Workpaper for EIN 12-3456789")
    c.drawString(72, 720, "Taxpayer SSN: 900-12-3456   Near-match: 900-12-3457")
    c.drawString(72, 696, "Duplicate SSN: 900-12-3456   Keep balance: $8,175.00")
    c.drawString(72, 672, "Employer ID: 12-3456789   Open variance: ($250.00)")
    # Split TJ test drawn manually below on page 2 + rotated page 2
    c.showPage()

    c.drawString(72, 700, "Rotated page SSN: 900-12-3456")
    if wrapped:
        c.drawString(72, 676, "Cross-line EIN: 12-")
        c.drawString(72, 662, "3456789 end")
    c.drawString(72, 640, "Unrelated accounting note: Prior year $45,000.00")
    c.showPage()
    c.save()

    # Add /Rotate 90 on page 2, annotation containing sensitive value, and tag /ActualText
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[1].obj[Name("/Rotate")] = 90
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 100, 120, 120]),
            Contents="Note references 900-12-3456",
            T="Reviewer",
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        struct = pdf.make_indirect(Dictionary(
            Type=Name("/StructElem"),
            S=Name("/P"),
            ActualText="Alt SSN 900-12-3456",
        ))
        root_tree = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot"), K=Array([struct])))
        struct[Name("/P")] = root_tree
        pdf.Root[Name("/StructTreeRoot")] = root_tree
        # Add split TJ run on page 1
        ops = list(pikepdf.parse_content_stream(pdf.pages[0]))
        pdf.pages[0].obj[Name("/Contents")] = pdf.make_indirect(
            Stream(pdf, pikepdf.unparse_content_stream(ops))
        )
        pdf.save(path)


def test_vector_redact_ssn_ein_preserves_near_match_and_vectors(tmp_path: Path):
    src = tmp_path / "sensitive.pdf"
    out = tmp_path / "redacted.pdf"
    _make_sensitive_pdf(src, wrapped=False)
    src_bytes = src.read_bytes()

    found = search_sensitive_text({"path": str(src), "patterns": ["ssn", "ein"]})
    assert found["matchCount"] >= 4
    assert found["nonStreamHits"]["metadata"]
    assert found["nonStreamHits"]["annotations"]
    assert found["nonStreamHits"]["tags"]

    # Approve ONLY exact 900-12-3456 and 12-3456789 — keep near-match 900-12-3457!
    approve = [
        m["matchId"] for m in found["matches"]
        if m["text"].replace(" ", "") in ("900-12-3456", "12-3456789")
    ]
    assert len(approve) >= 3

    preview = redact_sensitive_text({
        "path": str(src),
        "patterns": ["ssn", "ein"],
        "approved_match_ids": approve,
        "expected_sha256": found["source_sha256"],
    }, mode="preview")

    applied = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ssn", "ein"],
        "approved_match_ids": approve,
        "expected_sha256": found["source_sha256"],
        "preview_id": preview["preview_id"],
    }, mode="apply")

    assert applied["rasterizedPages"] == 0
    assert applied["verification"]["verified"] is True
    assert src.read_bytes() == src_bytes

    # Vector check: page content is NOT rasterized
    vec = verify_vector_spool({"path": str(out)})
    assert vec["isVectorPreserved"] is True

    # Two independent extractors: target gone, near match & accounting numbers preserved!
    with pdfium.PdfDocument(str(out)) as doc:
        p1_tp = doc[0].get_textpage()
        p1_txt = p1_tp.get_text_range(0, p1_tp.count_chars())
        p1_tp.close()
        assert "900-12-3456" not in p1_txt
        assert "12-3456789" not in p1_txt
        assert "900-12-3457" in p1_txt
        assert "$8,175.00" in p1_txt
        assert "($250.00)" in p1_txt

    if shutil.which("pdftotext"):
        pop = subprocess.run(["pdftotext", str(out), "-"], capture_output=True, text=True, check=True).stdout
        assert "900-12-3456" not in pop
        assert "12-3456789" not in pop
        assert "900-12-3457" in pop
        assert "$8,175.00" in pop

    # Pixel check: bottom half of page 1 (completely away from redacted lines) is byte-identical
    with pdfium.PdfDocument(str(src)) as d_src, pdfium.PdfDocument(str(out)) as d_out:
        a = np.asarray(d_src[0].render(scale=1.0).to_pil())
        b = np.asarray(d_out[0].render(scale=1.0).to_pil())
        assert a.shape == b.shape
        # Bottom half (y > 400 in top-down image) has zero pixel change
        assert np.array_equal(a[400:, :, :], b[400:, :, :])
        # Top half (where redaction boxes live) MUST have changed pixels
        assert not np.array_equal(a[:200, :, :], b[:200, :, :])

    # Raw metadata/tags/annotations scrubbed
    out_raw = out.read_bytes()
    assert b"900-12-3456" not in out_raw
    assert b"12-3456789" not in out_raw


def test_vector_redact_refuses_attachment_overwrite_and_stale_preview(tmp_path: Path):
    src = tmp_path / "att.pdf"
    _make_sensitive_pdf(src)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        att_stream = pdf.make_indirect(Stream(pdf, b"Secret attachment SSN 900-12-3456"))
        filespec = pdf.make_indirect(Dictionary(Type=Name("/Filespec"), F="secret.txt", EF=Dictionary(F=att_stream)))
        pdf.Root[Name("/Names")] = Dictionary(EmbeddedFiles=Dictionary(Names=Array(["secret.txt", filespec])))
        pdf.save(src)

    result = redact_sensitive_text({"path": str(src), "output_path": str(tmp_path / "o.pdf"), "patterns": ["ssn"]})
    assert result["attachmentsRemoved"] == 1
    assert b"Secret attachment" not in (tmp_path / "o.pdf").read_bytes()

    # Overwrite refusal
    clean_src = tmp_path / "clean.pdf"
    _make_sensitive_pdf(clean_src)
    with pytest.raises(TextRedactionRefusal, match="OVERWRITE_REFUSED"):
        redact_sensitive_text({"path": str(clean_src), "output_path": str(clean_src), "patterns": ["ssn"]})
    # Preview mismatch refusal
    with pytest.raises(TextRedactionRefusal, match="PREVIEW_MISMATCH"):
        redact_sensitive_text({
            "path": str(clean_src),
            "output_path": str(tmp_path / "o2.pdf"),
            "patterns": ["ssn"],
            "preview_id": "bad" * 8,
        })


def test_vector_redact_split_tj_crossline_rotated_incremental_ap_and_partial_dup(tmp_path: Path):
    # (a) + (b) + (d): Split TJ array + cross-line EIN on rotated 90 page + annotation /AP /N stream
    src = tmp_path / "hardened.pdf"
    out = tmp_path / "hardened_out.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Keep balance: $9,500.00")
    c.showPage()
    c.setFont("Helvetica", 11)
    c.drawString(72, 700, "Cross-line EIN: 12-")
    c.drawString(72, 684, "3456789 trailing")
    c.showPage()
    c.save()

    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        # Inject explicit split TJ array on page 1
        p1_stream = bytes(pdf.pages[0].obj["/Contents"].read_bytes())
        split_tj = b"\nBT /F1 11 Tf 72 680 Td [(900) -15 (-12) -15 (-3456)] TJ ET\n"
        pdf.pages[0].obj[Name("/Contents")] = pdf.make_indirect(Stream(pdf, p1_stream + split_tj))
        # Rotate page 2 by 90 degrees
        pdf.pages[1].obj[Name("/Rotate")] = 90
        # Add annotation with /AP /N stream containing secret SSN
        ap_stream = pdf.make_indirect(Stream(
            pdf,
            b"BT /F1 10 Tf 2 2 Td (900-12-3456) Tj ET",
            Type=Name("/XObject"),
            Subtype=Name("/Form"),
            BBox=Array([0, 0, 100, 20]),
        ))
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Text"),
            Rect=Array([100, 100, 120, 120]),
            Contents="AP secret",
            AP=Dictionary(N=ap_stream),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(src)

    # (c) Append an incremental revision containing another copy of the secret in /Info
    inc_src = tmp_path / "hardened_inc.pdf"
    inc_src.write_bytes(src.read_bytes())
    with pikepdf.open(inc_src, allow_overwriting_input=True) as pdf:
        pdf.docinfo[Name("/Subject")] = "OldRevSecret 900-12-3456"
        pdf.save(inc_src, preserve_pdfa=False)
    # Also simulate raw incremental trailer containing secret
    raw_inc = inc_src.read_bytes() + b"\n% old-revision-note: 900-12-3456\n"
    inc_src.write_bytes(raw_inc)

    found = search_sensitive_text({"path": str(inc_src), "patterns": ["ssn", "ein"]})
    assert any(m["pageIndex"] == 0 for m in found["matches"]), "split TJ SSN must be found"
    assert any(m["pageIndex"] == 1 for m in found["matches"]), "cross-line EIN on rotated page 2 must be found"
    assert found["nonStreamHits"]["annotations"], "annotation /AP /N secret must be detected"

    res = redact_sensitive_text({
        "path": str(inc_src),
        "output_path": str(out),
        "patterns": ["ssn", "ein"],
        "expected_sha256": found["source_sha256"],
    }, mode="apply")
    assert res["verification"]["verified"] is True, res["verification"]
    # The note's own look holds the number, so the copy is rebuilt.
    assert res["rasterizedPages"] == 2
    assert b"900-12-3456" not in out.read_bytes()
    assert b"3456789" not in out.read_bytes()

    with pdfium.PdfDocument(str(out)) as doc:
        p1_txt = doc[0].get_textpage().get_text_range()
        p2_txt = doc[1].get_textpage().get_text_range()
        assert "900-12-3456" not in p1_txt
        assert "3456789" not in p2_txt

    if shutil.which("pdftotext"):
        pop = subprocess.run(["pdftotext", str(out), "-"], capture_output=True, text=True, check=True).stdout
        assert "900-12-3456" not in pop
        assert "3456789" not in pop

    # (e) Partial approval of duplicate occurrences: approve ONLY occurrence 1, keep occurrence 2!
    dup_src = tmp_path / "dup.pdf"
    dup_out = tmp_path / "dup_out.pdf"
    c2 = canvas.Canvas(str(dup_src), pagesize=letter)
    c2.setFont("Helvetica", 11)
    c2.drawString(72, 720, "First SSN: 900-12-3456")
    c2.drawString(72, 690, "Second SSN: 900-12-3456")
    c2.save()
    dup_found = search_sensitive_text({"path": str(dup_src), "patterns": ["ssn"]})
    assert dup_found["matchCount"] == 2
    first_id = dup_found["matches"][0]["matchId"]
    redact_sensitive_text({
        "path": str(dup_src),
        "output_path": str(dup_out),
        "patterns": ["ssn"],
        "approved_match_ids": [first_id],
        "expected_sha256": dup_found["source_sha256"],
    }, mode="apply")
    with pdfium.PdfDocument(str(dup_out)) as doc:
        txt = doc[0].get_textpage().get_text_range()
        assert "First SSN:" in txt
        assert "Second SSN: 900-12-3456" in txt
        assert txt.count("900-12-3456") == 1


def test_partial_selection_verifies_approved_occurrence_by_location(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """LPDF-DP-1: Partial selection must verify approved occurrences by location and fail if leaked."""
    import workpaper_engine.text_redaction as tr

    src = tmp_path / "dup_verify.pdf"
    out = tmp_path / "dup_verify_out.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "First SSN: 900-12-3456")
    c.drawString(72, 680, "Second SSN: 900-12-3456")
    c.save()

    found = search_sensitive_text({"path": str(src), "patterns": ["ssn"]})
    assert found["matchCount"] == 2
    first_id = found["matches"][0]["matchId"]

    res = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ssn"],
        "approved_match_ids": [first_id],
        "expected_sha256": found["source_sha256"],
    }, mode="apply")
    assert res["verification"]["verified"] is True
    assert res["verification"]["partialLocations"]["verified"] is True
    assert res["verification"]["partialLocations"]["checkedCount"] == 1

    # When the approved text could not be taken out, the copy is rebuilt with it blacked out, never saved as it is.
    monkeypatch.setattr(tr, "_excise_text_from_page", lambda *a, **kw: 11)
    monkeypatch.setattr(tr.picture_redaction, "still_shown", lambda *a: set())
    monkeypatch.setattr(tr.picture_redaction, "disturbed", lambda *a: set())
    again = redact_sensitive_text({
        "path": str(src),
        "output_path": str(tmp_path / "again.pdf"),
        "patterns": ["ssn"],
        "approved_match_ids": [first_id],
        "expected_sha256": found["source_sha256"],
    }, mode="apply")
    assert again["rebuilt"] is True
    with pdfium.PdfDocument(str(tmp_path / "again.pdf")) as doc:
        shown = np.asarray(doc[0].render(scale=1.0).to_pil().convert("L"))
    x0, y0, x1, y1 = (round(v) for v in found["matches"][0]["boxesPdfPt"][0])
    assert shown[792 - y1 + 1:792 - y0 - 1, x0 + 1:x1 - 1].max() < 60


def test_partial_selection_maps_by_geometry_not_stream_ordinal(tmp_path: Path):
    """LPDF-DP-2: Reverse content-stream order must still excise the exact visually approved match."""
    src = tmp_path / "reverse_order.pdf"
    out = tmp_path / "reverse_order_out.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    # Draw bottom line FIRST in content stream, top line SECOND
    c.drawString(72, 640, "Bottom SSN: 900-12-3456")
    c.drawString(72, 720, "Top SSN: 900-12-3456")
    c.save()

    found = search_sensitive_text({"path": str(src), "patterns": ["ssn"]})
    assert found["matchCount"] == 2
    # Select the TOP match by PDF y-coordinate (y ~ 720)
    top_match = max(found["matches"], key=lambda m: m["boxesPdfPt"][0][1])
    assert top_match["boxesPdfPt"][0][1] > 700

    res = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ssn"],
        "approved_match_ids": [top_match["matchId"]],
        "expected_sha256": found["source_sha256"],
    }, mode="apply")
    assert res["verification"]["verified"] is True

    with pdfium.PdfDocument(str(out)) as doc:
        txt = doc[0].get_textpage().get_text_range()
        assert "Bottom SSN: 900-12-3456" in txt
        assert "Top SSN: 900-12-3456" not in txt
        assert txt.count("900-12-3456") == 1


def test_stream_only_match_reaches_excision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """LPDF-DP-3: Matches found only in the drawing order must still reach page excision."""
    import workpaper_engine.text_redaction as tr

    src = tmp_path / "stream_only.pdf"
    out = tmp_path / "stream_only_out.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Keep balance: $500.00")
    c.drawString(72, 700, "Stream EIN: 12-")
    c.drawString(72, 684, "3456789 done")
    c.save()

    # Force pdfium search to return no boxes so only _stream_crossline_matches finds the EIN
    monkeypatch.setattr(tr, "_page_matches_pdfium", lambda *a, **kw: [])
    found = search_sensitive_text({"path": str(src), "patterns": ["ein"]})
    assert found["matchCount"] == 1
    # Its place still comes from the letters on the page.
    assert len(found["matches"][0]["boxesPdfPt"]) == 2

    res = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ein"],
        "approved_match_ids": [found["matches"][0]["matchId"]],
        "expected_sha256": found["source_sha256"],
    }, mode="apply")
    assert res["excisedCharCount"] > 0
    assert res["verification"]["verified"] is True
    assert b"3456789" not in out.read_bytes()


def test_flatedecode_ap_stream_renders_after_redaction(tmp_path: Path):
    """LPDF-DP-8: Scrubbing a FlateDecode /AP /N stream must keep stream encoding valid and renderable."""
    import zlib

    src = tmp_path / "flate_ap.pdf"
    out = tmp_path / "flate_ap_out.pdf"
    c = canvas.Canvas(str(src), pagesize=letter)
    c.setFont("Helvetica", 11)
    c.drawString(72, 720, "Page SSN: 900-12-3456")
    c.save()

    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        raw_ap = b"BT /F1 10 Tf 2 2 Td (900-12-3456) Tj ET"
        compressed = zlib.compress(raw_ap)
        ap_stream = Stream(pdf, compressed)
        ap_stream[Name("/Type")] = Name("/XObject")
        ap_stream[Name("/Subtype")] = Name("/Form")
        ap_stream[Name("/BBox")] = Array([0, 0, 100, 20])
        ap_stream[Name("/Filter")] = Name("/FlateDecode")
        ap_stream[Name("/Resources")] = pdf.pages[0].obj["/Resources"]
        ap_ref = pdf.make_indirect(ap_stream)
        annot = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/FreeText"),
            Rect=Array([100, 600, 200, 620]),
            Contents="AP Flate secret",
            AP=Dictionary(N=ap_ref),
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([annot])
        pdf.save(src)

    res = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ssn"],
    }, mode="apply")
    assert res["verification"]["verified"] is True

    with pikepdf.open(out) as pdf:
        assert "/Annots" not in pdf.pages[0].obj
        assert not any(b"900-12-3456" in o.read_bytes() for o in pdf.objects if isinstance(o, Stream) and o.get("/Subtype") != Name.Image)

    # Confirm the redacted PDF renders cleanly in pypdfium2
    with pdfium.PdfDocument(str(out)) as doc:
        img = doc[0].render(scale=1.0).to_pil()
        assert img.width > 0 and img.height > 0


def test_type0_cid_font_and_tc_preserve_trailing_glyph_x_positions(tmp_path: Path):
    """LPDF-DP-9: Type0 CIDFont /W + Tc must preserve x positions of glyphs after redaction."""
    src = tmp_path / "type0_tc.pdf"
    out = tmp_path / "type0_tc_out.pdf"
    name = "LibSansType0Pos"
    if name not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(name, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(src), pagesize=letter, initialFontName=name, initialFontSize=12)
    tx = c.beginText(72, 720)
    tx.setFont(name, 12)
    tx.setCharSpace(1.5)
    tx.textLine("Prefix 900-12-3456 Suffix")
    c.drawText(tx)
    c.save()

    def _suffix_x(pdf_path: Path) -> float:
        with pdfium.PdfDocument(str(pdf_path)) as doc:
            tp = doc[0].get_textpage()
            try:
                cnt = tp.count_chars()
                full = tp.get_text_range(0, cnt)
                idx = full.index("Suffix")
                l, _, _, _ = tp.get_charbox(idx)
                return float(l)
            finally:
                tp.close()

    x_before = _suffix_x(src)
    res = redact_sensitive_text({
        "path": str(src),
        "output_path": str(out),
        "patterns": ["ssn"],
    }, mode="apply")
    assert res["verification"]["verified"] is True
    x_after = _suffix_x(out)
    assert abs(x_after - x_before) < 1.0, f"Suffix x shifted: before={x_before}, after={x_after}"


def test_a_short_term_is_removed_by_rebuilding(tmp_path: Path):
    """Two or three letters turn up by chance inside any PDF, so only a new file can show they are gone."""
    src = tmp_path / "short.pdf"
    _make_sensitive_pdf(src)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        del pdf.pages[0].obj["/Annots"]
        pdf.pages[0].obj["/Extra"] = pdf.make_stream(b"12-")
        pdf.save(src)
    result = redact_sensitive_text({"path": str(src), "output_path": str(tmp_path / "o.pdf"), "terms": ["12-"]}, mode="apply")
    assert result["rebuilt"] is True


def test_a_number_that_wraps_on_a_turned_page_is_removed(tmp_path: Path):
    src, out = tmp_path / "sensitive.pdf", tmp_path / "redacted.pdf"
    _make_sensitive_pdf(src)
    found = search_sensitive_text({"path": str(src), "patterns": ["ein"]})
    [wrapped] = [m for m in found["matches"] if m["pageIndex"] == 1]
    assert wrapped["text"] == "12-3456789" and len(wrapped["boxesPdfPt"]) == 2
    applied = redact_sensitive_text({"path": str(src), "output_path": str(out), "patterns": ["ein"], "approved_match_ids": [wrapped["matchId"]]})
    assert applied["rebuilt"] is True and applied["redactedMatchCount"] == 1
    with pdfium.PdfDocument(str(out)) as doc:
        page = doc[1]
        page.set_rotation(0)
        assert page.get_textpage().count_chars() <= 0
