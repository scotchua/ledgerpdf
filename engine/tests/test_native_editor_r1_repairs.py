"""Regression tests for round-1 native PDF editor review repairs (EDR-1..EDR-24)."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import sys
import numpy as np
import pikepdf
from pikepdf import Array, Dictionary, Name, Stream, String
from PIL import Image
import pypdfium2 as pdfium
import pytest

from workpaper_engine import session_store
from workpaper_engine.native_editor import api
from workpaper_engine.native_editor.content_parser import inspect_page, validate_editable_pdf
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.object_editor import (
    align_objects_bytes,
    delete_object_bytes,
    distribute_objects_bytes,
    duplicate_object_bytes,
    insert_image_bytes,
    insert_vector_bytes,
    reorder_objects_bytes,
    transform_image_bytes,
)
from workpaper_engine.native_editor.paragraph_editor import (
    join_paragraphs_bytes,
    delete_in_paragraph_bytes,
    insert_in_paragraph_bytes,
    replace_paragraph_bytes,
)
from workpaper_engine.native_editor.textbox_editor import (
    delete_text_box_bytes,
    insert_text_box_bytes,
    update_text_box_bytes,
)
from workpaper_engine.native_editor.verifier import verify_text_present_dual_readers


def _mk_pdf(
    stream_bytes: bytes,
    *,
    size: tuple[float, float] = (612, 792),
    user_unit: float | None = None,
    hook=None,
) -> bytes:
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=size)
    if user_unit is not None:
        pg.obj[Name("/UserUnit")] = user_unit
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    if hook:
        hook(pdf, pg)
    pg.Contents = pdf.make_stream(stream_bytes)
    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _render_rgb(pdf_bytes: bytes, page_index: int = 0, scale: float = 1.0) -> np.ndarray:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        return np.asarray(doc[page_index].render(scale=scale).to_pil().convert("RGB"), dtype=np.int16)


def _pdfium_text(pdf_bytes: bytes, page_index: int = 0) -> str:
    with pdfium.PdfDocument(pdf_bytes) as doc:
        tp = doc[page_index].get_textpage()
        try:
            return tp.get_text_range()
        finally:
            tp.close()


def _poppler_text(tmp_path: Path, pdf_bytes: bytes, args: list[str] | None = None) -> str | None:
    if not shutil.which("pdftotext"):
        return None
    p = tmp_path / "check.pdf"
    p.write_bytes(pdf_bytes)
    cmd = ["pdftotext", "-enc", "UTF-8", *(args or []), str(p), "-"]
    res = subprocess.run(cmd, capture_output=True, encoding="utf-8", check=False)
    return res.stdout if res.returncode == 0 else None


def _first_para(pdf_bytes: bytes, match: str | None = None):
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        model = inspect_page(pdf, 0)
    if match is None:
        return model.paragraphs[0]
    return next(p for p in model.paragraphs if match in p.text)


def test_edr1_user_unit_scales_font_size_and_reflow():
    lines = [
        b"The quarterly report describes how the company",
        b"recognized revenue and recorded its expenses in",
        b"the period under review for this engagement.",
    ]
    c = (
        b"BT /F1 12 Tf 14 TL 50 300 Td "
        + b" T* ".join(b"(" + ln + b") Tj" for ln in lines)
        + b" ET BT /F1 12 Tf 50 100 Td (Untouched) Tj ET"
    )
    src = _mk_pdf(c, size=(400, 400), user_unit=2.0)
    p = _first_para(src, "quarterly")
    assert abs(p.font_size_pt - 24.0) < 0.2
    new_text = (
        "The quarterly report describes how the company recognized revenue and "
        "recorded its costs in the period under review for this engagement."
    )
    out, _ = replace_paragraph_bytes(src, 0, p.id, new_text, allow_expand_into_clear_space=True)
    txt = _pdfium_text(out)
    assert "recorded its costs" in " ".join(txt.split())
    assert "Untouched" in txt

    # At UserUnit=0.5, saving identical text must not rewrap unexpectedly
    src_half = _mk_pdf(
        b"BT /F1 12 Tf 50 300 Td (Short line of text here) Tj ET",
        size=(400, 400),
        user_unit=0.5,
    )
    p_half = _first_para(src_half, "Short")
    assert abs(p_half.font_size_pt - 6.0) < 0.2
    out_half, _ = replace_paragraph_bytes(src_half, 0, p_half.id, p_half.text)
    assert len(_first_para(out_half).lines) == len(p_half.lines)


def test_edr2_shared_contents_array_does_not_mutate_other_page():
    pdf = pikepdf.Pdf.new()
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    arr = pdf.make_indirect(Array([pdf.make_stream(b"BT /F1 14 Tf 72 700 Td (Shared heading text) Tj ET")]))
    for _ in range(2):
        pg = pdf.add_blank_page(page_size=(612, 792))
        pg.Resources = Dictionary(Font=Dictionary(F1=f1))
        pg.obj.Contents = arr
    buf = BytesIO()
    pdf.save(buf)
    src = buf.getvalue()

    p = _first_para(src, "Shared")
    out, _ = replace_paragraph_bytes(src, 0, p.id, "Changed page one")
    assert "Changed page one" in _pdfium_text(out, 0)
    assert "Shared heading text" in _pdfium_text(out, 1)


def test_edr3_preserves_separation_indexed_and_cmyk_colors():
    def _hook(pdf, page):
        fn = Dictionary(FunctionType=2, Domain=[0, 1], C0=[0, 0, 0, 0], C1=[0, 0, 0, 1], N=1)
        page.Resources.ColorSpace = Dictionary(Cs8=Array([Name("/Separation"), Name("/Black"), Name("/DeviceCMYK"), fn]))

    sep_src = _mk_pdf(b"/Cs8 cs 1 scn BT /F1 14 Tf 72 700 Td (Total rent expense paid) Tj ET", hook=_hook)
    p = _first_para(sep_src, "Total")
    sep_out, _ = replace_paragraph_bytes(sep_src, 0, p.id, "Total rent expense")
    dark_before = int((_render_rgb(sep_src, scale=1.5).min(axis=2) < 120).sum())
    dark_after = int((_render_rgb(sep_out, scale=1.5).min(axis=2) < 120).sum())
    assert dark_before > 50 and dark_after > 50

    cmyk_src = _mk_pdf(b"0 1 1 0 k BT /F1 14 Tf 72 700 Td (Red CMYK note) Tj ET")
    pc = _first_para(cmyk_src, "CMYK")
    cmyk_out, _ = replace_paragraph_bytes(cmyk_src, 0, pc.id, "Red CMYK text")
    with pikepdf.open(BytesIO(cmyk_out)) as pdf:
        raw = b"".join(s.read_bytes() for s in (pdf.pages[0].Contents if isinstance(pdf.pages[0].Contents, Array) else [pdf.pages[0].Contents]))
    assert b"0 1 1 0 k" in raw


def _content(pdf_bytes: bytes) -> bytes:
    with pikepdf.open(BytesIO(pdf_bytes)) as pdf:
        c = pdf.pages[0].Contents
        return b"\n".join(s.read_bytes() for s in (c if isinstance(c, Array) else [c]))


@pytest.mark.parametrize("ops, expected", [
    (b"1 0 0 0 k", b"1 0 0 0 k"),
    (b"0.2 0.3 0.9 0.1 k", b"0.2 0.3 0.9 0.1 k"),
    (b"/DeviceCMYK cs 1 0 0 0 sc", b"1 0 0 0 sc"),
])
@pytest.mark.parametrize("how", ["replace", "insert", "delete", "spans"])
def test_edr3_edited_text_is_drawn_in_its_original_color(ops, expected, how):
    src = _mk_pdf(ops + b" BT /F1 24 Tf 72 700 Td (HHHH rent paid) Tj ET")
    p = _first_para(src, "HHHH")
    if how == "replace":
        out, _ = replace_paragraph_bytes(src, 0, p.id, "HHHH rent")
    elif how == "insert":
        out, _ = insert_in_paragraph_bytes(src, 0, p.id, 0, "H", allow_expand_into_clear_space=True)
    elif how == "delete":
        out, _ = delete_in_paragraph_bytes(src, 0, p.id, 9, 14)
    else:
        # What a caller sends back after reading the paragraph: the rounded public color.
        rgb = [round(c, 4) for c in p.color_rgb]
        out, _ = replace_paragraph_bytes(src, 0, p.id, spans=[{"text": "HHHH rent", "colorRgb": rgb}])
    # The operators next to the new text decide its color. The old ones also stay earlier in the page.
    drawn = _content(out).rsplit(b"BT", 1)[1]
    assert expected in drawn and b" rg" not in drawn

    def ink(b: bytes) -> list[int]:
        px = _render_rgb(b, scale=2).reshape(-1, 3).astype(int)
        return px[px.sum(axis=1).argmin()].tolist()

    assert max(abs(a - b) for a, b in zip(ink(src), ink(out))) <= 2


def test_edr3_requested_color_change_still_applies_and_requests_cannot_write_operators():
    src = _mk_pdf(b"1 0 0 0 k BT /F1 24 Tf 72 700 Td (HHHH rent paid) Tj ET")
    p = _first_para(src, "HHHH")
    out, _ = replace_paragraph_bytes(src, 0, p.id, spans=[
        {"text": "HHHH rent", "colorRgb": [1.0, 0.0, 0.0], "_colorOps": [["k", [0, 0, 0, 1]]]}])
    drawn = _content(out).rsplit(b"BT", 1)[1]
    assert b"1 0 0 rg" in drawn and b" k" not in drawn


def test_edr3_color_operands_that_round_twice_are_not_refused():
    src = _mk_pdf(b"0.123449 0.00005 0.99995 0 k BT /F1 24 Tf 72 700 Td (HHHH rent paid) Tj ET")
    p = _first_para(src, "HHHH")
    out, _ = replace_paragraph_bytes(src, 0, p.id, "HHHH rent")
    assert b"0.12345 0.00005 0.99995 0 k" in _content(out).rsplit(b"BT", 1)[1]


@pytest.mark.parametrize("elsewhere", [
    b"",
    b" 1 0 0 0 k BT /F1 24 Tf 72 500 Td (HHHH rent) Tj ET",
])
def test_edr3_save_is_refused_when_the_color_was_lost(monkeypatch, elsewhere):
    from workpaper_engine.native_editor import paragraph_editor as pe
    real = pe._emit_paragraph_operators

    def lose_color(lines, *args, **kwargs):
        emitted = real(lines, *args, **kwargs)
        return [([0, 0, 0], pikepdf.Operator("rg")) if str(op) == "k" else (a, op) for a, op in emitted]

    monkeypatch.setattr(pe, "_emit_paragraph_operators", lose_color)
    # The same words in the right color elsewhere on the page must not hide the loss.
    src = _mk_pdf(b"1 0 0 0 k BT /F1 24 Tf 72 700 Td (HHHH rent paid) Tj ET" + elsewhere)
    p = _first_para(src, "HHHH")
    with pytest.raises(NativeEditRefusal) as exc:
        replace_paragraph_bytes(src, 0, p.id, "HHHH rent")
    assert exc.value.code == "TEXT_STYLE_CHANGED"


def _effects_hook(pdf, page):
    group = pdf.make_stream(b"0.3 g 0 0 612 792 re f", Type=Name("/XObject"), Subtype=Name("/Form"),
                            BBox=Array([0, 0, 612, 792]), Group=Dictionary(S=Name("/Transparency"), CS=Name("/DeviceGray")))
    page.Resources.ExtGState = Dictionary(
        SM=Dictionary(SMask=Dictionary(S=Name("/Luminosity"), G=group)),
        BM=Dictionary(BM=Name("/Multiply")),
        OK=Dictionary(SMask=Name("/None"), BM=Name("/Normal")),
        LN=Dictionary(BM=Array([Name("/Normal")])),
        LC=Dictionary(BM=Array([Name("/Compatible"), Name("/Multiply")])),
        LU=Dictionary(BM=Array([Name("/Unknown"), Name("/Normal")])),
        LX=Dictionary(BM=Array([Name("/Unknown")])),
        LM=Dictionary(BM=Array([Name("/Multiply"), Name("/Normal")])),
        LV=Dictionary(BM=Array([Name("/Unknown"), Name("/Screen"), Name("/Normal")])),
    )
    page.Resources.XObject = Dictionary(Im=pdf.make_stream(
        b"\xff\x00\x00" * 100, Type=Name("/XObject"), Subtype=Name("/Image"), Width=10, Height=10,
        ColorSpace=Name("/DeviceRGB"), BitsPerComponent=8))


@pytest.mark.parametrize("gs, allowed", [
    (b"/SM gs", False), (b"/BM gs", False), (b"/OK gs", True), (b"/SM gs /OK gs", True),
    # A list means the first blend mode the reader knows.
    (b"/LN gs", True), (b"/LC gs", True), (b"/LU gs", True), (b"/LX gs", True), (b"/LM gs", False), (b"/LV gs", False),
])
def test_edr11_soft_masks_and_blend_modes_are_refused_not_dropped(gs, allowed):
    text_src = _mk_pdf(b"q " + gs + b" BT /F1 24 Tf 72 700 Td (HHHH rent paid) Tj ET Q", hook=_effects_hook)
    image_src = _mk_pdf(b"q " + gs + b" 60 0 0 60 100 200 cm /Im Do Q", hook=_effects_hook)
    with pikepdf.open(BytesIO(text_src)) as pdf:
        para = inspect_page(pdf, 0).paragraphs[0]
    with pikepdf.open(BytesIO(image_src)) as pdf:
        image = inspect_page(pdf, 0).images[0]
    if allowed:
        replace_paragraph_bytes(text_src, 0, para.id, "HHHH rent")
        transform_image_bytes(image_src, 0, image.id, {"dxPt": 100, "dyPt": 0})
        return
    with pytest.raises(NativeEditRefusal, match="soft mask or blend mode"):
        replace_paragraph_bytes(text_src, 0, para.id, "HHHH rent")
    with pytest.raises(NativeEditRefusal, match="soft mask or blend mode"):
        transform_image_bytes(image_src, 0, image.id, {"dxPt": 100, "dyPt": 0})


@pytest.mark.parametrize("masked", [0, 1])
def test_msk4_joining_names_the_reason_a_paragraph_cannot_be_edited(masked):
    gs = [b"/SM gs " if n == masked else b"" for n in range(2)]
    src = _mk_pdf(b"q " + gs[0] + b"BT /F1 12 Tf 72 700 Td (First paragraph here) Tj ET Q "
                  b"q " + gs[1] + b"BT /F1 12 Tf 72 660 Td (Second paragraph here) Tj ET Q", hook=_effects_hook)
    with pikepdf.open(BytesIO(src)) as pdf:
        first, second = inspect_page(pdf, 0).paragraphs
    with pytest.raises(NativeEditRefusal, match="soft mask or blend mode") as exc:
        join_paragraphs_bytes(src, 0, first.id, second.id)
    assert exc.value.code == "PARAGRAPH_UNEDITABLE"


def test_edr4_unencoded_helvetica_supports_accents_bullets_and_euro(tmp_path: Path):
    src = _mk_pdf(b"BT /F1 14 Tf 72 700 Td (The quick brown fox jumps over it) Tj ET")
    p = _first_para(src, "quick")
    target = "The cafe caf\u00e9 \u2022 \u20ac5"
    out, _ = replace_paragraph_bytes(src, 0, p.id, target)
    assert target in " ".join(_pdfium_text(out).split())
    pop = _poppler_text(tmp_path, out)
    if pop is not None:
        assert target in " ".join(pop.split())


def test_edr5_tj_negative_kern_word_gaps_preserved(tmp_path: Path):
    src = _mk_pdf(b"BT /F1 14 Tf 72 700 Td [(The)-300(quick)-300(brown)-300(fox)] TJ ET")
    p = _first_para(src)
    assert "The quick brown fox" in p.text
    out, _ = insert_in_paragraph_bytes(src, 0, p.id, len(p.text), "es", allow_expand_into_clear_space=True)
    assert "The quick brown foxes" in " ".join(_pdfium_text(out).split())
    pop = _poppler_text(tmp_path, out)
    if pop is not None:
        assert "The quick brown foxes" in " ".join(pop.split())


def test_edr6_untagged_actual_text_is_refused():
    src = _mk_pdf(
        b"/Span <</ActualText (Original amount due)>> BDC "
        b"BT /F1 14 Tf 72 700 Td (Original amount due) Tj ET EMC"
    )
    p = _first_para(src, "Original")
    with pytest.raises(NativeEditRefusal) as exc:
        replace_paragraph_bytes(src, 0, p.id, "Revised amount")
    assert exc.value.code == "PARAGRAPH_UNEDITABLE"
    assert "ActualText" in str(exc.value)


def test_edr7_refuses_expanding_beyond_clip_rect():
    src = _mk_pdf(b"60 680 300 40 re W n BT /F1 14 Tf 72 700 Td (The quick brown fox jumps) Tj ET")
    p = _first_para(src, "quick")
    with pytest.raises(NativeEditRefusal) as exc:
        replace_paragraph_bytes(
            src,
            0,
            p.id,
            "The quick brown fox jumps over the lazy dog and then it goes home to sleep in the yard",
            allow_expand_into_clear_space=True,
        )
    assert exc.value.code == "PARAGRAPH_CLIPPED"


def test_edr8_refuses_editing_white_boxed_occluded_paragraph():
    src = _mk_pdf(
        b"BT /F1 14 Tf 72 700 Td (Hidden confidential text) Tj ET "
        b"1 g 68 692 220 26 re f"
    )
    p = _first_para(src, "Hidden")
    with pytest.raises(NativeEditRefusal) as exc:
        replace_paragraph_bytes(src, 0, p.id, "Visible replacement")
    assert exc.value.code == "PARAGRAPH_OCCLUDED"


def test_edr9_direct_v_signature_dictionary_is_refused():
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    sig_val = Dictionary(Type=Name("/Sig"), Filter=Name("/Adobe.PPKLite"), ByteRange=Array([0, 10, 20, 30]))
    field = pdf.make_indirect(
        Dictionary(
            Type=Name("/Annot"),
            Subtype=Name("/Widget"),
            FT=Name("/Sig"),
            T=String("Sig1"),
            Rect=Array([72, 72, 200, 120]),
            V=sig_val,
        )
    )
    pg.obj[Name("/Annots")] = Array([field])
    pdf.Root[Name("/AcroForm")] = Dictionary(Fields=Array([field]), SigFlags=3)
    with pytest.raises(NativeEditRefusal) as exc:
        validate_editable_pdf(pdf)
    assert exc.value.code == "UNSUPPORTED_SIGNED"


def test_edr10_textbox_ignores_dirty_prior_graphics_and_text_state():
    src = _mk_pdf(b"0.5 0 0 0.5 0 0 cm BT 3 Tr 50 Tz 2 Tc (Dirty prior state) Tj ET")
    out, meta = insert_text_box_bytes(
        src,
        0,
        {"text": "Clean visible note", "bbox": [72, 300, 260, 360], "fontFamily": "Liberation Sans", "fontSizePt": 12},
    )
    assert meta["objectId"]
    verify_text_present_dual_readers(out, 0, "Clean visible note")


def test_edr11_native_image_pure_translate_preserves_transform_and_refuses_rotate():
    im_buf = BytesIO()
    im = Image.new("RGB", (32, 32), (20, 60, 200))
    im.save(im_buf, "PNG")
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    xobj = Stream(pdf, im.tobytes())
    xobj[Name("/Type")] = Name("/XObject")
    xobj[Name("/Subtype")] = Name("/Image")
    xobj[Name("/Width")] = 32
    xobj[Name("/Height")] = 32
    xobj[Name("/ColorSpace")] = Name("/DeviceRGB")
    xobj[Name("/BitsPerComponent")] = 8
    pg.Resources = Dictionary(XObject=Dictionary(Im1=pdf.make_indirect(xobj)))
    # Mirrored horizontally (-80) + positioned
    pg.Contents = pdf.make_stream(b"q -80 0 0 80 200 500 cm /Im1 Do Q")
    buf = BytesIO()
    pdf.save(buf)
    src = buf.getvalue()

    with pikepdf.open(BytesIO(src)) as p:
        img = inspect_page(p, 0).images[0]
    # Pure translate (dxPt/dyPt) keeps mirror transform intact
    moved, _ = transform_image_bytes(src, 0, img.id, {"dxPt": 20, "dyPt": 0})
    assert moved != src
    with pikepdf.open(BytesIO(moved)) as pm:
        contents = pm.pages[0].Contents
        raw_moved = b"".join(s.read_bytes() for s in contents) if isinstance(contents, Array) else contents.read_bytes()
    assert b"-80" in raw_moved
    # Non-translate rotation on mirrored native image is refused explicitly
    with pytest.raises(NativeEditRefusal) as exc:
        transform_image_bytes(src, 0, img.id, {"rotationDeg": 90})
    assert exc.value.code == "UNSUPPORTED_NATIVE_IMAGE_TRANSFORM"


def test_edr12_all_object_operations_return_rects_and_flag_evidence():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    base = buf.getvalue()

    im_buf = BytesIO()
    Image.new("RGB", (24, 24), (200, 40, 40)).save(im_buf, "PNG")
    b1, im_meta = insert_image_bytes(base, 0, im_buf.getvalue(), {"bbox": [100, 100, 180, 180]})
    b2, tb_meta = insert_text_box_bytes(b1, 0, {"text": "TB", "bbox": [100, 200, 220, 240]}, refuse_overlap=False)
    b3, v_meta = insert_vector_bytes(b2, 0, {"shape": "rectangle", "bbox": [120, 120, 210, 210], "fillRgb": [0, 0, 1]}, refuse_overlap=False)

    _, tb_upd = update_text_box_bytes(b3, 0, tb_meta["objectId"], {"yPt": 300}, refuse_overlap=False)
    assert "beforeRect" in tb_upd and "afterRect" in tb_upd
    _, tb_del = delete_text_box_bytes(b3, 0, tb_meta["objectId"])
    assert "beforeRect" in tb_del
    _, im_del = delete_object_bytes(b3, 0, im_meta["objectId"])
    assert "beforeRect" in im_del
    _, al_meta = align_objects_bytes(b3, 0, [im_meta["objectId"], v_meta["objectId"]], "right")
    assert al_meta.get("editedRects")
    _, re_meta = reorder_objects_bytes(b3, 0, v_meta["objectId"], "send_to_back")
    assert "beforeRect" in re_meta


def test_edr14_damaged_binder_session_is_refused(tmp_path: Path):
    pdf = pikepdf.Pdf.new()
    pg = pdf.add_blank_page(page_size=(612, 792))
    f1 = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    pg.Resources = Dictionary(Font=Dictionary(F1=f1))
    pg.Contents = pdf.make_stream(b"BT /F1 11 Tf 72 700 Td (Binder text) Tj ET")
    session_store.embed_session(pdf, {"formatVersion": 14, "pages": [{"id": "p1", "status": "prepared"}], "tapes": []})
    # Corrupt BOTH embedded session attachment anchors (catalog + page /AF)
    pdf.attachments[session_store.PAYLOAD_NAME] = b"{corrupt json"
    for spec in pg.obj.get(Name("/AF")) or []:
        if str(spec.get(Name("/UF")) or spec.get(Name("/F")) or "") == session_store.PAYLOAD_NAME:
            ef = spec.get(Name("/EF"))
            if isinstance(ef, Dictionary) and Name("/F") in ef:
                ef[Name("/F")] = pdf.make_stream(b"{corrupt json")
    p = tmp_path / "damaged.pdf"
    pdf.save(p)
    with pytest.raises(NativeEditRefusal) as exc:
        api.native_edit_inspect({"path": str(p), "pageIndex": 0, "includePageImage": False})
    assert exc.value.code == "DAMAGED_BINDER_SESSION"


@pytest.mark.skipif(sys.platform == "win32", reason="symlink test requires POSIX")
def test_edr15_approved_output_roots_blocks_symlink_escape(tmp_path: Path):
    approved = tmp_path / "approved"
    outside = tmp_path / "outside"
    approved.mkdir()
    outside.mkdir()
    sym = approved / "escape"
    sym.symlink_to(outside)
    src = approved / "src.pdf"
    src.write_bytes(_mk_pdf(b"BT /F1 11 Tf 72 700 Td (Original memo) Tj ET"))
    para = _first_para(src.read_bytes())
    prev = api.native_edit_preview({
        "path": str(src),
        "pageIndex": 0,
        "operations": [{"kind": "replace_paragraph", "paragraphId": para.id, "text": "Revised text", "allowExpandIntoClearSpace": True}],
    })
    with pytest.raises(NativeEditRefusal) as exc:
        api.native_edit_apply({
            "path": str(src),
            "expectedSha256": prev["sha256"],
            "pageIndex": 0,
            "operations": [{"kind": "replace_paragraph", "paragraphId": para.id, "text": "Revised text", "allowExpandIntoClearSpace": True}],
            "previewId": prev["previewId"],
            "output": str(sym / "escaped.pdf"),
            "approved_output_roots": [str(approved)],
            "actor": "agent",
        })
    assert exc.value.code == "PATH_OUTSIDE_ROOT"
    assert not (outside / "escaped.pdf").exists()


def test_edr16_flow_text_joins_soft_wraps():
    src = _mk_pdf(
        b"BT /F1 12 Tf 14 TL 72 700 Td "
        b"(This is a soft wrapped sentence that) Tj T* "
        b"(continues smoothly onto the next line.) Tj ET"
    )
    p = _first_para(src)
    assert "\n" not in p.flow_text
    assert "that continues smoothly" in p.flow_text


def test_edr18_scaled_cm_block_keeps_reading_order(tmp_path: Path):
    src = _mk_pdf(
        b"q 0.5 0 0 0.5 0 0 cm "
        b"BT /F1 28 Tf 144 1400 Td (First paragraph here) Tj ET "
        b"BT /F1 28 Tf 144 1200 Td (Second paragraph here) Tj ET "
        b"BT /F1 28 Tf 144 1000 Td (Third one) Tj ET Q"
    )
    p = _first_para(src, "First")
    out, _ = replace_paragraph_bytes(src, 0, p.id, "First paragraph")
    pop_raw = _poppler_text(tmp_path, out, ["-raw"])
    if pop_raw is not None:
        i1 = pop_raw.find("First paragraph")
        i2 = pop_raw.find("Second paragraph")
        i3 = pop_raw.find("Third one")
        assert 0 <= i1 < i2 < i3


def test_edr19_delete_rotated_image_succeeds():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    im_buf = BytesIO()
    Image.new("RGB", (40, 20), (10, 120, 40)).save(im_buf, "PNG")
    for rot in (30, 90):
        with_img, meta = insert_image_bytes(buf.getvalue(), 0, im_buf.getvalue(), {"bbox": [150, 150, 230, 190], "rotationDeg": rot})
        deleted, dmeta = delete_object_bytes(with_img, 0, meta["objectId"])
        assert dmeta["deletedObjectId"] == meta["objectId"]
        assert "beforeRect" in dmeta
        with pikepdf.open(BytesIO(deleted)) as p:
            assert len(inspect_page(p, 0).images) == 0


def test_edr20_distinct_ids_for_two_lines():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    b1, m1 = insert_vector_bytes(buf.getvalue(), 0, {"shape": "line", "x1Pt": 72, "y1Pt": 100, "x2Pt": 220, "y2Pt": 100})
    _, m2 = insert_vector_bytes(b1, 0, {"shape": "line", "x1Pt": 72, "y1Pt": 130, "x2Pt": 220, "y2Pt": 130})
    assert m1["objectId"] != m2["objectId"]


def test_edr21_z_order_works_across_separate_streams():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    b1, r1 = insert_vector_bytes(buf.getvalue(), 0, {"shape": "rectangle", "bbox": [100, 100, 200, 200], "fillRgb": [1, 0, 0]})
    b2, r2 = insert_vector_bytes(b1, 0, {"shape": "rectangle", "bbox": [150, 150, 250, 250], "fillRgb": [0, 0, 1]}, refuse_overlap=False)
    # Before reorder: blue (r2) is on top at overlap center (175, 175)
    px_before = _render_rgb(b2, scale=1.0)[175, 175]
    assert px_before[2] > px_before[0]
    reordered, _ = reorder_objects_bytes(b2, 0, r1["objectId"], "bring_to_front")
    px_after = _render_rgb(reordered, scale=1.0)[175, 175]
    assert px_after[0] > px_after[2]


def test_edr22_rotated_textbox_out_of_bounds_refused():
    src = _mk_pdf(b"")
    with pytest.raises(NativeEditRefusal) as exc:
        insert_text_box_bytes(src, 0, {"text": "Clipped rotated box", "bbox": [10, 10, 210, 40], "rotationDeg": 90})
    assert exc.value.code == "OUT_OF_PAGE_BOUNDS"


def test_edr23_duplicate_rectangle_preserves_size_and_align_dedupes():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    b1, r1 = insert_vector_bytes(buf.getvalue(), 0, {"shape": "rectangle", "bbox": [100, 100, 180, 160], "strokeRgb": [0, 0, 0], "lineWidth": 4})
    b2, dup = duplicate_object_bytes(b1, 0, r1["objectId"], dx_pt=100, dy_pt=0)
    # Duplicate must preserve exact visual width/height of original (80 + 2*stroke_pad = 86)
    assert abs((dup["bbox"][2] - dup["bbox"][0]) - (r1["bbox"][2] - r1["bbox"][0])) < 0.01
    assert abs((dup["bbox"][3] - dup["bbox"][1]) - (r1["bbox"][3] - r1["bbox"][1])) < 0.01
    with pytest.raises(NativeEditRefusal) as exc:
        align_objects_bytes(b2, 0, [r1["objectId"], r1["objectId"]], "left")
    assert exc.value.code == "INSUFFICIENT_SELECTION"


def test_edr24_adobe_cmyk_and_16bit_gray_colors_preserved():
    pdf = pikepdf.Pdf.new()
    pdf.add_blank_page(page_size=(612, 792))
    buf = BytesIO()
    pdf.save(buf)
    base = buf.getvalue()

    # 16-bit grayscale PNG (mid-gray ~32768 -> ~128, not clipped to 255 white)
    g16 = np.full((32, 32), 32768, dtype=np.uint16)
    g_buf = BytesIO()
    Image.fromarray(g16).save(g_buf, "PNG")
    out_g, _ = insert_image_bytes(base, 0, g_buf.getvalue(), {"bbox": [100, 100, 164, 164]})
    px_g = _render_rgb(out_g, scale=1.0)[132, 132]
    assert 90 <= int(px_g[0]) <= 165

    # Adobe CMYK JPEG
    c_buf = BytesIO()
    Image.new("RGB", (40, 40), (255, 0, 0)).convert("CMYK").save(c_buf, "JPEG", quality=95)
    out_c, _ = insert_image_bytes(base, 0, c_buf.getvalue(), {"bbox": [100, 100, 140, 140]})
    px_c = _render_rgb(out_c, scale=1.0)[120, 120]
    assert int(px_c[0]) > 180 and int(px_c[1]) < 60 and int(px_c[2]) < 60


def test_verifier_rejects_glued_words_without_whitespace():
    src = _mk_pdf(b"BT /F1 12 Tf 72 700 Td (Helloworld) Tj ET")
    with pytest.raises(NativeEditRefusal) as exc:
        verify_text_present_dual_readers(src, 0, "Hello world")
    assert exc.value.code == "TEXT_VERIFICATION_FAILED"
