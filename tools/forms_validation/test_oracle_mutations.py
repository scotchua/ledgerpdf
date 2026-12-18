"""Prove the multi-reader oracle rejects 6 classes of planted PDF corruptions."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import pikepdf
from pikepdf import Name, String
import pytest
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT))

from workpaper_engine.form_author import form_author_apply, form_author_preview  # noqa: E402
from workpaper_engine.form_copy import form_batch_apply, form_batch_preview, form_fields  # noqa: E402
from tools.forms_validation.oracle import OracleFailure, verify_pdf_contract  # noqa: E402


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
         "calculation": {"op": "sum", "fields": ["item_a", "item_b"]}, "tab_index": 2},
        {"kind": "dropdown", "name": "status", "page_number": 1, "rect": [0.5, 0.30, 0.25, 0.05],
         "options": [{"value": "S", "label": "Single"}, {"value": "MFJ", "label": "Married Joint"}], "tab_index": 3},
        {"kind": "signature", "name": "prep_sig", "page_number": 1, "rect": [0.1, 0.50, 0.35, 0.06], "tab_index": 4},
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
    ]
    bprev = form_batch_preview({"path": str(authored), "source_sha256": listing["source_sha256"], "changes": changes})
    form_batch_apply({"path": str(authored), "source_sha256": listing["source_sha256"],
                      "changes": changes, "preview_id": bprev["preview_id"], "output_path": str(filled)})
    expected = {
        "values": {
            "item_a": "$100.00",
            "item_b": "$50.00",
            "total": "$150.00",
            "status": "MFJ",
        },
        "tab_order_names_p1": ["item_a", "item_b", "total", "status", "prep_sig"],
        "unsigned_signatures": ["prep_sig"],
    }
    return authored, filled, expected


def test_oracle_accepts_valid_and_rejects_six_planted_corruptions(tmp_path):
    authored, filled, expected = _make_baseline_filled(tmp_path)
    # 0. Honest valid file must PASS across all readers
    ok_res = verify_pdf_contract(filled, source_path=authored, expected=expected)
    assert ok_res["readers"]["pypdf"]["status"] == "PASS"
    assert ok_res["readers"]["pypdfium2"]["status"] == "PASS"

    # 1. Corrupted appearance stream ($150.00 -> $999.00 inside AP /N while /V stays $150.00)
    c1 = tmp_path / "c1_bad_ap.pdf"
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        tot.AP.N.write(tot.AP.N.read_bytes().replace(b"$150.00", b"$999.00"))
        pdf.save(c1)
    with pytest.raises(OracleFailure, match="appearance_stream_mismatch"):
        verify_pdf_contract(c1, expected=expected)

    # 2. Corrupted export value (dropdown /V overwritten to wrong export 'S')
    c2 = tmp_path / "c2_bad_export.pdf"
    with pikepdf.open(filled) as pdf:
        dd = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "status")
        dd[Name("/V")] = String("S")
        pdf.save(c2)
    with pytest.raises(OracleFailure, match="dropdown_export_mismatch"):
        verify_pdf_contract(c2, expected=expected)

    # 3. Corrupted calculated total (off by $0.01)
    c3 = tmp_path / "c3_bad_total.pdf"
    with pikepdf.open(filled) as pdf:
        tot = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "total")
        tot[Name("/V")] = String("$150.01")
        tot.AP.N.write(tot.AP.N.read_bytes().replace(b"$150.00", b"$150.01"))
        pdf.save(c3)
    with pytest.raises(OracleFailure, match="value_mismatch"):
        verify_pdf_contract(c3, expected=expected)

    # 4. Corrupted field target (item_a and item_b values swapped on target widgets)
    c4 = tmp_path / "c4_wrong_target.pdf"
    with pikepdf.open(filled) as pdf:
        a = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "item_a")
        a[Name("/V")] = String("$50.00")
        a.AP.N.write(a.AP.N.read_bytes().replace(b"$100.00", b"$50.00"))
        pdf.save(c4)
    with pytest.raises(OracleFailure, match="value_mismatch"):
        verify_pdf_contract(c4, expected=expected)

    # 5. Corrupted tab order (/Annots order swapped on page 0)
    c5 = tmp_path / "c5_bad_tab_order.pdf"
    with pikepdf.open(filled) as pdf:
        annots = list(pdf.pages[0].obj.Annots)
        annots[0], annots[1] = annots[1], annots[0]
        pdf.pages[0].obj[Name("/Annots")] = pikepdf.Array(annots)
        pdf.save(c5)
    with pytest.raises(OracleFailure, match="tab_order_mismatch"):
        verify_pdf_contract(c5, expected=expected)

    # 6. False cryptographic signature claim injected into blank signature slot
    c6 = tmp_path / "c6_false_sig.pdf"
    with pikepdf.open(filled) as pdf:
        sig = next(f for f in pdf.Root.AcroForm.Fields if str(f.T) == "prep_sig")
        sig[Name("/V")] = pdf.make_indirect(pikepdf.Dictionary(Type=Name("/Sig"), ByteRange=pikepdf.Array([0, 1, 2, 3])))
        pdf.save(c6)
    with pytest.raises(OracleFailure, match="false_signature_claim"):
        verify_pdf_contract(c6, expected=expected)
