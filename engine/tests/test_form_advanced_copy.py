"""Advanced calculation, overrides, multi-page sync, and refusal tests (FORM-04 & FORM-05)."""
from __future__ import annotations

import hashlib
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_copy import (
    FormCopyRefusal,
    form_batch_apply,
    form_batch_preview,
    form_calc_preview,
    form_fields,
    form_fill_preview,
)


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_calculated_tax_form(tmp_path):
    src = tmp_path / "static-tax.pdf"
    authored = tmp_path / "authored-tax.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Schedule A")
    c.showPage()
    c.drawString(72, 740, "Summary")
    c.showPage()
    c.save()

    fields = [
        {"kind": "text", "name": "gross_rev", "page_number": 1, "rect": [0.1, 0.15, 0.3, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}},
        {"kind": "text", "name": "deductions", "page_number": 1, "rect": [0.1, 0.25, 0.3, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}},
        {"kind": "text", "name": "taxable_income", "page_number": 1, "rect": [0.1, 0.35, 0.3, 0.05],
         "read_only": True, "allow_override": True,
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "difference", "minuend": "gross_rev", "subtrahends": ["deductions"]}},
        {"kind": "text", "name": "tax_rate", "page_number": 1, "rect": [0.5, 0.15, 0.25, 0.05],
         "default_value": "0.21", "format": {"kind": "percent", "decimals": 2}},
        {"kind": "text", "name": "tax_due", "page_number": 2, "rect": [0.1, 0.20, 0.3, 0.05],
         "read_only": True, "allow_override": False,
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "formula", "expression": "ROUND(taxable_income * tax_rate, 2)", "blank_mode": "propagate_blank"},
         "widgets": [
             {"page_number": 1, "rect": [0.5, 0.35, 0.25, 0.05]},
             {"page_number": 2, "rect": [0.1, 0.20, 0.30, 0.05]},
         ]},
        {"kind": "signature", "name": "taxpayer_sig", "page_number": 2, "rect": [0.1, 0.70, 0.35, 0.06]},
    ]
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(authored)})
    return authored


