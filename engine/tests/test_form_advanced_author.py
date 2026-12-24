"""Advanced AcroForm authoring verification tests (FORM-04 & FORM-05)."""
from __future__ import annotations

import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pypdf
import pypdfium2 as pdfium
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import (
    FormAuthorRefusal,
    form_author_apply,
    form_author_draft_fill,
    form_author_preview,
)
from workpaper_engine.form_copy import FormCopyRefusal, form_batch_apply, form_batch_preview, form_fields


def _sha(path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_worksheet(path, pages=3, *, with_struct=True, with_bookmarks=True, with_annot=True):
    c = Canvas(str(path), pagesize=(612, 792), invariant=1)
    for n in range(1, pages + 1):
        c.setFont("Helvetica", 12)
        c.drawString(72, 740, f"Synthetic Tax Workpaper Page {n}")
        if with_bookmarks:
            c.bookmarkPage(f"p{n}")
            c.addOutlineEntry(f"Schedule Page {n}", f"p{n}", level=0)
        c.showPage()
    c.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        if with_struct:
            pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
            pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot"), K=Array([])))
        if with_annot:
            note = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Text"),
                Rect=Array([50, 50, 74, 74]),
                Contents=String("Audit tick note"),
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([note])
        pdf.save(path)


def test_author_all_six_kinds_metadata_tab_order_and_preservation(tmp_path):
    src = tmp_path / "worksheet.pdf"
    out = tmp_path / "fillable.pdf"
    _make_worksheet(src, pages=2)
    digest = _sha(src)

    fields = [
        {
            "kind": "signature",
            "name": "preparer_sig",
            "description": "Preparer signature slot",
            "page_number": 1,
            "rect": [0.1, 0.80, 0.35, 0.06],
            "tab_index": 5,
        },
        {
            "kind": "dropdown",
            "name": "filing_status",
            "description": "Tax filing status",
            "required": True,
            "page_number": 1,
            "rect": [0.1, 0.15, 0.30, 0.05],
            "options": [
                {"value": "S", "label": "Single"},
                {"value": "MFJ", "label": "Married Filing Jointly"},
            ],
            "default_value": "S",
            "tab_index": 0,
        },
        {
            "kind": "date",
            "name": "period_end",
            "description": "Tax period end date",
            "required": True,
            "date_format": "MM/DD/YYYY",
            "default_value": "2025-12-31",
            "page_number": 1,
            "rect": [0.5, 0.15, 0.25, 0.05],
            "tab_index": 1,
        },
        {
            "kind": "radio",
            "name": "basis",
            "description": "Accounting basis",
            "page_number": 1,
            "rect": [0.1, 0.30, 0.45, 0.06],
            "default_value": "Accrual",
            "options": [
                {"value": "Cash", "label": "Cash basis", "rect": [0.1, 0.30, 0.04, 0.03], "tab_index": 2},
                {"value": "Accrual", "label": "Accrual basis", "rect": [0.3, 0.30, 0.04, 0.03], "tab_index": 3},
            ],
        },
        {
            "kind": "text",
            "name": "revenue",
            "description": "Gross revenue",
            "format": {"kind": "currency", "decimals": 2, "thousands_sep": True, "negative_style": "parens"},
            "default_value": "12500",
            "page_number": 1,
            "rect": [0.1, 0.45, 0.25, 0.05],
            "tab_index": 4,
        },
        {
            "kind": "text",
            "name": "doubled_rev",
            "description": "Doubled revenue (linked across pages 1 and 2)",
            "read_only": True,
            "calculation": {"op": "product", "fields": ["revenue"], "constant": "2"},
            "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
            "page_number": 1,
            "rect": [0.5, 0.45, 0.25, 0.05],
            "widgets": [
                {"page_number": 1, "rect": [0.5, 0.45, 0.25, 0.05], "tab_index": 6},
                {"page_number": 2, "rect": [0.5, 0.20, 0.25, 0.05], "tab_index": 0},
            ],
        },
        {
            "kind": "checkbox",
            "name": "reviewed",
            "description": "Reviewed flag",
            "default_value": True,
            "page_number": 2,
            "rect": [0.1, 0.20, 0.04, 0.03],
            "tab_index": 1,
        },
    ]

    preview = form_author_preview({
        "path": str(src),
        "expected_sha256": digest,
        "preview_page_number": 1,
        "tab_order_mode": "explicit",
        "fields": fields,
    })
    assert preview["preview_page_number"] == 1
    assert len(preview["fields"]) == 7

    applied = form_author_apply({
        "path": str(src),
        "expected_sha256": digest,
        "preview_page_number": 1,
        "preview_id": preview["preview_id"],
        "tab_order_mode": "explicit",
        "fields": fields,
        "output_path": str(out),
    })
    assert out.exists() and applied["output_sha256"]

    # Inspect raw PDF structure independently with pikepdf + pypdf.
    with pikepdf.open(out) as pdf:
        assert Name("/StructTreeRoot") in pdf.Root
        assert Name("/Outlines") in pdf.Root
        assert Name("/SigFlags") not in pdf.Root.AcroForm
        # The PDF 2.0 value /W is not valid in this PDF 1.x file, so /Annots order alone states it.
        assert pdf.pdf_version.startswith("1.") and Name("/Tabs") not in pdf.pages[0].obj
        assert Name("/OpenAction") not in pdf.Root
        names_dict = pdf.Root.get(Name("/Names"))
        assert not (isinstance(names_dict, Dictionary) and Name("/JavaScript") in names_dict)
        from workpaper_engine.form_calc import is_allowlisted_aa_dict
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and Name("/AA") in obj:
                assert is_allowlisted_aa_dict(obj[Name("/AA")]) is True
        # Non-widget /Text note preserved first, then widgets ordered strictly by tab_index 0..6!
        p0_annots = list(pdf.pages[0].obj.Annots)
        assert p0_annots[0].get(Name("/Subtype")) == Name("/Text")
        assert str(p0_annots[0].get(Name("/Contents"))) == "Audit tick note"
        widget_names_or_tu = [
            str(a.get(Name("/T")) or a.get(Name("/TU")) or a.get(Name("/Parent")).get(Name("/T")))
            for a in p0_annots[1:]
        ]
        assert widget_names_or_tu == [
            "filing_status", "period_end", "Cash basis", "Accrual basis",
            "revenue", "preparer_sig", "doubled_rev",
        ]
        # Blank signature field NEVER has /V, /ByteRange, or /SigFlags.
        sig_field = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "preparer_sig")
        assert sig_field.FT == Name("/Sig")
        assert Name("/V") not in sig_field
        assert Name("/ByteRange") not in sig_field

    reader = pypdf.PdfReader(str(out))
    p_fields = reader.get_fields()
    assert p_fields["period_end"]["/V"] == "12/31/2025"
    assert p_fields["doubled_rev"]["/V"] == "$25,000.00"
    assert p_fields["filing_status"]["/DV"] == "S"
    assert p_fields["reviewed"]["/V"] == "/Yes"

    # Reopen through form_fields cleanly.
    pg1 = form_fields({"path": str(out), "page_index": 0})
    by_label = {f["label"]: f for f in pg1["fields"]}
    assert by_label["Preparer signature slot"]["kind"] == "signature"
    assert by_label["Preparer signature slot"]["signed"] is False
    assert by_label["Tax period end date"]["kind"] == "date"
    assert by_label["Tax period end date"]["value"] == "12/31/2025"
    assert by_label["Doubled revenue (linked across pages 1 and 2)"]["value"] == "$25,000.00"


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_all_rotations_with_cropbox_and_all_field_kinds(tmp_path, rotation):
    src = tmp_path / f"rot-{rotation}.pdf"
    out = tmp_path / f"rot-{rotation}-out.pdf"
    filled = tmp_path / f"rot-{rotation}-filled.pdf"
    c = Canvas(str(src), pagesize=(640, 820), invariant=1)
    c.drawString(80, 740, f"Rotation {rotation}")
    c.showPage()
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj[Name("/CropBox")] = Array([20, 20, 620, 800])
        pdf.pages[0].obj[Name("/Rotate")] = rotation
        pdf.save(src)

    fields = [
        {"kind": "text", "name": "txt", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]},
        {"kind": "date", "name": "dt", "page_number": 1, "rect": [0.5, 0.1, 0.25, 0.05], "date_format": "YYYY-MM-DD"},
        {"kind": "dropdown", "name": "dd", "page_number": 1, "rect": [0.1, 0.25, 0.3, 0.05],
         "options": [{"value": "A", "label": "Alpha"}, {"value": "B", "label": "Beta"}]},
        {"kind": "checkbox", "name": "chk", "page_number": 1, "rect": [0.5, 0.25, 0.04, 0.04]},
        {"kind": "radio", "name": "rad", "page_number": 1, "rect": [0.1, 0.40, 0.3, 0.05],
         "options": [{"value": "R1", "label": "One", "rect": [0.1, 0.40, 0.04, 0.04]},
                     {"value": "R2", "label": "Two", "rect": [0.2, 0.40, 0.04, 0.04]}]},
        {"kind": "signature", "name": "sig", "page_number": 1, "rect": [0.1, 0.55, 0.35, 0.06]},
    ]
    digest = _sha(src)
    prev = form_author_preview({"path": str(src), "expected_sha256": digest, "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": digest, "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(out)})

    listing = form_fields({"path": str(out), "page_index": 0})
    fmap = {f.get("name", f["label"]): f for f in listing["fields"]}
    changes = [
        {"page_index": 0, "field_id": fmap["txt"]["id"], "value": "Rot OK"},
        {"page_index": 0, "field_id": fmap["dt"]["id"], "value": "2026-04-15"},
        {"page_index": 0, "field_id": fmap["dd"]["id"], "value": "B"},
        {"page_index": 0, "field_id": fmap["chk"]["id"], "value": True},
        {"page_index": 0, "field_id": fmap["rad"]["id"], "value": "R2"},
    ]
    bprev = form_batch_preview({"path": str(out), "source_sha256": listing["source_sha256"], "changes": changes})
    form_batch_apply({"path": str(out), "source_sha256": listing["source_sha256"], "changes": changes,
                      "preview_id": bprev["preview_id"], "output_path": str(filled)})
    after = {f.get("name", f["label"]): f for f in form_fields({"path": str(filled), "page_index": 0})["fields"]}
    assert after["txt"]["value"] == "Rot OK"
    assert after["dt"]["value"] == "2026-04-15"
    assert after["dd"]["value"] == "B"
    assert after["chk"]["value"] is True
    assert after["rad"]["value"] == "R2"
    assert after["sig"]["signed"] is False


def test_draft_fill_mode_in_memory_without_disk_writes(tmp_path):
    src = tmp_path / "draft.pdf"
    _make_worksheet(src, pages=1)
    before_bytes = src.read_bytes()
    fields = [
        {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.2, 0.25, 0.05]},
        {"kind": "text", "name": "b", "page_number": 1, "rect": [0.1, 0.3, 0.25, 0.05]},
        {"kind": "text", "name": "total", "page_number": 1, "rect": [0.1, 0.4, 0.25, 0.05],
         "read_only": True, "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "sum", "fields": ["a", "b"]}},
    ]
    res = form_author_draft_fill({
        "path": str(src),
        "expected_sha256": _sha(src),
        "preview_page_number": 1,
        "fields": fields,
        "draft_values": {"a": "100.50", "b": "49.50"},
    })
    assert src.read_bytes() == before_bytes
    assert list(tmp_path.iterdir()) == [src]
    by_name = {e["name"]: e for e in res["evaluated"]}
    assert by_name["total"]["value"] == "$150.00"
    assert res["calculation_order"] == ["total"]
    assert res["page_png"]


def test_user_unit_bounds_legacy_text_bytes_and_draft_checkbox_default(tmp_path):
    from workpaper_engine.form_author import _text_content

    # AF-author1-3: Legacy unit=1.0 blank text appearance matches exact operator stream expected by fill tools.
    legacy_bytes, _ = _text_content(144, 24, "", 1.0)
    assert b"0.5 0.5 143 23 re\ns\n/Tx BMC\nq\n1 1 142 22 re\nW\nn\n" in legacy_bytes

    # AF-author2-1: Unset checkbox with no default in draft_fill returns False cleanly.
    src = tmp_path / "u.pdf"
    _make_worksheet(src, pages=1)
    draft_res = form_author_draft_fill({
        "path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
        "fields": [{"kind": "checkbox", "name": "chk", "page_number": 1, "rect": [0.1, 0.1, 0.05, 0.05]}],
        "draft_values": {},
    })
    assert draft_res["evaluated"][0]["value"] is False

    # AF-author1-2: UserUnit=10 succeeds with valid positive geometry; UserUnit=100 refused.
    u10 = tmp_path / "u10.pdf"
    _make_worksheet(u10, pages=1)
    with pikepdf.open(u10, allow_overwriting_input=True) as p:
        p.pages[0].obj[Name("/UserUnit")] = 10
        p.save(u10)
    u10_out = tmp_path / "u10_out.pdf"
    prev10 = form_author_preview({
        "path": str(u10), "expected_sha256": _sha(u10), "preview_page_number": 1,
        "fields": [{"kind": "checkbox", "name": "c10", "page_number": 1, "rect": [0.1, 0.1, 0.05, 0.05]}],
    })
    form_author_apply({
        "path": str(u10), "expected_sha256": _sha(u10), "preview_page_number": 1,
        "preview_id": prev10["preview_id"], "output_path": str(u10_out),
        "fields": [{"kind": "checkbox", "name": "c10", "page_number": 1, "rect": [0.1, 0.1, 0.05, 0.05]}],
    })
    assert form_fields({"path": str(u10_out), "page_index": 0})["field_count"] == 1

    u100 = tmp_path / "u100.pdf"
    _make_worksheet(u100, pages=1)
    with pikepdf.open(u100, allow_overwriting_input=True) as p:
        p.pages[0].obj[Name("/UserUnit")] = 100
        p.save(u100)
    with pytest.raises(Exception, match="FORM_UNSUPPORTED_PAGE"):
        form_author_preview({
            "path": str(u100), "expected_sha256": _sha(u100), "preview_page_number": 1,
            "fields": [{"kind": "text", "name": "t100", "page_number": 1, "rect": [0.1, 0.1, 0.2, 0.05]}],
        })


def test_user_unit_0_5_and_10_and_10_01_refusal(tmp_path):
    for unit_val, should_pass in ((0.5, True), (10.0, True), (10.01, False)):
        pdf_p = tmp_path / f"u_{unit_val}.pdf"
        _make_worksheet(pdf_p, pages=1)
        with pikepdf.open(pdf_p, allow_overwriting_input=True) as p:
            p.pages[0].obj[Name("/UserUnit")] = unit_val
            p.save(pdf_p)
        fields = [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.06]}]
        if should_pass:
            out_p = tmp_path / f"out_{unit_val}.pdf"
            prev = form_author_preview({"path": str(pdf_p), "expected_sha256": _sha(pdf_p), "preview_page_number": 1, "fields": fields})
            form_author_apply({"path": str(pdf_p), "expected_sha256": _sha(pdf_p), "preview_page_number": 1,
                               "preview_id": prev["preview_id"], "fields": fields, "output_path": str(out_p)})
            assert form_fields({"path": str(out_p), "page_index": 0})["field_count"] == 1
        else:
            with pytest.raises(Exception, match="FORM_UNSUPPORTED_PAGE"):
                form_author_preview({"path": str(pdf_p), "expected_sha256": _sha(pdf_p), "preview_page_number": 1, "fields": fields})


