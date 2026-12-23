"""Phase 6 tests: tagged PDF inspection, MCID/ParentTree preservation, accessible insertions, and validation."""

from __future__ import annotations

from io import BytesIO

import pikepdf
from pikepdf import Array, Dictionary, Name
from PIL import Image
import pypdfium2 as pdfium
import pytest

from workpaper_engine.accessibility_inspection import _marked_state, _structure_tree_state
from workpaper_engine.native_editor.content_parser import inspect_page
from workpaper_engine.native_editor.models import NativeEditRefusal
from workpaper_engine.native_editor.tagged_editor import (
    insert_tagged_image_bytes,
    insert_tagged_textbox_bytes,
    inspect_structure_tree,
    replace_tagged_paragraph_bytes,
    validate_tagged_consistency,
)


def _make_tagged_pdf() -> bytes:
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(Dictionary(Type=Name("/Font"), Subtype=Name("/Type1"), BaseFont=Name("/Helvetica")))
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    page.StructParents = 0

    stream = (
        b"/H1 << /MCID 0 >> BDC\n"
        b"BT /F1 14 Tf 1 0 0 1 72 720 Tm (Audit Summary) Tj ET\n"
        b"EMC\n"
        b"/P << /MCID 1 >> BDC\n"
        b"BT /F1 11 Tf 1 0 0 1 72 690 Tm (Cash balances agree to the) Tj\n"
        b"1 0 0 1 72 675 Tm (bank statements cleanly.) Tj ET\n"
        b"EMC\n"
        b"/P << /MCID 2 >> BDC\n"
        b"BT /F1 11 Tf 1 0 0 1 72 580 Tm (Conclusion: no exceptions noted.) Tj ET\n"
        b"EMC\n"
    )
    page.Contents = pdf.make_stream(stream)

    st_root = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot")))
    doc_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/Document"), P=st_root))
    h1_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/H1"), P=doc_elem, Pg=page.obj, K=0))
    p1_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=1))
    p2_elem = pdf.make_indirect(Dictionary(Type=Name("/StructElem"), S=Name("/P"), P=doc_elem, Pg=page.obj, K=2))
    doc_elem[Name("/K")] = Array([h1_elem, p1_elem, p2_elem])
    st_root[Name("/K")] = Array([doc_elem])
    st_root[Name("/ParentTree")] = pdf.make_indirect(Dictionary(Nums=Array([0, Array([h1_elem, p1_elem, p2_elem])])))
    st_root[Name("/ParentTreeNextKey")] = 1

    pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
    pdf.Root[Name("/StructTreeRoot")] = st_root

    buf = BytesIO()
    pdf.save(buf)
    return buf.getvalue()


def _png_bytes() -> bytes:
    img = Image.new("RGB", (40, 30), (40, 110, 190))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_tagged_paragraph_replace_and_reading_order_preservation():
    src = _make_tagged_pdf()
    before_val = validate_tagged_consistency(src)
    assert before_val["valid"] is True
    assert before_val["pdfUaClaimed"] is False

    with pikepdf.open(BytesIO(src)) as pdf:
        model = inspect_page(pdf, 0)
        st_info = inspect_structure_tree(pdf)
    assert model.tagged is True
    assert len(st_info["readingOrder"]) == 4  # Document, H1, P, P

    target_p = next(p for p in model.paragraphs if "Cash balances agree" in p.text)
    assert target_p.mcids == [1]

    out_bytes, meta = replace_tagged_paragraph_bytes(
        src,
        0,
        target_p.id,
        "Cash balances reconcile directly to the bank confirmation.",
        allow_expand_into_clear_space=True,
    )
    assert meta["preservedMcid"] == 1
    assert meta["preservedRole"] == "P"
    assert meta["afterValidation"]["valid"] is True
    assert meta["pixelReport"]["unauthorizedChangedPixels"] == 0

    with pikepdf.open(BytesIO(out_bytes)) as pdf_after:
        assert _marked_state(pdf_after.Root) == "marked"
        assert _structure_tree_state(pdf_after.Root) == "present"
        st_after = inspect_structure_tree(pdf_after)
        roles_after = [n["role"] for n in st_after["readingOrder"]]
        assert roles_after == ["Document", "H1", "P", "P"]
        p_node = st_after["readingOrder"][2]
        assert "Cash balances reconcile directly" in p_node["text"]


