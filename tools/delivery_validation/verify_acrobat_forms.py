"""Live Acrobat checks for FORM-04 (every field kind fills in both programs) and FORM-05 (same math)."""

from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import shutil
import tempfile

from acrobat_driver import REPO, main, run

import pikepdf
from reportlab.pdfgen.canvas import Canvas

from workpaper_engine.form_author import form_author_apply, form_author_preview
from workpaper_engine.form_copy import form_batch_apply, form_batch_preview, form_calc_preview, form_fields
from workpaper_engine.pdf_signatures import validate_pdf_signatures

CORPUS = REPO / "docs/form-calculations/corpus"
READ = ("var o={};for(var i=0;i<this.numFields;i++){var n=this.getNthFieldName(i),f=this.getField(n);"
        "o[n]={type:f.type,value:f.type=='signature'?'':f.valueAsString};}return o;")
ORDER = ["entity", "basis", "basis", "closed", "amount", "note", "reviewed", "signoff"]


def _sha(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _fields(path: Path) -> dict:
    return {f.get("name", f["label"]): f for f in form_fields({"path": str(path), "page_index": 0})["fields"]}


def _fill(src: Path, out: Path, values: dict, *, keep_precision: bool = False) -> None:
    ids = _fields(src)
    base = {"path": str(src), "source_sha256": _sha(src),
            "changes": [{"page_index": 0, "field_id": ids[k]["id"], "value": v} for k, v in values.items()]}
    if keep_precision:
        base["preserve_input_precision"] = True
    preview = form_batch_preview(base)
    form_batch_apply({**base, "preview_id": preview["preview_id"], "output_path": str(out)})


def _author(folder: Path) -> Path:
    src, out = folder / "blank.pdf", folder / "authored.pdf"
    canvas = Canvas(str(src), invariant=1)
    canvas.drawString(72, 740, "Made-up organizer")
    canvas.save()
    # Listed out of order on purpose: tab_index alone sets the order.
    fields = [
        {"kind": "signature", "name": "signoff", "page_number": 1, "rect": [0.1, 0.8, 0.4, 0.07], "tab_index": 7},
        {"kind": "text", "name": "note", "page_number": 1, "rect": [0.1, 0.6, 0.4, 0.04], "tab_index": 5},
        {"kind": "date", "name": "closed", "page_number": 1, "rect": [0.1, 0.4, 0.3, 0.04],
         "date_format": "MM/DD/YYYY", "tab_index": 3},
        {"kind": "checkbox", "name": "reviewed", "page_number": 1, "rect": [0.1, 0.7, 0.04, 0.03], "tab_index": 6},
        {"kind": "text", "name": "amount", "page_number": 1, "rect": [0.1, 0.5, 0.3, 0.04], "tab_index": 4,
         "format": {"kind": "currency", "decimals": 2, "thousands_sep": True, "negative_style": "parens"}},
        {"kind": "dropdown", "name": "entity", "page_number": 1, "rect": [0.1, 0.2, 0.4, 0.04], "tab_index": 0,
         "options": [{"value": "S", "label": "S corporation"}, {"value": "P", "label": "Partnership"}]},
        {"kind": "radio", "name": "basis", "page_number": 1, "rect": [0.1, 0.3, 0.4, 0.04], "options": [
            {"value": "Cash", "label": "Cash", "rect": [0.1, 0.3, 0.04, 0.03], "tab_index": 1},
            {"value": "Accrual", "label": "Accrual", "rect": [0.3, 0.3, 0.04, 0.03], "tab_index": 2}]},
    ]
    command = {"path": str(src), "expected_sha256": _sha(src), "preview_page_number": 1,
               "tab_order_mode": "explicit", "fields": fields}
    form_author_apply({**command, "preview_id": form_author_preview(command)["preview_id"], "output_path": str(out)})
    return out


def _tab_order(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        return [str(a.get("/T") or a.Parent.T) for a in pdf.pages[0].obj.Annots]


def form04_filled_in_acrobat_opens_in_ledgerpdf():
    wanted = {"entity": "P", "basis": "Accrual", "closed": "12/31/2025", "amount": "($1,250.75)",
              "note": "Filled in Acrobat", "reviewed": True}
    with tempfile.TemporaryDirectory(prefix="lpdf-form04-") as folder:
        authored, saved = _author(Path(folder)), Path(folder) / "from_acrobat.pdf"
        assert _tab_order(authored) == ORDER, _tab_order(authored)
        run(authored, "var v={entity:'P',basis:'Accrual',closed:'12/31/2025',amount:-1250.75,"
                      "note:'Filled in Acrobat',reviewed:'Yes'};for(var k in v)this.getField(k).value=v[k];", saved)
        seen = _fields(saved)
        assert {k: seen[k]["value"] for k in wanted} == wanted, seen
        assert seen["signoff"]["kind"] == "signature" and seen["signoff"]["signed"] is False
        assert _tab_order(saved) == ORDER, _tab_order(saved)
        # And LedgerPDF can carry on filling what Acrobat saved.
        again = Path(folder) / "again.pdf"
        _fill(saved, again, {"entity": "S", "basis": "Cash", "closed": "01/02/2026", "amount": "10", "note": "Back"})
        after = _fields(again)
        assert [after[k]["value"] for k in ("entity", "basis", "closed", "amount", "note")] == \
            ["S", "Cash", "01/02/2026", "$10.00", "Back"], after
        return {k: seen[k]["value"] for k in wanted}


def form04_filled_in_ledgerpdf_opens_in_acrobat():
    with tempfile.TemporaryDirectory(prefix="lpdf-form04-") as folder:
        authored, filled = _author(Path(folder)), Path(folder) / "from_ledgerpdf.pdf"
        _fill(authored, filled, {"entity": "P", "basis": "Accrual", "closed": "12/31/2025",
                                 "amount": "-1250.75", "note": "Filled here", "reviewed": True})
        seen = run(filled, READ)
        assert {k: v["type"] for k, v in seen.items()} == {
            "entity": "combobox", "basis": "radiobutton", "closed": "text", "amount": "text", "note": "text",
            "reviewed": "checkbox", "signoff": "signature"}, seen
        got = {k: v["value"] for k, v in seen.items() if k != "signoff"}
        assert got == {"entity": "P", "basis": "Accrual", "closed": "12/31/2025", "amount": "-1250.75",
                       "note": "Filled here", "reviewed": "Yes"}, got
        return got


def form04_signature_box_signed_in_acrobat():
    from verify_acrobat_signatures import PASSWORD, make_p12
    with tempfile.TemporaryDirectory(prefix="lpdf-form04-") as folder:
        signed = _author(Path(folder))
        p12 = make_p12(Path(folder) / "signer.p12", "Made-up Signer")
        run(signed, f"var h=security.getHandler('Adobe.PPKLite');h.login({{cPassword:{PASSWORD!r},cDIPath:{str(p12)!r}}});"
                      f"this.getField('signoff').signatureSign("
                    f"{{oSig:h,oInfo:{{password:{PASSWORD!r}}},bUI:false}});h.logout();")
        result = validate_pdf_signatures({"path": str(signed)})
        seen = [(s["fieldName"], s["integrityValid"], s["coversWholeDocument"]) for s in result["signatures"]]
        assert seen == [("signoff", True, True)], result
        return seen


def _numeric_boxes(path: Path) -> dict:
    """Read the fixed corpus directly. Do not infer an appearance by reformatting /V."""
    boxes = {}
    with pikepdf.open(path) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            name = str(field.T)
            assert name not in boxes, name
            raw = str(field.get("/V", ""))
            painted = []
            for args, op in pikepdf.parse_content_stream(field.AP.N):
                assert str(op) not in ("TJ", "'", '"'), (name, str(op))
                if str(op) == "Tj":
                    painted.append(str(args[0]))
            boxes[name] = (Decimal(raw) if raw else None, "".join(painted))
    return boxes


def _check_cross_saves(captures: list[tuple[str, Path]]) -> None:
    """Use each Acrobat save as both a starting point and an independent target."""
    # Only change inputs. Copying calculated fields would hide a broken calculation chain.
    inputs = {
        "01_schedule_c_chained_sums": ("wages",),
        "02_invoice_exact_product_and_total": ("qty_1", "price_1"),
        "03_percent_rounding_and_cap": ("base_amt", "carryover", "statutory_cap", "tentative_ded"),
    }
    references = {path: _numeric_boxes(path) for _, path in captures}
    original = {path: _sha(path) for path in references}
    with tempfile.TemporaryDirectory(prefix="lpdf-resave-") as directory:
        for name, keys in inputs.items():
            variants = [path for form, path in captures if form == name]
            assert len(set(variants)) >= 2, (name, "need distinct Acrobat saves")
            for start, end in permutations(variants, 2):
                changed = [key for key in keys if references[start][key][0] != references[end][key][0]]
                assert changed, (name, start.name, end.name, "no input change")
                source = start
                for step, target in enumerate((end, start)):
                    expected = references[target]
                    edits = {key: "" if expected[key][0] is None else str(expected[key][0]) for key in changed}
                    out = Path(directory) / f"{start.stem}-{end.stem}-{step}.pdf"
                    before = _sha(source)
                    _fill(source, out, edits, keep_precision=True)
                    context = (name, start.name, end.name, step)
                    assert _sha(source) == before, (context, "source changed")
                    saved = _numeric_boxes(out)
                    assert saved.keys() == expected.keys(), (context, "saved field set changed")
                    for key, value in saved.items():
                        assert value == expected[key], (context, key, value, expected[key])
                    fields = _fields(out)
                    assert fields.keys() == expected.keys(), (context, "listed field set changed")
                    for key, field in fields.items():
                        displayed = field.get("display_value", field["value"])
                        assert displayed == expected[key][1], (context, key, displayed, expected[key][1])
                    source = out
    assert all(_sha(path) == digest for path, digest in original.items()), "Acrobat capture changed"


def form05_same_results_on_the_fixed_forms():
    cases = [("01_schedule_c_chained_sums", {}), ("01_schedule_c_chained_sums", {"wages": "51000.00"}),
             ("02_invoice_exact_product_and_total", {}), ("02_invoice_exact_product_and_total", {"qty_1": "15"}),
             ("02_invoice_exact_product_and_total", {"price_1": ""}), ("03_percent_rounding_and_cap", {}),
             ("03_percent_rounding_and_cap", {"tentative_ded": "12000.00"}),
             ("03_percent_rounding_and_cap", {"statutory_cap": ""}),
             ("03_percent_rounding_and_cap", {"base_amt": "200.554"}),
             ("03_percent_rounding_and_cap", {"base_amt": "200.554", "carryover": "0.004"}),
             ("03_percent_rounding_and_cap", {"base_amt": "-0.004", "carryover": "-0.004"}),
             ("03_percent_rounding_and_cap", {"base_amt": "0.004", "carryover": "-0.004"}),
             ("03_percent_rounding_and_cap", {"base_amt": "100.554", "carryover": "0.004"}),
             ("03_percent_rounding_and_cap", {"base_amt": "1.995", "carryover": "-0.005"}),
             ("04_ledgerpdf_only_tax_worksheet", {}),
             ("04_ledgerpdf_only_tax_worksheet", {"opt_credit": "625.00"}),
             ("04_ledgerpdf_only_tax_worksheet", {"gross_income": "120000.00"})]
    seen, wrong = [], []
    captures = []
    with tempfile.TemporaryDirectory(prefix="lpdf-form05-") as folder:
        for index, (name, edits) in enumerate(cases):
            src, theirs, ours = (Path(folder) / f"{kind}{index}.pdf" for kind in ("case", "acrobat", "ledger"))
            shutil.copy2(CORPUS / f"{name}.pdf", src)
            run(src, f"var e={json.dumps(edits)};for(var k in e)this.getField(k).value=e[k];this.calculateNow();", theirs)
            if not name.startswith("04"):
                captures.append((name, theirs))
            keep_precision = "base_amt" in edits
            if edits:
                _fill(src, ours, edits, keep_precision=keep_precision)
            else:
                ours = src
            listings = [_fields(path) for path in (ours, theirs)]
            pair = [{k: f["value"] for k, f in listing.items()} for listing in listings]
            local, adobe = _numeric_boxes(ours), _numeric_boxes(theirs)
            assert local.keys() == adobe.keys() == _numeric_boxes(src).keys() == pair[0].keys() == pair[1].keys()
            # Logical values can agree even if both listings hide a painted minus.
            # Check each listing independently against its own appearance stream.
            for listing, boxes in zip(listings, (local, adobe)):
                for key, field in listing.items():
                    displayed = field.get("display_value", field["value"])
                    assert displayed == boxes[key][1], (name, key, displayed, boxes[key][1])
            if "carryover" in edits and edits["base_amt"] == "200.554":
                assert local["ded_total"] == (Decimal("15200.558"), "$15,200.56"), local
            if name.startswith("04") and edits:
                # Acrobat has no built-in subtraction, percentage or fallback, so these boxes are labeled
                # "LedgerPDF only": Acrobat leaves them alone and LedgerPDF works them out on reopening.
                stale = [k for k in pair[0] if pair[0][k] != pair[1][k]]
                redone = form_calc_preview({"path": str(theirs), "source_sha256": _sha(theirs)})["recalculated"]
                expected = {"eff_credit"} if "opt_credit" in edits else {"net_income", "tax_due", "eff_rate"}
                assert set(stale) == {k for k in local if local[k] != adobe[k]} == expected, stale
                calculated = {"net_income", "tax_due", "eff_rate", "eff_credit"}
                assert len(redone) == len(calculated)
                assert {r["name"]: r["after"] for r in redone} == {k: pair[0][k] for k in calculated}, redone
                if "opt_credit" in edits:
                    assert local["eff_credit"] == (Decimal("625"), "$625.00")
                seen.append({"form": name, "edit": edits, "ledgerpdf_only": stale})
                continue
            assert local == adobe, {k: (local[k], adobe[k]) for k in local if local[k] != adobe[k]}
            row = {"form": name, "edit": edits, "preserve_input_precision": keep_precision, "different": {k: [pair[0][k], pair[1][k]] for k in pair[0] if pair[0][k] != pair[1][k]}}
            seen.append(row)
            wrong += [row] if row["different"] else []
        _check_cross_saves(captures)
    assert not wrong, wrong
    return seen


if __name__ == "__main__":
    raise SystemExit(main("Acrobat forms", [
        form04_filled_in_acrobat_opens_in_ledgerpdf, form04_filled_in_ledgerpdf_opens_in_acrobat,
        form04_signature_box_signed_in_acrobat, form05_same_results_on_the_fixed_forms]))