def test_legacy_exact_minimum_rect_letter_and_a4(tmp_path):
    from reportlab.pdfgen.canvas import Canvas

    for label, (w, h) in (("letter", (612, 792)), ("a4", (595.276, 841.89))):
        p = tmp_path / f"{label}.pdf"
        c = Canvas(str(p), pagesize=(w, h), invariant=1)
        c.drawString(72, h - 72, label)
        c.showPage()
        c.save()
        exact_txt = {"kind": "text", "name": "min_t", "page_number": 1, "rect": [0.1, 0.1, 24.0 / w, 12.0 / h]}
        exact_chk = {"kind": "checkbox", "name": "min_c", "page_number": 1, "rect": [0.3, 0.1, 8.0 / w, 8.0 / h]}
        prev = form_author_preview({"path": str(p), "expected_sha256": _sha(p), "preview_page_number": 1, "fields": [exact_txt, exact_chk]})
        assert len(prev["preview_id"]) == 64

        under_txt = {"kind": "text", "name": "bad_t", "page_number": 1, "rect": [0.1, 0.2, 23.9 / w, 12.0 / h]}
        with pytest.raises(Exception, match="FORM_INVALID_VALUE"):
            form_author_preview({"path": str(p), "expected_sha256": _sha(p), "preview_page_number": 1, "fields": [under_txt]})