def test_recalculation_override_reset_and_multi_page_widget_sync(tmp_path):
    form_pdf = _make_calculated_tax_form(tmp_path)
    filled1 = tmp_path / "filled1.pdf"
    filled2 = tmp_path / "filled2.pdf"
    filled3 = tmp_path / "filled3.pdf"

    p0 = form_fields({"path": str(form_pdf), "page_index": 0})
    f0 = {f["name"]: f for f in p0["fields"]}

    # Calculation preview (read-only) before apply
    cprev = form_calc_preview({
        "path": str(form_pdf),
        "source_sha256": p0["source_sha256"],
        "changes": [
            {"page_index": 0, "field_id": f0["gross_rev"]["id"], "value": "100000"},
            {"page_index": 0, "field_id": f0["deductions"]["id"], "value": "40000"},
        ],
    })
    recalc_map = {r["name"]: r for r in cprev["recalculated"]}
    assert recalc_map["taxable_income"]["after"] == "$60,000.00"
    assert recalc_map["tax_due"]["after"] == "$12,600.00"

    # Batch fill inputs -> automatically updates taxable_income AND multi-page tax_due on pages 1 & 2!
    bprev = form_batch_preview({
        "path": str(form_pdf),
        "source_sha256": p0["source_sha256"],
        "changes": [
            {"page_index": 0, "field_id": f0["gross_rev"]["id"], "value": "100000"},
            {"page_index": 0, "field_id": f0["deductions"]["id"], "value": "40000"},
        ],
    })
    form_batch_apply({
        "path": str(form_pdf),
        "source_sha256": p0["source_sha256"],
        "changes": [
            {"page_index": 0, "field_id": f0["gross_rev"]["id"], "value": "100000"},
            {"page_index": 0, "field_id": f0["deductions"]["id"], "value": "40000"},
        ],
        "preview_id": bprev["preview_id"],
        "output_path": str(filled1),
    })

    pg1_after = {f["name"]: f for f in form_fields({"path": str(filled1), "page_index": 0})["fields"]}
    pg2_after = {f["name"]: f for f in form_fields({"path": str(filled1), "page_index": 1})["fields"]}
    assert pg1_after["gross_rev"]["value"] == "$100,000.00"
    assert pg1_after["taxable_income"]["value"] == "$60,000.00"
    assert pg1_after["tax_due"]["value"] == "$12,600.00"
    assert pg2_after["tax_due"]["value"] == "$12,600.00"

    # Transparent override of taxable_income -> propagates to tax_due while keeping calculated_value provenance.
    ov_prev = form_batch_preview({
        "path": str(filled1),
        "source_sha256": _sha(filled1),
        "changes": [],
        "overrides": {"taxable_income": "50000"},
    })
    form_batch_apply({
        "path": str(filled1),
        "source_sha256": _sha(filled1),
        "changes": [],
        "overrides": {"taxable_income": "50000"},
        "preview_id": ov_prev["preview_id"],
        "output_path": str(filled2),
    })
    after_ov = {f["name"]: f for f in form_fields({"path": str(filled2), "page_index": 0})["fields"]}
    assert after_ov["taxable_income"]["value"] == "$50,000.00"
    assert after_ov["taxable_income"]["overridden"] is True
    assert after_ov["taxable_income"]["calculated_value"] == "$60,000.00"
    assert after_ov["tax_due"]["value"] == "$10,500.00"

    # Reset override -> restores formula value $60,000.00 and $12,600.00.
    rst_prev = form_batch_preview({
        "path": str(filled2),
        "source_sha256": _sha(filled2),
        "changes": [],
        "reset_overrides": ["taxable_income"],
    })
    form_batch_apply({
        "path": str(filled2),
        "source_sha256": _sha(filled2),
        "changes": [],
        "reset_overrides": ["taxable_income"],
        "preview_id": rst_prev["preview_id"],
        "output_path": str(filled3),
    })
    after_rst = {f["name"]: f for f in form_fields({"path": str(filled3), "page_index": 0})["fields"]}
    assert after_rst["taxable_income"]["value"] == "$60,000.00"
    assert after_rst["taxable_income"]["overridden"] is False
    assert after_rst["tax_due"]["value"] == "$12,600.00"


def test_refusals_for_signature_fill_readonly_bad_input_and_signed_lock(tmp_path):
    form_pdf = _make_calculated_tax_form(tmp_path)
    p0 = form_fields({"path": str(form_pdf), "page_index": 0})
    p1 = form_fields({"path": str(form_pdf), "page_index": 1})
    f0 = {f["name"]: f for f in p0["fields"]}
    f1 = {f["name"]: f for f in p1["fields"]}

    # Signature slot fill is refused.
    with pytest.raises(FormCopyRefusal, match="FORM_PROTECTED_FIELD"):
        form_fill_preview({"path": str(form_pdf), "page_index": 1, "source_sha256": p1["source_sha256"],
                           "field_id": f1["taxpayer_sig"]["id"], "value": "Signed"})

    # Direct fill of calculated OR read_only field is refused.
    with pytest.raises(FormCopyRefusal, match="FORM_PROTECTED_FIELD"):
        form_fill_preview({"path": str(form_pdf), "page_index": 0, "source_sha256": p0["source_sha256"],
                           "field_id": f0["taxable_income"]["id"], "value": "999"})

    # Override on non-allow_override field refused (AF-tests-5).
    with pytest.raises(FormCopyRefusal, match="FORM_CALC_INVALID_SPEC"):
        form_batch_preview({
            "path": str(form_pdf), "source_sha256": p0["source_sha256"],
            "changes": [], "overrides": {"tax_due": "1.00"},
        })

    # Override on non-calculated field refused.
    with pytest.raises(FormCopyRefusal, match="FORM_CALC_UNKNOWN_REF"):
        form_batch_preview({
            "path": str(form_pdf), "source_sha256": p0["source_sha256"],
            "changes": [], "overrides": {"gross_rev": "1.00"},
        })

    # Non-numeric input in currency field refused without mutating source.
    src_sha_before = _sha(form_pdf)
    with pytest.raises(FormCopyRefusal, match="FORM_CALC_INVALID_INPUT"):
        form_fill_preview({"path": str(form_pdf), "page_index": 0, "source_sha256": p0["source_sha256"],
                           "field_id": f0["gross_rev"]["id"], "value": "not-a-number"})
    assert _sha(form_pdf) == src_sha_before

    # Signed/locked document refusal (/Perms AND /ByteRange with /SigFlags 0).
    locked_pdf = tmp_path / "locked.pdf"
    locked_pdf.write_bytes(form_pdf.read_bytes())
    with pikepdf.open(locked_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=Dictionary())
        pdf.save(locked_pdf)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(locked_pdf), "page_index": 0})

    byterange_pdf = tmp_path / "byterange.pdf"
    byterange_pdf.write_bytes(form_pdf.read_bytes())
    with pikepdf.open(byterange_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root.AcroForm[Name("/SigFlags")] = 0
        pdf.Root[Name("/FakeSig")] = pdf.make_indirect(Dictionary(ByteRange=Array([0, 10, 20, 30])))
        pdf.save(byterange_pdf)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(byterange_pdf), "page_index": 0})


