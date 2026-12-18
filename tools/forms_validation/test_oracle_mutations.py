"""Independent pytest suite proving the oracle & runner catch real defects, even under -O."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import pikepdf
from pikepdf import Array, Name, String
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
    with pytest.raises(FormCopyRefusal, match="FORM_SOURCE_CHANGED"):
        form_batch_apply({
            "path": str(authored), "source_sha256": listing["source_sha256"],
            "changes": [{"page_index": 0, "field_id": fmap["item_a"]["id"], "value": "777"}],
            "preview_id": "0" * 64, "output_path": str(tmp_path / "stale.pdf"),
        })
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