def test_author_defaults_and_calc_reopen_dv_and_blank_dropdown_i(tmp_path):
    src = tmp_path / "defs.pdf"
    out = tmp_path / "defs_out.pdf"
    _make_worksheet(src, pages=1)
    fields = [
        {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.1, 0.2, 0.04],
         "default_value": "10", "format": {"kind": "currency", "decimals": 2}},
        {"kind": "text", "name": "b", "page_number": 1, "rect": [0.4, 0.1, 0.2, 0.04],
         "default_value": "15", "format": {"kind": "currency", "decimals": 2}},
        {"kind": "text", "name": "tot", "page_number": 1, "rect": [0.1, 0.2, 0.2, 0.04],
         "read_only": True, "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "sum", "fields": ["a", "b"]}},
        {"kind": "checkbox", "name": "chk", "page_number": 1, "rect": [0.4, 0.2, 0.04, 0.04], "default_value": True},
        {"kind": "dropdown", "name": "dd_def", "page_number": 1, "rect": [0.1, 0.3, 0.2, 0.04],
         "default_value": "B", "options": [{"value": "A", "label": "Alpha"}, {"value": "B", "label": "Beta"}]},
        {"kind": "dropdown", "name": "dd_blank", "page_number": 1, "rect": [0.4, 0.3, 0.2, 0.04],
         "options": [{"value": "A", "label": "Alpha"}, {"value": "B", "label": "Beta"}]},
        {"kind": "radio", "name": "rad", "page_number": 1, "rect": [0.1, 0.4, 0.3, 0.05],
         "default_value": "R2", "options": [
             {"value": "R1", "label": "One", "rect": [0.1, 0.4, 0.04, 0.04]},
             {"value": "R2", "label": "Two", "rect": [0.22, 0.4, 0.04, 0.04]},
         ]},
    ]
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(out)})
    with pikepdf.open(out) as p:
        by_t = {str(f.T): f for f in p.Root.AcroForm.Fields}
        assert str(by_t["a"].DV) == "$10.00"
        assert str(by_t["tot"].V) == "$25.00"
        assert by_t["chk"].DV == Name("/Yes")
        assert str(by_t["dd_def"].DV) == "B" and list(by_t["dd_def"].I) == [1]
        assert list(by_t["dd_blank"].I) == []
        assert by_t["rad"].DV == Name("/R2")


