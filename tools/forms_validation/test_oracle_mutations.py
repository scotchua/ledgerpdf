"""Independent pytest suite proving the oracle & runner catch real defects, even under -O."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import pikepdf
from pikepdf import Array, Dictionary, Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT))

from workpaper_engine.form_author import form_author_apply, form_author_preview  # noqa: E402
from workpaper_engine.form_copy import FormCopyRefusal, form_batch_apply, form_batch_preview, form_fields  # noqa: E402
from tools.forms_validation.generate_corpus import generate_corpus  # noqa: E402
from tools.forms_validation.oracle import OracleFailure, _extract_ap_text, _pdfkit_verify, verify_pdf_contract  # noqa: E402


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _display_rects_from_listing(listing: dict, names: list[str]) -> dict:
    """Displayed widget positions captured from the authored PDF before any later mutation.
    Radio options are keyed by export value, never by description."""
    by_name = {f.get("name", f["label"]): f for f in listing["fields"]}
    out: dict = {}
    for name in names:
        f = by_name[name]
        if f["kind"] == "radio":
            out[name] = {o["value"]: list(o["rect"]) for o in f["options"]}
        else:
            out[name] = [list(f["rect"])]
    return out


def _make_named_state_checkbox(tmp_path: Path, on_state: str = "Checked") -> tuple[Path, Path]:
    """Independent AcroForm checkbox whose on-state is not "Yes", filled checked by the engine."""
    src = tmp_path / "cb_src.pdf"
    filled = tmp_path / "cb_filled.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Checkbox On-State Baseline")
    c.showPage()
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        helv = pdf.make_indirect(Dictionary({
            "/Type": Name("/Font"), "/Subtype": Name("/Type1"),
            "/BaseFont": Name("/Helvetica"), "/Encoding": Name("/WinAnsiEncoding"),
        }))
        chk_off = pdf.make_stream(b"0.961 0.969 1 rg\n0 0 20 20 re\nf\n0.2 0.2 0.2 RG\n1 w\n0.5 0.5 19 19 re\nS\n")
        chk_on = pdf.make_stream(
            b"0.961 0.969 1 rg\n0 0 20 20 re\nf\n0.2 0.2 0.2 RG\n1 w\n0.5 0.5 19 19 re\nS\n"
            b"q\n0 G\n2 w\n1 J\n1 j\n4 10 m\n8 5 l\n16 15 l\nS\nQ\n"
        )
        for st in (chk_off, chk_on):
            st[Name("/Type")] = Name("/XObject")
            st[Name("/Subtype")] = Name("/Form")
            st[Name("/BBox")] = Array([0, 0, 20, 20])
            st[Name("/Resources")] = Dictionary({})
        w_chk = pdf.make_indirect(Dictionary({
            "/Type": Name("/Annot"), "/Subtype": Name("/Widget"),
            "/FT": Name("/Btn"), "/T": String("agree"),
            "/Rect": Array([306, 660, 326, 680]), "/F": 4,
            "/V": Name("/Off"), "/AS": Name("/Off"),
            "/AP": Dictionary({"/N": Dictionary({"/Off": chk_off, "/" + on_state: chk_on})}),
            "/P": pdf.pages[0].obj,
        }))
        pdf.pages[0].obj[Name("/Annots")] = Array([w_chk])
        pdf.Root[Name("/AcroForm")] = pdf.make_indirect(Dictionary({
            "/Fields": Array([w_chk]),
            "/DR": Dictionary({"/Font": Dictionary({"/Helv": helv})}),
            "/DA": String("/Helv 0 Tf 0 g"),
        }))
        pdf.save(src)
    listing = form_fields({"path": str(src), "page_index": 0})
    fid = next(f["id"] for f in listing["fields"] if f["kind"] == "checkbox")
    changes = [{"page_index": 0, "field_id": fid, "value": True}]
    bprev = form_batch_preview({"path": str(src), "source_sha256": listing["source_sha256"], "changes": changes})
    form_batch_apply({"path": str(src), "source_sha256": listing["source_sha256"], "changes": changes,
                      "preview_id": bprev["preview_id"], "output_path": str(filled)})
    return src, filled


def _make_baseline_filled(tmp_path: Path) -> tuple[Path, Path, dict]:
    src = tmp_path / "src.pdf"
    authored = tmp_path / "authored.pdf"
    filled = tmp_path / "filled.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Oracle Mutation Baseline")
    c.showPage()
    c.save()

    fields = [
        {"kind": "text", "name": "item_a", "page_number": 1, "rect": [0.1, 0.15, 0.25, 0.05],
         "format": {"kind": "currency", "decimals": 2}, "tab_index": 0},
        {"kind": "text", "name": "item_b", "page_number": 1, "rect": [0.5, 0.15, 0.25, 0.05],
         "format": {"kind": "currency", "decimals": 2}, "tab_index": 1},
        {"kind": "text", "name": "total", "read_only": True, "page_number": 1, "rect": [0.1, 0.30, 0.25, 0.05],
         "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "sum", "fields": ["item_a", "item_b"]},
         "widgets": [
             {"page_number": 1, "rect": [0.1, 0.30, 0.25, 0.05]},
             {"page_number": 1, "rect": [0.1, 0.40, 0.25, 0.05]},
         ], "tab_index": 2},
        {"kind": "dropdown", "name": "status", "page_number": 1, "rect": [0.5, 0.30, 0.25, 0.05],
         "options": [{"value": "S", "label": "Single"}, {"value": "MFJ", "label": "Married Joint"}], "tab_index": 3},
        {"kind": "radio", "name": "basis", "page_number": 1, "rect": [0.5, 0.45, 0.35, 0.05],
         "options": [
             {"value": "Cash", "label": "Cash Basis", "rect": [0.5, 0.45, 0.04, 0.04], "tab_index": 5},
             {"value": "Accrual", "label": "Accrual Basis", "rect": [0.68, 0.45, 0.04, 0.04], "tab_index": 6},
         ]},
        {"kind": "signature", "name": "prep_sig", "page_number": 1, "rect": [0.1, 0.55, 0.35, 0.06], "tab_index": 4},
    ]
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(authored)})
    listing = form_fields({"path": str(authored), "page_index": 0})
    fmap = {f.get("name", f["label"]): f for f in listing["fields"]}
    changes = [
        {"page_index": 0, "field_id": fmap["item_a"]["id"], "value": "100.00"},
        {"page_index": 0, "field_id": fmap["item_b"]["id"], "value": "50.00"},
        {"page_index": 0, "field_id": fmap["status"]["id"], "value": "MFJ"},
        {"page_index": 0, "field_id": fmap["basis"]["id"], "value": "Accrual"},
    ]
    bprev = form_batch_preview({"path": str(authored), "source_sha256": listing["source_sha256"], "changes": changes})
    form_batch_apply({"path": str(authored), "source_sha256": listing["source_sha256"],
                      "changes": changes, "preview_id": bprev["preview_id"], "output_path": str(filled)})
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        tot_rects = [[float(v) for v in k.Rect] for k in tot.Kids]
    expected = {
        "values": {
            "item_a": "$100.00",
            "item_b": "$50.00",
            "total": "$150.00",
            "status": "MFJ",
            "basis": "Accrual",
        },
        "widget_rects": {"total": tot_rects},
        "tab_order_names_p1": ["item_a", "item_b", "total", "total", "status", "prep_sig", "Cash Basis", "Accrual Basis"],
        "unsigned_signatures": ["prep_sig"],
        "page_geometry": [{"rotate": 0, "display_size": [612, 792]}],
        "widget_display_rects": _display_rects_from_listing(listing, ["item_a", "item_b", "status", "basis"]),
    }
    return authored, filled, expected


def test_oracle_accepts_valid_baseline(tmp_path):
    authored, filled, expected = _make_baseline_filled(tmp_path)
    ok_res = verify_pdf_contract(filled, source_path=authored, expected=expected)
    assert ok_res["readers"]["pypdf"]["status"] == "PASS"
    assert ok_res["readers"]["pypdfium2"]["status"] == "PASS"
    if sys.platform == "darwin":
        assert ok_res["readers"]["pdfkit"]["status"] == "PASS"
    else:
        assert ok_res["readers"]["pdfkit"]["status"] in ("PASS", "NOT_AVAILABLE")


def test_oracle_rejects_corrupted_appearance_stream(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    bad = tmp_path / "c1_bad_ap.pdf"
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        tot.Kids[0].AP.N.write(tot.Kids[0].AP.N.read_bytes().replace(b"$150.00", b"$999.00"))
        pdf.save(bad)
    with pytest.raises(OracleFailure, match="appearance_stream_mismatch"):
        verify_pdf_contract(bad, expected=expected)


def test_oracle_rejects_corrupted_dropdown_export(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    bad = tmp_path / "c2_bad_export.pdf"
    with pikepdf.open(filled) as pdf:
        dd = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "status")
        dd[Name("/V")] = String("S")
        pdf.save(bad)
    with pytest.raises(OracleFailure, match="pypdf_value_mismatch|dropdown_export_mismatch"):
        verify_pdf_contract(bad, expected=expected)


def test_oracle_rejects_corrupted_calculated_total(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    bad = tmp_path / "c3_bad_total.pdf"
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        tot[Name("/V")] = String("$150.01")
        for k in tot.Kids:
            k.AP.N.write(k.AP.N.read_bytes().replace(b"$150.00", b"$150.01"))
        pdf.save(bad)
    with pytest.raises(OracleFailure, match="pypdf_value_mismatch|value_mismatch"):
        verify_pdf_contract(bad, expected=expected)


def test_oracle_rejects_true_swapped_fields(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    bad = tmp_path / "c4_swapped.pdf"
    with pikepdf.open(filled) as pdf:
        a = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "item_a")
        b = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "item_b")
        a[Name("/V")] = String("$50.00")
        b[Name("/V")] = String("$100.00")
        a.AP.N.write(a.AP.N.read_bytes().replace(b"$100.00", b"$50.00"))
        b.AP.N.write(b.AP.N.read_bytes().replace(b"$50.00", b"$100.00"))
        pdf.save(bad)
    with pytest.raises(OracleFailure, match="pypdf_value_mismatch|value_mismatch"):
        verify_pdf_contract(bad, expected=expected)


def test_oracle_rejects_shifted_non_first_widget(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    bad = tmp_path / "c_shifted_second_widget.pdf"
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        r = [float(x) for x in tot.Kids[1].Rect]
        tot.Kids[1][Name("/Rect")] = Array([r[0] + 25.0, r[1], r[2] + 25.0, r[3]])
        pdf.save(bad)
    with pytest.raises(OracleFailure, match="widget_rect_mismatch"):
        verify_pdf_contract(bad, expected=expected)


def test_oracle_rejects_stale_grant_and_bad_tab_order_and_false_sig(tmp_path):
    authored, filled, expected = _make_baseline_filled(tmp_path)
    authored_sha_before = _sha(authored)
    listing = form_fields({"path": str(authored), "page_index": 0})
    fmap = {f.get("name", f["label"]): f for f in listing["fields"]}
    item_a = fmap["item_a"]["id"]
    # Fabricated token: refused with the exact code, not merely a message that mentions it
    forged_out = tmp_path / "stale.pdf"
    with pytest.raises(FormCopyRefusal, match=r"^FORM_SOURCE_CHANGED: "):
        form_batch_apply({
            "path": str(authored), "source_sha256": listing["source_sha256"],
            "changes": [{"page_index": 0, "field_id": item_a, "value": "777"}],
            "preview_id": "0" * 64, "output_path": str(forged_out),
        })
    assert not forged_out.exists()
    assert _sha(authored) == authored_sha_before

    # Genuine stale grant 1: a real preview token replayed for a different value
    granted = form_batch_preview({"path": str(authored), "source_sha256": listing["source_sha256"],
                                  "changes": [{"page_index": 0, "field_id": item_a, "value": "777"}]})
    replay_out = tmp_path / "stale_replay.pdf"
    with pytest.raises(FormCopyRefusal, match=r"^FORM_SOURCE_CHANGED: ") as replay_exc:
        form_batch_apply({
            "path": str(authored), "source_sha256": listing["source_sha256"],
            "changes": [{"page_index": 0, "field_id": item_a, "value": "778"}],
            "preview_id": granted["preview_id"], "output_path": str(replay_out),
        })
    assert str(replay_exc.value).split(":", 1)[0] == "FORM_SOURCE_CHANGED"
    assert not replay_out.exists()

    # Genuine stale grant 2: the same token and source digest after the source bytes changed
    moved = tmp_path / "moved_after_grant.pdf"
    moved.write_bytes(authored.read_bytes() + b"\n% changed after grant\n")
    moved_out = tmp_path / "stale_moved.pdf"
    with pytest.raises(FormCopyRefusal, match=r"^FORM_SOURCE_CHANGED: ") as moved_exc:
        form_batch_apply({
            "path": str(moved), "source_sha256": listing["source_sha256"],
            "changes": [{"page_index": 0, "field_id": item_a, "value": "777"}],
            "preview_id": granted["preview_id"], "output_path": str(moved_out),
        })
    assert str(moved_exc.value).split(":", 1)[0] == "FORM_SOURCE_CHANGED"
    assert not moved_out.exists()

    # Control: the same grant used exactly as issued succeeds, so the refusals above are the staleness
    fresh_out = tmp_path / "fresh_grant.pdf"
    form_batch_apply({
        "path": str(authored), "source_sha256": listing["source_sha256"],
        "changes": [{"page_index": 0, "field_id": item_a, "value": "777"}],
        "preview_id": granted["preview_id"], "output_path": str(fresh_out),
    })
    assert fresh_out.exists()
    assert _sha(authored) == authored_sha_before

    c5 = tmp_path / "c5_bad_tab.pdf"
    with pikepdf.open(filled) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        annots[0], annots[1] = annots[1], annots[0]
        pdf.pages[0].obj[Name("/Annots")] = Array(annots)
        pdf.save(c5)
    with pytest.raises(OracleFailure, match="tab_order_mismatch"):
        verify_pdf_contract(c5, expected=expected)

    c6 = tmp_path / "c6_false_sig.pdf"
    with pikepdf.open(filled) as pdf:
        sig = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "prep_sig")
        sig[Name("/V")] = pdf.make_indirect(pikepdf.Dictionary(Type=Name("/Sig"), ByteRange=Array([0, 1, 2, 3])))
        pdf.save(c6)
    with pytest.raises(OracleFailure, match="false_signature_claim"):
        verify_pdf_contract(c6, expected=expected)


def test_oracle_rejects_rotation_after_author_geometry_and_widget_positions(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    rotated = tmp_path / "c7_rotated_after_author.pdf"
    with pikepdf.open(filled) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.save(rotated)
    with pytest.raises(OracleFailure, match=r"^page_geometry_mismatch: page 1"):
        verify_pdf_contract(rotated, expected=expected)
    positions_only = {k: v for k, v in expected.items() if k != "page_geometry"}
    with pytest.raises(OracleFailure, match=r"^widget_display_rect_mismatch: item_a\[0\]"):
        verify_pdf_contract(rotated, expected=positions_only)
    # Cause control: raw /Rect, values and tab order are untouched by /Rotate, so without the display
    # expectations the rotated copy is not caught. The two refusals above come from the display checks.
    raw_only = {k: v for k, v in positions_only.items() if k != "widget_display_rects"}
    assert verify_pdf_contract(rotated, expected=raw_only)["readers"]["pypdf"]["status"] == "PASS"


def test_oracle_maps_rotated_at_author_positions_and_rejects_later_rotation(tmp_path):
    src = tmp_path / "rot90_src.pdf"
    authored = tmp_path / "rot90_authored.pdf"
    c = Canvas(str(src), pagesize=(612, 792), invariant=1)
    c.drawString(72, 740, "Rotated At Author")
    c.showPage()
    c.save()
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 90
        pdf.pages[0].obj[Name("/CropBox")] = Array([20, 20, 592, 772])
        pdf.save(src)
    memo_req = [0.1, 0.15, 0.35, 0.05]
    fields = [
        {"kind": "text", "name": "memo", "page_number": 1, "rect": memo_req, "tab_index": 0},
        {"kind": "radio", "name": "method", "page_number": 1, "rect": [0.1, 0.4, 0.2, 0.04],
         "options": [
             {"value": "Cash", "label": "Cash Method", "rect": [0.1, 0.4, 0.04, 0.04], "tab_index": 1},
             {"value": "Accrual", "label": "Accrual Method", "rect": [0.26, 0.4, 0.04, 0.04], "tab_index": 2},
         ]},
    ]
    prev = form_author_preview({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1, "fields": fields})
    form_author_apply({"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
                       "preview_id": prev["preview_id"], "fields": fields, "output_path": str(authored)})
    listing = form_fields({"path": str(authored), "page_index": 0})
    expected = {
        "page_geometry": [{"rotate": 90, "display_size": [752, 572]}],
        "widget_display_rects": _display_rects_from_listing(listing, ["memo", "method"]),
    }
    # Anchor the captured positions to the authored request so the positive does not rest on the engine alone
    assert all(abs(a - b) < 0.003 for a, b in zip(expected["widget_display_rects"]["memo"][0], memo_req))
    assert set(expected["widget_display_rects"]["method"]) == {"Cash", "Accrual"}
    ok = verify_pdf_contract(authored, expected=expected)
    assert ok["readers"]["pypdf"]["status"] == "PASS"

    unrotated = tmp_path / "rot90_then_0.pdf"
    with pikepdf.open(authored) as pdf:
        pdf.pages[0].obj[Name("/Rotate")] = 0
        pdf.save(unrotated)
    with pytest.raises(OracleFailure, match=r"^page_geometry_mismatch: page 1"):
        verify_pdf_contract(unrotated, expected=expected)
    with pytest.raises(OracleFailure, match=r"^widget_display_rect_mismatch: memo\[0\]"):
        verify_pdf_contract(unrotated, expected={"widget_display_rects": expected["widget_display_rects"]})


def test_oracle_checks_radio_option_by_export_value(tmp_path):
    _, filled, expected = _make_baseline_filled(tmp_path)
    # A description is never accepted in place of the export value
    by_desc = json.loads(json.dumps(expected))
    by_desc["values"]["basis"] = "Accrual Basis"
    with pytest.raises(OracleFailure, match=r"^pypdf_radio_mismatch: basis"):
        verify_pdf_contract(filled, expected=by_desc)
    wrong_option = json.loads(json.dumps(expected))
    wrong_option["values"]["basis"] = "Cash"
    with pytest.raises(OracleFailure, match=r"^pypdf_radio_mismatch: basis"):
        verify_pdf_contract(filled, expected=wrong_option)

    # /V names the right export value but a different option widget is shown selected
    bad = tmp_path / "c8_wrong_radio_kid.pdf"
    with pikepdf.open(filled) as pdf:
        rad = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "basis")
        assert rad.V == Name("/Accrual")
        for kid in rad.Kids:
            on = next(str(s) for s in kid.AP.N.keys() if str(s) != "/Off")
            kid[Name("/AS")] = Name(on) if on == "/Cash" else Name("/Off")
        pdf.save(bad)
    with pytest.raises(OracleFailure, match=r"^radio_option_mismatch: basis"):
        verify_pdf_contract(bad, expected=expected)

    # Radio display positions are keyed by export value: swapping the two option positions is caught
    swapped = json.loads(json.dumps(expected))
    rects = swapped["widget_display_rects"]["basis"]
    rects["Cash"], rects["Accrual"] = rects["Accrual"], rects["Cash"]
    with pytest.raises(OracleFailure, match=r"^widget_display_rect_mismatch: basis\[(Accrual|Cash)\]"):
        verify_pdf_contract(filled, expected=swapped)


def test_oracle_reads_checkbox_on_state_and_rejects_wrong_checkbox(tmp_path):
    src, filled = _make_named_state_checkbox(tmp_path, "Checked")
    with pikepdf.open(filled) as pdf:
        cb = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "agree")
        assert cb.V == Name("/Checked") and cb.AS == Name("/Checked")
    ok = verify_pdf_contract(filled, expected={"values": {"agree": True}})
    assert ok["readers"]["pypdf"]["status"] == "PASS"
    if sys.platform == "darwin":
        assert ok["readers"]["pdfkit"]["status"] == "PASS"

    # Wrong checkbox state in both directions
    with pytest.raises(OracleFailure, match=r"^pypdf_checkbox_mismatch: agree"):
        verify_pdf_contract(filled, expected={"values": {"agree": False}})
    with pytest.raises(OracleFailure, match=r"^pypdf_checkbox_mismatch: agree"):
        verify_pdf_contract(src, expected={"values": {"agree": True}})

    # A forged /Yes value is refused because this checkbox's saved on-state is /Checked
    forged = tmp_path / "cb_forged_yes.pdf"
    with pikepdf.open(filled) as pdf:
        cb = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "agree")
        cb[Name("/V")] = Name("/Yes")
        cb[Name("/AS")] = Name("/Yes")
        pdf.save(forged)
    with pytest.raises(OracleFailure, match=r"^pypdf_checkbox_mismatch: agree"):
        verify_pdf_contract(forged, expected={"values": {"agree": True}})

    # /V claims the on-state but the widget still shows Off
    stale_as = tmp_path / "cb_stale_as.pdf"
    with pikepdf.open(filled) as pdf:
        cb = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "agree")
        cb[Name("/AS")] = Name("/Off")
        pdf.save(stale_as)
    with pytest.raises(OracleFailure, match=r"^checkbox_appearance_state_mismatch: agree"):
        verify_pdf_contract(stale_as, expected={"values": {"agree": True}})


def test_validation_runner_reports_failure_under_minus_O(tmp_path):
    manifest = generate_corpus(tmp_path)
    bad_manifest_path = tmp_path / "bad_manifest.json"
    bad_manifest = json.loads(json.dumps(manifest))
    bad_manifest["cases"] = [c for c in bad_manifest["cases"] if c["id"] == "decimal_ties_and_fallback"]
    bad_manifest["cases"][0]["expected"]["tie_even"] = "999.99"
    bad_manifest_path.write_text(json.dumps(bad_manifest), encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, "-O", "-m", "tools.forms_validation.run_validation",
         "--artifact-dir", str(tmp_path), "--manifest", str(bad_manifest_path)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    report = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert report["summary"]["failures"] >= 1
    assert report["results"][0]["status"] == "FAIL"


def test_ap_text_tokenizer_handles_nested_parens_brackets_and_hex(tmp_path):
    dummy = tmp_path / "t.pdf"
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page()
        st1 = pdf.make_stream(b"[(a[b] (nested) \\50) -20 <243130>] TJ")
        assert _extract_ap_text(st1) == "a[b] (nested) ($10"
        st2 = pdf.make_stream(b"(Hello \\(World\\)) Tj")
        assert _extract_ap_text(st2) == "Hello (World)"


@pytest.mark.skipif(sys.platform != "darwin", reason="Apple PDFKit/Quartz runs on macOS only")
def test_pdfkit_direct_rejects_blank_wrong_choice_wrong_radio_swapped_and_missing(tmp_path):
    _, filled, _ = _make_baseline_filled(tmp_path)
    opt_labels = {"status": {"S": "Single", "MFJ": "Married Joint"}, "basis": {"Cash Basis": "Cash Basis", "Accrual Basis": "Accrual Basis"}}
    kinds = {"status": "choice", "basis": "radio"}

    # 1. Wrong choice export & wrong radio kid selected (directly in PDFKit without pypdf gating)
    with pytest.raises(OracleFailure, match="pdfkit_choice_mismatch"):
        _pdfkit_verify(filled, {"status": "S"}, opt_labels, kinds)
    with pytest.raises(OracleFailure, match="pdfkit_radio_mismatch"):
        _pdfkit_verify(filled, {"basis": "Cash"}, opt_labels, kinds)
    # Description in place of the export value is refused even when the label map offers it
    with pytest.raises(OracleFailure, match="pdfkit_radio_mismatch"):
        _pdfkit_verify(filled, {"basis": "Accrual Basis"}, {"basis": {"Accrual": "Accrual Basis"}}, kinds)

    # 2. Blank dropdown & all-off radio rejected directly by PDFKit
    blank_dd = tmp_path / "blank_dd.pdf"
    with pikepdf.open(filled) as pdf:
        dd = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "status")
        dd[Name("/V")] = String("")
        dd[Name("/I")] = Array([])
        rad = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "basis")
        rad[Name("/V")] = Name("/Off")
        for k in rad.Kids:
            k[Name("/AS")] = Name("/Off")
        pdf.save(blank_dd)
    with pytest.raises(OracleFailure, match="pdfkit_choice_mismatch"):
        _pdfkit_verify(blank_dd, {"status": "MFJ"}, opt_labels, kinds)
    with pytest.raises(OracleFailure, match="pdfkit_radio_mismatch"):
        _pdfkit_verify(blank_dd, {"basis": "Accrual"}, opt_labels, kinds)

    # 3. Swapped & missing text fields rejected directly by PDFKit
    with pytest.raises(OracleFailure, match="pdfkit_value_mismatch"):
        _pdfkit_verify(filled, {"item_a": "$50.00", "item_b": "$100.00"}, opt_labels, kinds)
    with pytest.raises(OracleFailure, match="pdfkit_missing_field"):
        _pdfkit_verify(filled, {"nonexistent": "1"}, opt_labels, kinds)
