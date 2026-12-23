"""Phase 1 tests: PDF content stream parsing, glyph reconstruction, geometry, Form XObjects, hit testing."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream
import pypdfium2 as pdfium
import pytest

from workpaper_engine.native_editor import (
    SCHEMA_VERSION,
    NativeEditRefusal,
    hit_test,
    inspect_document,
    inspect_page,
)
from workpaper_engine.native_editor.api import (
    _canonical_preview_id,
    native_edit_apply,
    native_edit_inspect,
    native_edit_preview,
)


def _pdf_bytes(builder) -> bytes:
    pdf = pikepdf.Pdf.new()
    builder(pdf)
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("clip_streams", "visible"),
    [
        pytest.param((b"1 0 -1 1 0 0 cm 100 50 75 100 re W n 1 0 1 1 0 0 cm",), False, id="shear"),
        pytest.param((b".8 .6 -.6 .8 160 80 cm 0 0 100 100 re W n .8 -.6 .6 .8 -176 32 cm",),
                     False, id="rotated"),
        pytest.param((b"0 0 300 300 re", b"70 70 110 100 re W* n"), False, id="split-compound-hole"),
        pytest.param((b"0 0 300 300 re W", b"n 0 0 20 20 re W n"), False, id="split-intersection"),
        pytest.param((b"1 0 1 1 0 0 cm 0 0 0 300 re W n 1 0 -1 1 0 0 cm",), False, id="degenerate"),
        pytest.param((b"0 0 300 300 re W n",), True, id="ordinary"),
        pytest.param((b"0 1 -1 0 300 0 cm 0 0 300 300 re W n 0 -1 1 0 0 300 cm",), True, id="axis-swap"),
        pytest.param((b"300 0 -300 300 re W n",), True, id="reflected"),
        pytest.param((b"1 0 1 1 0 0 cm -100 0 300 300 re 1 0 -1 1 0 0 cm W n",), True, id="contained-shear"),
        pytest.param((b"q 0 0 20 20 re W n", b"Q"), True, id="restored"),
        pytest.param((b"q 0 0 300 300 re 70 70 110 100 re W* n Q",), True, id="restored-compound"),
    ],
)
def test_native_paragraph_requires_proven_clip_containment(tmp_path, clip_streams, visible):
    def build(pdf: pikepdf.Pdf) -> None:
        page = pdf.add_blank_page(page_size=(300, 300))
        font = Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))
        page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
        content = list(clip_streams)
        content[0] = b"q " + content[0]
        content[-1] += b" BT /F1 14 Tf 110 100 Td (X) Tj ET Q"
        page.Contents = Array(pdf.make_stream(stream) for stream in content)

    source = tmp_path / "source.pdf"
    output = tmp_path / "edited.pdf"
    data = _pdf_bytes(build)
    source.write_bytes(data)
    with pdfium.PdfDocument(data) as pdf:
        assert (pdf[0].render(scale=2).to_pil().convert("L").getextrema()[0] < 255) is visible

    paragraph, = native_edit_inspect({"path": str(source), "includePageImage": False})["page"]["paragraphs"]
    assert paragraph["editable"] is visible
    op = {"kind": "replace_paragraph", "paragraphId": paragraph["id"], "text": "A"}
    digest = sha256(data).hexdigest()
    request = {"path": str(source), "expectedSha256": digest, "operations": [op]}
    if visible:
        preview = native_edit_preview(request)
        native_edit_apply({**request, "output": str(output), "previewId": preview["previewId"],
                           "expectedEditedSha256": preview["editedSha256"]})
        with pdfium.PdfDocument(str(output)) as pdf:
            page = pdf[0]
            assert page.get_textpage().get_text_range().strip() == "A"
            assert page.render(scale=2).to_pil().convert("L").getextrema()[0] < 255
    else:
        with pytest.raises(NativeEditRefusal, match="clipped text") as preview_refusal:
            native_edit_preview(request)
        assert preview_refusal.value.code == "PARAGRAPH_UNEDITABLE"
        with pytest.raises(NativeEditRefusal, match="clipped text") as apply_refusal:
            native_edit_apply({**request, "output": str(output), "previewId": _canonical_preview_id(digest, 0, [op])})
        assert apply_refusal.value.code == "PARAGRAPH_UNEDITABLE"
        assert not output.exists()
    assert source.read_bytes() == data


def test_tj_tj_array_tc_tw_tz_ts_and_tm_glyph_positions():
    def build(pdf: pikepdf.Pdf) -> None:
        page = pdf.add_blank_page(page_size=(612, 792))
        font = Dictionary(
            Type=Name("/Font"),
            Subtype=Name("/Type1"),
            BaseFont=Name("/Helvetica"),
            Encoding=Name("/WinAnsiEncoding"),
        )
        page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
        stream = (
            b"BT\n"
            b"/F1 12 Tf\n"
            b"1 0 0 1 72 700 Tm\n"
            b"(Hello World) Tj\n"
            b"2 Tc 4 Tw 120 Tz 3 Ts\n"
            b"0 -24 Td\n"
            b"[(AB) -120 (CD)] TJ\n"
            b"ET\n"
        )
        page.Contents = pdf.make_stream(stream)

    data = _pdf_bytes(build)
    with pikepdf.open(BytesIO(data)) as pdf:
        model = inspect_page(pdf, 0)

    assert model.schema_version == SCHEMA_VERSION
    assert len(model.runs) == 2
    r0, r1 = model.runs
    assert r0.text == "Hello World"
    assert r0.baseline_user == pytest.approx((72.0, 700.0), abs=0.01)
    assert r0.baseline_visual == pytest.approx((72.0, 92.0), abs=0.05)
    assert len(r0.glyphs) == len("Hello World")
    # Monotonically increasing x origins for left-to-right text
    xs0 = [g.origin_visual[0] for g in r0.glyphs]
    assert xs0 == sorted(xs0)
    assert r0.glyphs[0].advance_visual > 0

    assert r1.text == "ABCD"
    assert r1.char_space == pytest.approx(2.0)
    assert r1.word_space == pytest.approx(4.0)
    assert r1.horiz_scale == pytest.approx(1.2)
    assert r1.text_rise == pytest.approx(3.0)
    # Text rise shifts glyph baseline visually upward (smaller visual y)
    assert r1.glyphs[0].origin_visual[1] < r1.baseline_visual[1]
    # Kerning adjustment -120 in TJ increases gap between B and C
    gap_ab = r1.glyphs[1].origin_visual[0] - r1.glyphs[0].origin_visual[0]
    gap_bc = r1.glyphs[2].origin_visual[0] - r1.glyphs[1].origin_visual[0]
    assert gap_bc > gap_ab

    # Compare against PDFium character boxes
    doc = pdfium.PdfDocument(data)
    try:
        tp = doc[0].get_textpage()
        assert "Hello World" in tp.get_text_range()
        assert "ABCD" in tp.get_text_range()
        tp.close()
    finally:
        doc.close()


def test_tounicode_bfchar_bfrange_and_differences():
    def build(pdf: pikepdf.Pdf) -> None:
        page = pdf.add_blank_page(page_size=(612, 792))
        cmap_data = (
            b"/CIDInit /ProcSet findresource begin\n"
            b"12 dict begin\n"
            b"begincmap\n"
            b"1 begincodespacerange\n"
            b"<01> <FF>\n"
            b"endcodespacerange\n"
            b"2 beginbfchar\n"
            b"<01> <00660069>\n"
            b"<02> <20AC>\n"
            b"endbfchar\n"
            b"1 beginbfrange\n"
            b"<10> <12> <0041>\n"
            b"endbfrange\n"
            b"endcmap\n"
        )
        font = Dictionary(
            Type=Name("/Font"),
            Subtype=Name("/TrueType"),
            BaseFont=Name("/ABCDEF+CustomAccounting"),
            FirstChar=1,
            LastChar=18,
            Widths=Array([600] * 18),
            ToUnicode=pdf.make_stream(cmap_data),
        )
        diff_font = Dictionary(
            Type=Name("/Font"),
            Subtype=Name("/Type1"),
            BaseFont=Name("/Helvetica"),
            Encoding=Dictionary(
                Type=Name("/Encoding"),
                BaseEncoding=Name("/WinAnsiEncoding"),
                Differences=Array([160, Name("/Euro"), Name("/emdash")]),
            ),
        )
        page.Resources = Dictionary(
            Font=Dictionary(
                F1=pdf.make_indirect(font),
                F2=pdf.make_indirect(diff_font),
            )
        )
        page.Contents = pdf.make_stream(
            b"BT /F1 11 Tf 72 700 Td <0102101112> Tj 0 -20 Td /F2 11 Tf <A0A1> Tj ET"
        )

    data = _pdf_bytes(build)
    with pikepdf.open(BytesIO(data)) as pdf:
        model = inspect_page(pdf, 0)

    assert model.fonts["F1"].is_subset is True
    assert model.fonts["F1"].subset_tag == "ABCDEF"
    assert model.fonts["F1"].has_tounicode is True
    assert model.runs[0].text == "fi\u20acABC"
    assert model.runs[1].text == "\u20ac\u2014"


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_rotated_and_cropped_pages_plus_inherited_rotate(rotate: int):
    def build(pdf: pikepdf.Pdf) -> None:
        page = pdf.add_blank_page(page_size=(612, 792))
        page.CropBox = Array([36, 36, 576, 756])
        # Put /Rotate on the parent /Pages tree node to verify inheritance!
        pdf.Root.Pages.Rotate = rotate
        font = Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))
        page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
        page.Contents = pdf.make_stream(b"BT /F1 12 Tf 100 700 Td (Rotated Check) Tj ET")

    data = _pdf_bytes(build)
    with pikepdf.open(BytesIO(data)) as pdf:
        model = inspect_page(pdf, 0)

    assert model.rotation == rotate
    assert model.crop_box == (36.0, 36.0, 576.0, 756.0)
    run = model.runs[0]
    assert 0.0 <= run.bbox_visual.left < run.bbox_visual.right <= model.display_width_pt
    assert 0.0 <= run.bbox_visual.top < run.bbox_visual.bottom <= model.display_height_pt
    # Hit testing at the center of the visual bounding box must find the run!
    cx, cy = run.bbox_visual.center
    hits = hit_test(model, cx, cy)
    assert any(h["id"] == run.id for h in hits)


def test_multiple_content_streams_nested_form_xobjects_and_duplicate_occurrences():
    def build(pdf: pikepdf.Pdf) -> None:
        page = pdf.add_blank_page(page_size=(612, 792))
        font = Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"))
        font_ref = pdf.make_indirect(font)

        # Shared 1x1 RGB image XObject
        img = Stream(
            pdf,
            b"\xff\x00\x00",
            Type=Name("/XObject"),
            Subtype=Name("/Image"),
            Width=1,
            Height=1,
            ColorSpace=Name("/DeviceRGB"),
            BitsPerComponent=8,
        )
        img_ref = pdf.make_indirect(img)

        # Nested Form XObject invoking duplicate text + image
        form = Stream(
            pdf,
            b"BT /F1 10 Tf 0 0 Td (Shared Badge) Tj ET q 20 0 0 20 0 15 cm /Im1 Do Q",
            Type=Name("/XObject"),
            Subtype=Name("/Form"),
            BBox=Array([0, 0, 100, 40]),
            Resources=Dictionary(Font=Dictionary(F1=font_ref), XObject=Dictionary(Im1=img_ref)),
        )
        form_ref = pdf.make_indirect(form)
        page.Resources = Dictionary(Font=Dictionary(F1=font_ref), XObject=Dictionary(Fm1=form_ref, Im1=img_ref))

        s1 = pdf.make_stream(b"BT /F1 12 Tf 72 720 Td ($8,175.00) Tj 0 -20 Td ($8,175.00) Tj ET")
        s2 = pdf.make_stream(
            b"q 1 0 0 1 72 600 cm /Fm1 Do Q\n"
            b"q 1 0 0 1 300 600 cm /Fm1 Do Q\n"
            b"q 40 0 0 40 450 500 cm /Im1 Do Q\n"
        )
        page.Contents = Array([s1, s2])

    data = _pdf_bytes(build)
    with pikepdf.open(BytesIO(data)) as pdf:
        model = inspect_page(pdf, 0)

    assert model.streams_count == 2
    assert len(model.runs) == 4
    dup_runs = [r for r in model.runs if r.text == "$8,175.00"]
    assert len(dup_runs) == 2
    assert dup_runs[0].id != dup_runs[1].id
    assert dup_runs[0].bbox_visual.top != dup_runs[1].bbox_visual.top

    form_runs = [r for r in model.runs if r.text == "Shared Badge"]
    assert len(form_runs) == 2
    assert form_runs[0].id != form_runs[1].id
    assert form_runs[0].form_chain and form_runs[1].form_chain
    assert form_runs[0].bbox_visual.left < form_runs[1].bbox_visual.left

    # 3 total image occurrences (2 inside Form XObject invocations + 1 direct) sharing 1 XObject
    assert len(model.images) == 3
    assert len({im.id for im in model.images}) == 3
    assert all(im.shared_count == 3 for im in model.images)


def test_refusals_for_encrypted_signed_xfa_and_corrupt_pdfs(tmp_path: Path):
    # 1. Encrypted PDF
    enc_path = tmp_path / "encrypted.pdf"
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page()
    pdf.save(enc_path, encryption=pikepdf.Encryption(owner="owner", user="user", R=6))
    with pytest.raises(NativeEditRefusal) as exc_enc:
        inspect_document(str(enc_path))
    assert exc_enc.value.code == "UNSUPPORTED_ENCRYPTED"

    # 2. Signed PDF (/Sig + /ByteRange)
    signed_bytes = _pdf_bytes(
        lambda p: (
            p.add_blank_page(),
            p.Root.__setitem__(
                Name("/AcroForm"),
                Dictionary(
                    Fields=Array([
                        p.make_indirect(
                            Dictionary(
                                Type=Name("/Annot"),
                                Subtype=Name("/Widget"),
                                FT=Name("/Sig"),
                                V=p.make_indirect(Dictionary(Type=Name("/Sig"), ByteRange=Array([0, 10, 20, 30]))),
                            )
                        )
                    ])
                ),
            ),
        )
    )
    with pytest.raises(NativeEditRefusal) as exc_sig:
        inspect_document(signed_bytes)
    assert exc_sig.value.code == "UNSUPPORTED_SIGNED"

    # 3. Dynamic XFA PDF
    xfa_bytes = _pdf_bytes(
        lambda p: (
            p.add_blank_page(),
            p.Root.__setitem__(Name("/AcroForm"), Dictionary(XFA=p.make_stream(b"<xdp/>"))),
        )
    )
    with pytest.raises(NativeEditRefusal) as exc_xfa:
        inspect_document(xfa_bytes)
    assert exc_xfa.value.code == "UNSUPPORTED_XFA"

    # 4. Corrupt PDF
    with pytest.raises(NativeEditRefusal) as exc_bad:
        inspect_document(b"%PDF-1.7\nnot a valid pdf")
    assert exc_bad.value.code == "CORRUPT_PDF"


def test_afm_widths_standard_encoding_diffs_and_uneditable_runs():
    # Helvetica 'i' vs 'W' widths from ReportLab AFM + unknown /Differences -> U+FFFD + Tr 3 uneditable + OFF /OC
    def build(pdf: pikepdf.Pdf) -> None:
        pg = pdf.add_blank_page(page_size=(612, 792))
        enc = pdf.make_indirect(Dictionary(Type=Name("/Encoding"), BaseEncoding=Name("/StandardEncoding"), Differences=Array([65, Name("/TotallyUnknownGlyphName")])))
        f_std = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
        f_dif = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica"), Encoding=enc))
        pg.Resources = Dictionary(Font=Dictionary(F1=f_std, F2=f_dif))
        ocg_off = pdf.make_indirect(Dictionary(Type=Name("/OCG"), Name="HiddenLayer"))
        pdf.Root[Name("/OCProperties")] = Dictionary(
            OCGs=Array([ocg_off]),
            D=Dictionary(BaseState=Name("/ON"), OFF=Array([ocg_off])),
        )
        pg.Resources[Name("/Properties")] = Dictionary(OC1=ocg_off)
        pg.Contents = Array([
            pdf.make_stream(
                b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (i) Tj 1 0 0 1 72 700 Tm (W) Tj "
                b"/F2 12 Tf 1 0 0 1 72 680 Tm (A) Tj "
                b"/F1 12 Tf 3 Tr 1 0 0 1 72 660 Tm (Invisible) Tj 0 Tr ET\n"
                b"/OC /OC1 BDC BT /F1 12 Tf 1 0 0 1 72 640 Tm (OffLayer) Tj ET EMC\n"
                b"BT /F1 12 Tf 1 0 0 1 72 600 Tm (Split) Tj\n"
            ),
            pdf.make_stream(b"ET\n"),
        ])

    data = _pdf_bytes(build)
    with pikepdf.open(BytesIO(data)) as pdf:
        m = inspect_page(pdf, 0)
    r_i = next(r for r in m.runs if r.text == "i")
    r_w = next(r for r in m.runs if r.text == "W")
    assert r_w.bbox_visual.width > r_i.bbox_visual.width * 2.0
    r_unk = next(r for r in m.runs if r.font_resource == "F2")
    assert "\ufffd" in r_unk.text and r_unk.editable is False
    r_tr3 = next(r for r in m.runs if r.text == "Invisible")
    assert r_tr3.render_mode == 3 and r_tr3.editable is False
    r_oc = next(r for r in m.runs if r.text == "OffLayer")
    assert r_oc.oc_hidden is True and r_oc.editable is False
    r_cross = next(r for r in m.runs if r.text == "Split")
    assert r_cross.editable is False