def test_non_int_sigflags_refused_safely(tmp_path):
    src = tmp_path / "sig_name.pdf"
    _make_worksheet(src, pages=1)
    with pikepdf.open(src, allow_overwriting_input=True) as p:
        p.Root[Name("/AcroForm")] = p.make_indirect(Dictionary(Fields=pikepdf.Array([]), SigFlags=Name("/Bogus")))
        p.save(src)
    with pytest.raises(Exception, match="FORM_UNSAFE_DOCUMENT|FORM_UNSUPPORTED_FIELD"):
        form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                             "fields": [{"kind": "text", "name": "x", "page_number": 1, "rect": [0.1, 0.1, 0.2, 0.05]}]})


def test_three_widget_linked_field_and_multipage_radio_reopen(tmp_path):
    src = tmp_path / "multi.pdf"
    out = tmp_path / "multi_out.pdf"
    _make_worksheet(src, pages=2)
    fields = [
        {"kind": "text", "name": "w3", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05],
         "widgets": [
             {"page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05]},
             {"page_number": 1, "rect": [0.5, 0.1, 0.25, 0.05]},
             {"page_number": 2, "rect": [0.1, 0.1, 0.25, 0.05]},
         ]},
        {"kind": "radio", "name": "rad2", "page_number": 1, "rect": [0.1, 0.3, 0.3, 0.05],
         "options": [
             {"value": "P1", "label": "PageOne", "page_number": 1, "rect": [0.1, 0.3, 0.04, 0.04]},
             {"value": "P2", "label": "PageTwo", "page_number": 2, "rect": [0.1, 0.3, 0.04, 0.04]},
         ]},
    ]
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(out)})
    with pikepdf.open(out) as p:
        by_t = {str(f.T): f for f in p.Root.AcroForm.Fields}
        assert len(by_t["w3"].Kids) == 3
        assert len(by_t["rad2"].Kids) == 2
        assert by_t["rad2"].Kids[0].P != by_t["rad2"].Kids[1].P