def test_preflight_blocks_link_and_outline_js_and_linked_widgets_render_all_copies(tmp_path):
    from workpaper_engine.form_copy import _preflight

    # AF-fill1-1: Link annotation /A /JS and Outline /A /JS must be refused.
    for mode in ("link", "outline"):
        bad = tmp_path / f"bad-{mode}.pdf"
        with pikepdf.new() as p:
            p.add_blank_page(page_size=(612, 792))
            w = p.make_indirect(Dictionary({
                "/Type": Name("/Annot"), "/Subtype": Name("/Widget"),
                "/FT": Name("/Tx"), "/T": String("a"),
                "/Rect": Array([72, 700, 172, 720]), "/F": 4, "/P": p.pages[0].obj,
            }))
            js_act = p.make_indirect(Dictionary({"/S": Name("/JavaScript"), "/JS": String("app.alert(1);")}))
            if mode == "link":
                lnk = p.make_indirect(Dictionary({
                    "/Type": Name("/Annot"), "/Subtype": Name("/Link"),
                    "/Rect": Array([10, 10, 50, 30]), "/A": js_act,
                }))
                p.pages[0].obj[Name("/Annots")] = Array([w, lnk])
            else:
                p.pages[0].obj[Name("/Annots")] = Array([w])
                outlines = p.make_indirect(Dictionary({"/Title": String("JS"), "/A": js_act}))
                p.Root[Name("/Outlines")] = p.make_indirect(Dictionary({"/First": outlines, "/Last": outlines}))
            p.Root[pikepdf.Name("/AcroForm")] = Dictionary({"/Fields": Array([w])})
            p.save(bad)
        with pikepdf.open(bad) as p_open:
            with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
                _preflight(p_open)

    # AF-fill1-3 & AF-fill2-6: Linked widgets on same page AND second page both update /AP /N and render!
    base = tmp_path / "linked_base.pdf"
    c = Canvas(str(base), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Page 1")
    c.showPage()
    c.drawString(72, 740, "Page 2")
    c.showPage()
    c.save()
    auth = tmp_path / "linked_auth.pdf"
    filled = tmp_path / "linked_filled.pdf"
    fspec = [{
        "kind": "text", "name": "shared_note", "page_number": 1, "rect": [0.1, 0.2, 0.3, 0.05],
        "widgets": [
            {"page_number": 1, "rect": [0.1, 0.2, 0.3, 0.05]},
            {"page_number": 1, "rect": [0.5, 0.2, 0.3, 0.05]},
            {"page_number": 2, "rect": [0.1, 0.2, 0.3, 0.05]},
        ],
    }]
    bsha = _sha(base)
    ap = form_author_preview({"path": str(base), "expected_sha256": bsha, "preview_page_number": 1, "fields": fspec})
    form_author_apply({"path": str(base), "expected_sha256": bsha, "preview_page_number": 1,
                       "preview_id": ap["preview_id"], "fields": fspec, "output_path": str(auth)})
    assert _sha(base) == bsha
    asha = _sha(auth)
    fld = form_fields({"path": str(auth), "page_index": 0})["fields"][0]
    bp = form_batch_preview({"path": str(auth), "source_sha256": asha,
                             "changes": [{"page_index": 0, "field_id": fld["id"], "value": "Synced Text"}]})
    form_batch_apply({"path": str(auth), "source_sha256": asha,
                      "changes": [{"page_index": 0, "field_id": fld["id"], "value": "Synced Text"}],
                      "preview_id": bp["preview_id"], "output_path": str(filled)})
    assert _sha(auth) == asha
    with pikepdf.open(filled) as pf:
        shared_f = pf.Root.AcroForm.Fields[0]
        assert len(shared_f.Kids) == 3
        for kid in shared_f.Kids:
            assert b"Synced Text" in kid.AP.N.read_bytes()


def test_preflight_blocks_link_outline_nonfield_aa_and_next_js(tmp_path):
    from workpaper_engine.form_copy import _preflight

    for mode in ("link_a", "outline_a", "nonfield_aa_direct", "nonfield_aa_shared_indirect", "next_chain"):
        bad = tmp_path / f"js_{mode}.pdf"
        with pikepdf.new() as p:
            p.add_blank_page(page_size=(612, 792))
            allow_js = p.make_indirect(Dictionary({"/S": Name("/JavaScript"), "/JS": String('AFNumber_Format(2, 0, 0, 0, "$", true);')}))
            w = p.make_indirect(Dictionary({
                "/Type": Name("/Annot"), "/Subtype": Name("/Widget"),
                "/FT": Name("/Tx"), "/T": String("a"),
                "/Rect": Array([72, 700, 172, 720]), "/F": 4, "/P": p.pages[0].obj,
                "/AA": Dictionary({"/F": allow_js}),
            }))
            bad_js = p.make_indirect(Dictionary({"/S": Name("/JavaScript"), "/JS": String("app.alert(1);")}))
            if mode == "link_a":
                lnk = p.make_indirect(Dictionary({"/Type": Name("/Annot"), "/Subtype": Name("/Link"), "/Rect": Array([10, 10, 50, 30]), "/A": bad_js}))
                p.pages[0].obj[Name("/Annots")] = Array([w, lnk])
            elif mode == "outline_a":
                p.pages[0].obj[Name("/Annots")] = Array([w])
                outlines = p.make_indirect(Dictionary({"/Title": String("JS"), "/A": bad_js}))
                p.Root[Name("/Outlines")] = p.make_indirect(Dictionary({"/First": outlines, "/Last": outlines}))
            elif mode == "nonfield_aa_direct":
                lnk = p.make_indirect(Dictionary({"/Type": Name("/Annot"), "/Subtype": Name("/Text"), "/Rect": Array([10, 10, 30, 30]),
                                                  "/AA": Dictionary({"/E": Dictionary({"/S": Name("/JavaScript"), "/JS": String("app.alert(9);")})})}))
                p.pages[0].obj[Name("/Annots")] = Array([w, lnk])
            elif mode == "nonfield_aa_shared_indirect":
                lnk = p.make_indirect(Dictionary({"/Type": Name("/Annot"), "/Subtype": Name("/Text"), "/Rect": Array([10, 10, 30, 30]),
                                                  "/AA": Dictionary({"/E": allow_js})}))
                p.pages[0].obj[Name("/Annots")] = Array([w, lnk])
            else:
                uri_next = Dictionary({"/S": Name("/URI"), "/URI": String("https://example.com"), "/Next": bad_js})
                lnk = p.make_indirect(Dictionary({"/Type": Name("/Annot"), "/Subtype": Name("/Link"), "/Rect": Array([10, 10, 50, 30]), "/A": uri_next}))
                p.pages[0].obj[Name("/Annots")] = Array([w, lnk])
            p.Root[Name("/AcroForm")] = p.make_indirect(Dictionary({"/Fields": Array([w])}))
            p.save(bad)
        with pikepdf.open(bad) as p_open:
            with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
                _preflight(p_open)


def test_override_and_reset_restores_aa_c_byte_identically(tmp_path):
    import json
    src = tmp_path / "aa_src.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "R1-1 Test")
    c.showPage()
    c.save()
    auth = tmp_path / "aa_auth.pdf"
    fields = [
        {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.1, 0.2, 0.05], "default_value": "10",
         "format": {"kind": "currency", "decimals": 2}},
        {"kind": "text", "name": "b", "page_number": 1, "rect": [0.4, 0.1, 0.2, 0.05], "default_value": "20",
         "format": {"kind": "currency", "decimals": 2}},
        {"kind": "text", "name": "tot", "read_only": True, "allow_override": False, "page_number": 1,
         "rect": [0.1, 0.2, 0.25, 0.05], "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "sum", "fields": ["a", "b"], "blank_mode": "zero"}},
    ]
    ap = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": ap["preview_id"], "fields": fields, "output_path": str(auth)})
    # Simulate an overridable field that arrived with an allowlisted /AA /C script
    with pikepdf.open(auth, allow_overwriting_input=True) as p:
        tot_f = next(f for f in p.Root.AcroForm.Fields if str(f.T) == "tot")
        orig_c_js = str(tot_f.AA.C.JS)
        meta = json.loads(str(p.Root.AcroForm.LedgerCalc))
        meta["fields"]["tot"]["allow_override"] = True
        p.Root.AcroForm[Name("/LedgerCalc")] = String(json.dumps(meta))
        p.save(auth)

    ov_pdf = tmp_path / "aa_ov.pdf"
    rst_pdf = tmp_path / "aa_rst.pdf"
    op = form_batch_preview({"path": str(auth), "source_sha256": _sha(auth), "changes": [], "overrides": {"tot": "999"}})
    form_batch_apply({"path": str(auth), "source_sha256": _sha(auth), "changes": [], "overrides": {"tot": "999"},
                      "preview_id": op["preview_id"], "output_path": str(ov_pdf)})
    with pikepdf.open(ov_pdf) as p:
        tot_ov = next(f for f in p.Root.AcroForm.Fields if str(f.T) == "tot")
        assert Name("/C") not in tot_ov.get(Name("/AA"), Dictionary())

    rp = form_batch_preview({"path": str(ov_pdf), "source_sha256": _sha(ov_pdf), "changes": [], "reset_overrides": ["tot"]})
    form_batch_apply({"path": str(ov_pdf), "source_sha256": _sha(ov_pdf), "changes": [], "reset_overrides": ["tot"],
                      "preview_id": rp["preview_id"], "output_path": str(rst_pdf)})
    with pikepdf.open(rst_pdf) as p:
        tot_rst = next(f for f in p.Root.AcroForm.Fields if str(f.T) == "tot")
        assert Name("/C") in tot_rst.get(Name("/AA"), Dictionary())
        assert str(tot_rst.AA.C.JS) == orig_c_js


def test_refuses_byterange_with_sigflags_zero(tmp_path):
    form_pdf = _make_calculated_tax_form(tmp_path)
    with pikepdf.open(form_pdf, allow_overwriting_input=True) as p:
        p.Root.AcroForm[Name("/SigFlags")] = 0
        p.Root[Name("/SigDict")] = p.make_indirect(Dictionary(ByteRange=Array([0, 1, 2, 3])))
        p.save(form_pdf)
    with pytest.raises(FormCopyRefusal, match="FORM_UNSAFE_DOCUMENT"):
        form_fields({"path": str(form_pdf), "page_index": 0})


def test_refuses_type_sig_dictionary_without_v(tmp_path):
    from workpaper_engine.form_author import form_author_preview
    src = tmp_path / "nosigv.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Sig No V")
    c.showPage()
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as p:
        sf = p.make_indirect(Dictionary(Type=Name("/Sig"), FT=Name("/Sig"), T=String("s")))
        p.Root[Name("/AcroForm")] = p.make_indirect(Dictionary(Fields=Array([sf])))
        p.save(src)
    with pytest.raises(Exception, match="FORM_UNSAFE_DOCUMENT"):
        form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                             "fields": [{"kind": "text", "name": "t", "page_number": 1, "rect": [0.1, 0.1, 0.2, 0.05]}]})