def test_tagged_insert_textbox_and_image_with_alt_text():
    src = _make_tagged_pdf()
    b1, m1 = insert_tagged_textbox_bytes(
        src,
        0,
        {"text": "Supplemental Note", "bbox": [72, 300, 260, 350], "fontSizePt": 11},
        role="P",
        reading_order_index=2,
    )
    assert m1["afterValidation"]["valid"] is True

    # Image without altText in a tagged PDF MUST be refused!
    with pytest.raises(NativeEditRefusal) as exc_alt:
        insert_tagged_image_bytes(b1, 0, _png_bytes(), {"xPt": 72, "yPt": 400, "widthPt": 80})
    assert exc_alt.value.code == "ALT_TEXT_REQUIRED"

    # With altText it succeeds and registers a /Figure node with /Alt
    b2, m2 = insert_tagged_image_bytes(
        b1,
        0,
        _png_bytes(),
        {"xPt": 72, "yPt": 400, "widthPt": 80, "altText": "Firm approval seal"},
    )
    assert m2["afterValidation"]["valid"] is True
    fig_nodes = [n for n in m2["afterValidation"]["readingOrder"] if n["role"] == "Figure"]
    assert len(fig_nodes) == 1
    assert fig_nodes[0]["altText"] == "Firm approval seal"


def test_malformed_structure_tree_refusal():
    src = _make_tagged_pdf()
    with pikepdf.open(BytesIO(src)) as pdf:
        # Break /P parent pointer on H1 so structure tree is inconsistent
        st_root = pdf.Root[Name("/StructTreeRoot")]
        doc_elem = st_root[Name("/K")][0]
        h1_elem = doc_elem[Name("/K")][0]
        h1_elem[Name("/P")] = st_root  # wrong parent!
        bad_buf = BytesIO()
        pdf.save(bad_buf)
        bad_bytes = bad_buf.getvalue()

    with pikepdf.open(BytesIO(bad_bytes)) as pdf:
        model = inspect_page(pdf, 0)
    p = next(p for p in model.paragraphs if "Cash balances" in p.text)
    with pytest.raises(NativeEditRefusal) as exc_bad:
        replace_tagged_paragraph_bytes(bad_bytes, 0, p.id, "Blocked edit")
    assert exc_bad.value.code == "TAGGED_STRUCTURE_UNSAFE"


def test_tagged_textbox_update_delete_and_actual_text_refusal(tmp_path: Path):
    from workpaper_engine.native_editor.textbox_editor import delete_text_box_bytes, update_text_box_bytes

    src = _make_tagged_pdf()
    ins, meta = insert_tagged_textbox_bytes(
        src,
        0,
        {"text": "Supplemental Note", "bbox": [72, 300, 280, 350], "fontSizePt": 11},
        role="H2",
    )
    upd, meta_u = update_text_box_bytes(ins, 0, meta["objectId"], {"text": "Updated Tag Note"})
    assert meta_u["afterValidation"]["valid"] is True
    assert any(n["role"] == "H2" and "Updated Tag Note" in (n.get("text") or "") for n in meta_u["afterValidation"]["readingOrder"])

    dels, _ = delete_text_box_bytes(upd, 0, meta["objectId"])
    doc = pdfium.PdfDocument(dels)
    txt_p = doc[0].get_textpage().get_text_range()
    doc.close()
    assert "Updated Tag Note" not in txt_p
    assert "Cash balances" in txt_p
    assert validate_tagged_consistency(dels)["valid"] is True

    # /ActualText on StructElem must refuse tagged paragraph replacement
    with pikepdf.open(BytesIO(src)) as pdf:
        st_root = pdf.Root[Name("/StructTreeRoot")]
        doc_elem = st_root[Name("/K")][0]
        p_elem = doc_elem[Name("/K")][1]
        p_elem[Name("/ActualText")] = "Override ActualText"
        abuf = BytesIO()
        pdf.save(abuf)
        actual_bytes = abuf.getvalue()
    with pikepdf.open(BytesIO(actual_bytes)) as pdf:
        pm = next(p for p in inspect_page(pdf, 0).paragraphs if "Cash balances" in p.text)
    with pytest.raises(NativeEditRefusal) as exc_act:
        replace_tagged_paragraph_bytes(actual_bytes, 0, pm.id, "Attempt overwrite")
    assert exc_act.value.code == "TAGGED_ACTUAL_TEXT_CONFLICT"