_CUR = {"kind": "currency", "decimals": 2}


def _aa_c_js(field) -> str | None:
    aa = field.get(Name("/AA"))
    if aa is None or Name("/C") not in aa:
        return None
    return str(aa[Name("/C")][Name("/JS")])


def _author_and_open(src, out, fields):
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(out)})
    return pikepdf.open(out)


def test_saved_pdf_aa_c_transitive_closure_branching_unrelated_and_unsafe_arithmetic(tmp_path):
    from workpaper_engine.form_calc import is_allowlisted_aa_dict, parse_ledger_calc_metadata

    src = tmp_path / "chain.pdf"
    out = tmp_path / "chain_out.pdf"
    _make_worksheet(src, pages=1)
    slots = iter([[0.05 + 0.32 * (i % 3), 0.12 + 0.08 * (i // 3), 0.28, 0.05] for i in range(21)])

    def inp(name, value):
        return {"kind": "text", "name": name, "page_number": 1, "rect": next(slots),
                "default_value": value, "format": _CUR}

    def locked_sum(name, refs):
        return {"kind": "text", "name": name, "page_number": 1, "rect": next(slots), "read_only": True,
                "allow_override": False, "format": _CUR,
                "calculation": {"op": "sum", "fields": refs, "blank_mode": "zero"}}

    def ledger_only(name, calculation, fmt=_CUR):
        return {"kind": "text", "name": name, "page_number": 1, "rect": next(slots), "read_only": True,
                "allow_override": False, "format": fmt, "calculation": calculation}

    fields = [
        # sum -> sum -> sum -> LedgerPDF-only formula
        inp("a", "10"), inp("b", "20"), inp("c", "5"),
        locked_sum("s1", ["a", "b"]), locked_sum("s2", ["s1", "c"]), locked_sum("s3", ["s2"]),
        ledger_only("f", {"op": "formula", "expression": "s3 * 2"}),
        # branching: t1 feeds a safe sum and a LedgerPDF-only ratio
        inp("d", "4"), inp("e", "6"),
        locked_sum("t1", ["d", "e"]), locked_sum("t2", ["t1"]),
        ledger_only("t3", {"op": "ratio", "numerator": "t1", "denominator": "e"}, {"kind": "number", "decimals": 4}),
        # unrelated safe control, plus an unsafe binary product sharing its plain inputs
        inp("x", "1.25"), inp("y", "2.50"),
        locked_sum("u", ["x", "y"]),
        ledger_only("p", {"op": "product", "fields": ["x", "y"], "blank_mode": "zero"}),
        # values beyond the binary64 safe bound
        inp("m1", "9000000000000"), inp("m2", "9000000000000"),
        locked_sum("big", ["m1", "m2"]),
    ]
    with _author_and_open(src, out, fields) as pdf:
        acro = pdf.Root.AcroForm
        by_t = {str(f.T): f for f in acro.Fields}
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and Name("/AA") in obj:
                assert is_allowlisted_aa_dict(obj[Name("/AA")]) is True

        with_c = {name for name, f in by_t.items() if _aa_c_js(f) is not None}
        assert with_c == {"u"}
        assert _aa_c_js(by_t["u"]) == 'AFSimple_Calculate("SUM", new Array("x", "y"));'
        assert [str(f.T) for f in acro.get(Name("/CO"), Array())] == ["u"]
        # Display actions stay on suppressed totals; only the calculation action is withheld.
        for name in ("s1", "s2", "s3", "t1", "t2", "p", "big"):
            assert Name("/F") in by_t[name].AA and Name("/K") in by_t[name].AA
            assert Name("/C") not in by_t[name].AA

        # Saved LedgerPDF Decimal results and /DV defaults are unchanged.
        expected_v = {
            "a": "$10.00", "s1": "$30.00", "s2": "$35.00", "s3": "$35.00", "f": "$70.00",
            "t1": "$10.00", "t2": "$10.00", "t3": "1.6667", "u": "$3.75", "p": "$3.13",
            "m1": "$9,000,000,000,000.00", "big": "$18,000,000,000,000.00",
        }
        for name, value in expected_v.items():
            assert str(by_t[name].V) == value, name
        assert str(by_t["x"].DV) == "$1.25" and str(by_t["e"].DV) == "$6.00"

        # LedgerPDF Decimal metadata still carries every calculation, including suppressed ones.
        meta = parse_ledger_calc_metadata(acro.LedgerCalc)
        assert meta["fields"]["s1"]["calculation"] == {
            "op": "sum", "blank_mode": "zero", "rounding": "half_up",
            "fields": ["a", "b"], "dependencies": ["a", "b"],
        }
        for name in ("s1", "s2", "s3", "f", "t1", "t2", "t3", "u", "p", "big"):
            assert meta["fields"][name]["allow_override"] is False
            assert meta["fields"][name]["overridden"] is False


@pytest.mark.parametrize("rotation,unit", [(0, 1), (90, 2), (180, 1), (270, 0.5)])
def test_saved_aa_c_gate_on_rotated_and_user_unit_pages_with_defaults(tmp_path, rotation, unit):
    src = tmp_path / f"gate-{rotation}.pdf"
    out = tmp_path / f"gate-{rotation}-out.pdf"
    _make_worksheet(src, pages=1)
    with pikepdf.open(src, allow_overwriting_input=True) as p:
        p.pages[0].obj[Name("/Rotate")] = rotation
        if unit != 1:
            p.pages[0].obj[Name("/UserUnit")] = unit
        p.save(src)

    fields = [
        {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.15, 0.3, 0.06], "default_value": "10", "format": _CUR},
        {"kind": "text", "name": "b", "page_number": 1, "rect": [0.5, 0.15, 0.3, 0.06], "default_value": "20", "format": _CUR},
        {"kind": "text", "name": "tot", "page_number": 1, "rect": [0.1, 0.30, 0.3, 0.06], "read_only": True,
         "allow_override": False, "format": _CUR, "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
        {"kind": "text", "name": "c", "page_number": 1, "rect": [0.5, 0.30, 0.3, 0.06], "default_value": "7", "format": _CUR},
        {"kind": "text", "name": "s1", "page_number": 1, "rect": [0.1, 0.45, 0.3, 0.06], "read_only": True,
         "allow_override": False, "format": _CUR, "calculation": {"op": "sum", "fields": ["c"], "blank_mode": "zero"}},
        {"kind": "text", "name": "r", "page_number": 1, "rect": [0.5, 0.45, 0.3, 0.06], "read_only": True,
         "format": _CUR, "calculation": {"op": "formula", "expression": "s1 / 2"}},
    ]
    with _author_and_open(src, out, fields) as pdf:
        acro = pdf.Root.AcroForm
        by_t = {str(f.T): f for f in acro.Fields}
        assert _aa_c_js(by_t["tot"]) == 'AFSimple_Calculate("SUM", new Array("a", "b"));'
        assert _aa_c_js(by_t["s1"]) is None and _aa_c_js(by_t["r"]) is None
        assert [str(f.T) for f in acro.get(Name("/CO"), Array())] == ["tot"]
        assert str(by_t["a"].DV) == "$10.00" and str(by_t["b"].DV) == "$20.00" and str(by_t["c"].DV) == "$7.00"
        assert str(by_t["tot"].V) == "$30.00" and str(by_t["s1"].V) == "$7.00" and str(by_t["r"].V) == "$3.50"
        mk = by_t["tot"].MK
        if rotation:
            assert int(mk.R) == rotation
        else:
            assert Name("/R") not in mk

    listing = {f.get("name", f["label"]): f for f in form_fields({"path": str(out), "page_index": 0})["fields"]}
    assert listing["tot"]["value"] == "$30.00"
    assert listing["r"]["value"] == "$3.50"
