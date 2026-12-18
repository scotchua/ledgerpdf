"""Generate and freeze a deterministic synthetic tax & accounting corpus for FORM-04 / FORM-05."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import pikepdf
from pikepdf import Array, Dictionary, Name, String
from reportlab.pdfgen.canvas import Canvas

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine"))
from workpaper_engine import session_store  # noqa: E402


DEFAULT_ARTIFACT_DIR = Path("/tmp/ledgerpdf-gemini-forms-repairs-artifacts")


def _sha_file(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _make_static_pdf(
    path: Path,
    *,
    pages: int = 1,
    pagesize: tuple[float, float] = (612, 792),
    crop: tuple[float, float, float, float] | None = None,
    rotate: int = 0,
    user_unit: float = 1.0,
    with_struct: bool = False,
    with_bookmarks: bool = False,
    with_note: bool = False,
    title: str = "Synthetic Tax Schedule",
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = Canvas(str(path), pagesize=pagesize, invariant=1)
    for n in range(1, pages + 1):
        c.setFont("Helvetica", 12)
        c.drawString(72, pagesize[1] - 52, f"{title} — Page {n}")
        if with_bookmarks:
            c.bookmarkPage(f"p{n}")
            c.addOutlineEntry(f"Schedule {n}", f"p{n}", level=0)
        c.showPage()
    c.save()
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        for page in pdf.pages:
            if crop is not None:
                page.obj[Name("/CropBox")] = Array(list(crop))
            if rotate:
                page.obj[Name("/Rotate")] = rotate
            if user_unit != 1.0:
                page.obj[Name("/UserUnit")] = user_unit
        if with_struct:
            pdf.Root[Name("/MarkInfo")] = Dictionary(Marked=True)
            pdf.Root[Name("/StructTreeRoot")] = pdf.make_indirect(Dictionary(Type=Name("/StructTreeRoot"), K=Array([])))
        if with_note:
            note = pdf.make_indirect(Dictionary(
                Type=Name("/Annot"),
                Subtype=Name("/Text"),
                Rect=Array([36, 36, 56, 56]),
                Contents=String("Workpaper tickmark note"),
            ))
            pdf.pages[0].obj[Name("/Annots")] = Array([note])
        pdf.save(path)


def generate_corpus(out_root: Path) -> dict:
    corpus_dir = out_root / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    cases: list[dict] = []

    # 1. All 4 distinct physical page rotations with non-zero CropBox + one post-author binder rotation case
    for src_rot in (0, 90, 180, 270):
        cid = f"rot_page_{src_rot}"
        src_pdf = corpus_dir / "rotations" / f"{cid}.pdf"
        _make_static_pdf(
            src_pdf,
            pages=1,
            pagesize=(640, 820),
            crop=(20, 20, 620, 800),
            rotate=src_rot,
            title=f"Rotated Page {src_rot}",
        )
        fields = [
            {"kind": "text", "name": "client_id", "description": "Client ID", "page_number": 1, "rect": [0.08, 0.12, 0.30, 0.05], "tab_index": 0},
            {"kind": "date", "name": "filing_date", "description": "Filing Date", "page_number": 1, "rect": [0.45, 0.12, 0.25, 0.05], "date_format": "MM/DD/YYYY", "tab_index": 1},
            {"kind": "dropdown", "name": "entity", "description": "Entity Type", "page_number": 1, "rect": [0.08, 0.25, 0.30, 0.05],
             "options": [{"value": "C", "label": "C-Corp"}, {"value": "S", "label": "S-Corp"}], "tab_index": 2},
            {"kind": "checkbox", "name": "final_flag", "description": "Final Return", "page_number": 1, "rect": [0.45, 0.25, 0.04, 0.04], "tab_index": 3},
            {"kind": "radio", "name": "method", "description": "Method", "page_number": 1, "rect": [0.08, 0.38, 0.30, 0.05],
             "options": [
                 {"value": "Cash", "label": "Cash Method", "rect": [0.08, 0.38, 0.04, 0.04], "tab_index": 4},
                 {"value": "Accrual", "label": "Accrual Method", "rect": [0.22, 0.38, 0.04, 0.04], "tab_index": 5},
             ]},
            {"kind": "signature", "name": "signer_slot", "description": "Signer", "page_number": 1, "rect": [0.08, 0.55, 0.35, 0.06], "tab_index": 6},
        ]
        cases.append({
            "id": cid,
            "category": "actual_edit",
            "subtype": "rotation_crop",
            "source_pdf": str(src_pdf.relative_to(corpus_dir)),
            "source_sha256": _sha_file(src_pdf),
            "source_rotation": src_rot,
            "author_fields": fields,
            "tab_order_mode": "explicit",
            "fill_values": {
                "client_id": f"ACC-{src_rot}",
                "filing_date": "2026-04-15",
                "entity": "S",
                "final_flag": True,
                "method": "Accrual",
            },
            "expected": {
                "client_id": f"ACC-{src_rot}",
                "filing_date": "04/15/2026",
                "entity": "S",
                "final_flag": True,
                "method": "Accrual",
                "signer_slot": "",
                "tab_order_names_p1": ["client_id", "filing_date", "entity", "final_flag", "Cash Method", "Accrual Method", "signer_slot"],
                "unsigned_signatures": ["signer_slot"],
            },
        })

    # 2. Multi-page tax schedule with complex calculation DAG, negative currency, zero vs missing, override & reset
    tax_pdf = corpus_dir / "schedules" / "tax_return_3page.pdf"
    _make_static_pdf(
        tax_pdf,
        pages=3,
        crop=(10, 10, 602, 782),
        with_struct=True,
        with_bookmarks=True,
        with_note=True,
        title="Synthetic Form 1120 Return",
    )
    tax_fields = [
        {"kind": "text", "name": "rev_q1", "description": "Amount Line", "page_number": 1, "rect": [0.1, 0.15, 0.28, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}, "tab_index": 0},
        {"kind": "text", "name": "rev_q2", "description": "Amount Line", "page_number": 1, "rect": [0.5, 0.15, 0.28, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}, "tab_index": 1},
        {"kind": "text", "name": "cogs", "description": "Cost of Goods", "page_number": 1, "rect": [0.1, 0.28, 0.28, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}, "tab_index": 2},
        {"kind": "text", "name": "net_income", "description": "Net Income", "read_only": True, "allow_override": True,
         "page_number": 1, "rect": [0.5, 0.28, 0.28, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "formula", "expression": "SUM(rev_q1, rev_q2) - cogs", "blank_mode": "skip"}, "tab_index": 3},
        {"kind": "text", "name": "tax_rate", "description": "Tax Rate", "default_value": "0.21",
         "page_number": 2, "rect": [0.1, 0.20, 0.22, 0.05],
         "format": {"kind": "percent", "decimals": 2}},
        {"kind": "text", "name": "fallback_credit", "description": "Credit Allowance",
         "page_number": 2, "rect": [0.5, 0.20, 0.25, 0.05],
         "format": {"kind": "currency", "decimals": 2}},
        {"kind": "text", "name": "effective_credit", "description": "Effective Credit", "read_only": True,
         "page_number": 2, "rect": [0.1, 0.35, 0.25, 0.05],
         "format": {"kind": "currency", "decimals": 2},
         "calculation": {"op": "if_blank", "field": "fallback_credit", "else_value": "500"}},
        {"kind": "text", "name": "tax_due", "description": "Total Tax Due", "read_only": True, "allow_override": False,
         "page_number": 3, "rect": [0.1, 0.25, 0.30, 0.05],
         "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"},
         "calculation": {"op": "formula", "expression": "ROUND(net_income * tax_rate - effective_credit, 2)", "blank_mode": "skip"},
         "widgets": [
             {"page_number": 1, "rect": [0.5, 0.50, 0.28, 0.05]},
             {"page_number": 3, "rect": [0.1, 0.25, 0.30, 0.05]},
         ]},
        {"kind": "date", "name": "sign_date", "description": "Return Date", "page_number": 3, "rect": [0.1, 0.55, 0.25, 0.05],
         "date_format": "MMM DD, YYYY"},
        {"kind": "signature", "name": "officer_sig", "description": "Officer Signature", "page_number": 3, "rect": [0.5, 0.55, 0.35, 0.06]},
    ]
    cases.append({
        "id": "tax_return_3page_full_dag",
        "category": "actual_edit",
        "subtype": "complex_dag_multipage",
        "source_pdf": str(tax_pdf.relative_to(corpus_dir)),
        "source_sha256": _sha_file(tax_pdf),
        "author_fields": tax_fields,
        "tab_order_mode": "explicit",
        "fill_values": {
            "rev_q1": "80000.12",
            "rev_q2": "20000.00",
            "cogs": "40000.12",
            "fallback_credit": "0",  # explicit zero must NOT trigger fallback 500!
            "sign_date": "2024-02-29",  # leap year formatted as MMM DD, YYYY
        },
        "expected": {
            "net_income": "$60,000.00",
            "effective_credit": "$0.00",
            "tax_due": "$12,600.00",
            "sign_date": "Feb 29, 2024",
            "officer_sig": "",
            "preserve_struct_tree": True,
            "preserve_bookmarks": True,
            "preserve_non_widget_annots": 1,
            "unsigned_signatures": ["officer_sig"],
        },
        "override_check": {
            "overrides": {"net_income": "50000"},
            "expected_after_override": {"net_income": "$50,000.00", "tax_due": "$10,500.00"},
            "expected_after_reset": {"net_income": "$60,000.00", "tax_due": "$12,600.00"},
        },
    })

    # 3. Custom /UserUnit = 2.0 + negative loss currency + ratio/percent + half_even rounding
    unit_pdf = corpus_dir / "schedules" / "user_unit_2_loss.pdf"
    _make_static_pdf(unit_pdf, pages=1, pagesize=(306, 396), user_unit=2.0, title="UserUnit 2 Schedule")
    cases.append({
        "id": "user_unit_2_loss_ratio",
        "category": "actual_edit",
        "subtype": "user_unit_rounding",
        "source_pdf": str(unit_pdf.relative_to(corpus_dir)),
        "source_sha256": _sha_file(unit_pdf),
        "author_fields": [
            {"kind": "text", "name": "income", "page_number": 1, "rect": [0.1, 0.15, 0.35, 0.06],
             "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}},
            {"kind": "text", "name": "expense", "page_number": 1, "rect": [0.55, 0.15, 0.35, 0.06],
             "format": {"kind": "currency", "decimals": 2, "negative_style": "parens"}},
            {"kind": "text", "name": "loss_net", "read_only": True, "page_number": 1, "rect": [0.1, 0.30, 0.35, 0.06],
             "format": {"kind": "currency", "decimals": 2, "negative_style": "parens", "rounding": "half_even"},
             "calculation": {"op": "difference", "minuend": "income", "subtrahends": ["expense"]}},
            {"kind": "text", "name": "exp_ratio", "read_only": True, "page_number": 1, "rect": [0.55, 0.30, 0.35, 0.06],
             "format": {"kind": "percent", "decimals": 2, "rounding": "half_even"},
             "calculation": {"op": "percent", "numerator": "expense", "denominator": "income", "scale": "1"}},
        ],
        "fill_values": {"income": "1000.00", "expense": "1250.50"},
        "expected": {"loss_net": "($250.50)", "exp_ratio": "125.05%"},
    })

    # 4. Rounding ties (half_even vs half_up), IEEE-754-failing Decimal sum (0.1 + 0.2), & blank->500 fallback (AF-validation-4, 5)
    tie_pdf = corpus_dir / "schedules" / "decimal_ties_fallback.pdf"
    _make_static_pdf(tie_pdf, pages=1, title="Decimal Rounding Ties & Blank Fallback")
    cases.append({
        "id": "decimal_ties_and_fallback",
        "category": "actual_edit",
        "subtype": "decimal_exactness",
        "source_pdf": str(tie_pdf.relative_to(corpus_dir)),
        "source_sha256": _sha_file(tie_pdf),
        "author_fields": [
            {"kind": "text", "name": "d1", "page_number": 1, "rect": [0.1, 0.12, 0.25, 0.05]},
            {"kind": "text", "name": "d2", "page_number": 1, "rect": [0.4, 0.12, 0.25, 0.05]},
            {"kind": "text", "name": "exact_03", "read_only": True, "page_number": 1, "rect": [0.1, 0.22, 0.25, 0.05],
             "calculation": {"op": "sum", "fields": ["d1", "d2"]}},
            {"kind": "text", "name": "tie_in", "page_number": 1, "rect": [0.4, 0.22, 0.25, 0.05]},
            {"kind": "text", "name": "tie_even", "read_only": True, "page_number": 1, "rect": [0.1, 0.32, 0.25, 0.05],
             "format": {"kind": "number", "decimals": 2, "rounding": "half_even"},
             "calculation": {"op": "round", "field": "tie_in", "decimals": 2, "rounding": "half_even"}},
            {"kind": "text", "name": "tie_up", "read_only": True, "page_number": 1, "rect": [0.4, 0.32, 0.25, 0.05],
             "format": {"kind": "number", "decimals": 2, "rounding": "half_up"},
             "calculation": {"op": "round", "field": "tie_in", "decimals": 2, "rounding": "half_up"}},
            {"kind": "text", "name": "blank_src", "page_number": 1, "rect": [0.1, 0.42, 0.25, 0.05]},
            {"kind": "text", "name": "fallback_val", "read_only": True, "page_number": 1, "rect": [0.4, 0.42, 0.25, 0.05],
             "format": {"kind": "currency", "decimals": 2},
             "calculation": {"op": "if_blank", "field": "blank_src", "else_value": "500"}},
        ],
        "fill_values": {"d1": "0.1", "d2": "0.2", "tie_in": "1.005"},
        "expected": {"exact_03": "0.3", "tie_even": "1.00", "tie_up": "1.01", "fallback_val": "$500.00"},
    })

    # 5. Legacy AcroForm compatibility: existing text+checkbox extended & filled (AF-validation-5)
    legacy_pdf = corpus_dir / "schedules" / "legacy_acroform_base.pdf"
    _make_static_pdf(legacy_pdf, pages=1, title="Legacy AcroForm Compatibility")
    with pikepdf.open(legacy_pdf, allow_overwriting_input=True) as pdf:
        # Use pikepdf-compatible standard legacy AcroForm created via form_author legacy plan first
        pass
    cases.append({
        "id": "legacy_acroform_extend_and_fill",
        "category": "actual_edit",
        "subtype": "legacy_compat",
        "legacy_prepopulate": [
            {"kind": "text", "name": "legacy_note", "page_number": 1, "rect": [0.1, 0.12, 0.3, 0.05]},
            {"kind": "checkbox", "name": "legacy_ok", "page_number": 1, "rect": [0.5, 0.12, 0.04, 0.04]},
        ],
        "source_pdf": str(legacy_pdf.relative_to(corpus_dir)),
        "source_sha256": _sha_file(legacy_pdf),
        "author_fields": [
            {"kind": "date", "name": "added_dt", "page_number": 1, "rect": [0.1, 0.25, 0.25, 0.05], "date_format": "YYYY-MM-DD"},
        ],
        "fill_values": {"legacy_note": "Prior Form", "legacy_ok": True, "added_dt": "2026-06-01"},
        "expected": {"legacy_note": "Prior Form", "legacy_ok": True, "added_dt": "2026-06-01"},
    })

    # 6. Portability: directory with spaces & Unicode accents/CJK
    uni_pdf = corpus_dir / "Portability Folder" / "Évaluation_2026_日本語 Report.pdf"
    _make_static_pdf(uni_pdf, pages=1, title="Unicode Portability Workpaper")
    cases.append({
        "id": "portability_spaces_unicode",
        "category": "actual_edit",
        "subtype": "portability",
        "source_pdf": str(uni_pdf.relative_to(corpus_dir)),
        "source_sha256": _sha_file(uni_pdf),
        "author_fields": [
            {"kind": "date", "name": "audit_dt", "page_number": 1, "rect": [0.1, 0.2, 0.3, 0.05], "date_format": "DD/MM/YYYY"},
            {"kind": "text", "name": "memo", "page_number": 1, "rect": [0.1, 0.35, 0.4, 0.05]},
        ],
        "fill_values": {"audit_dt": "2026-05-09", "memo": "Portable OK"},
        "expected": {"audit_dt": "09/05/2026", "memo": "Portable OK"},
    })

    # 5. Inspection case (read-only listing + calculation preview without authoring or mutation)
    cases.append({
        "id": "inspect_tax_schedule_dependencies",
        "category": "inspection",
        "subtype": "calc_preview_only",
        "source_case": "tax_return_3page_full_dag",
        "expected": {"order": ["effective_credit", "net_income", "tax_due"]},
    })

    # 6. Expected Refusal cases (safety & correctness proofs; separated strictly from edits!)
    base_refuse_pdf = corpus_dir / "refusals" / "plain.pdf"
    _make_static_pdf(base_refuse_pdf, pages=1, title="Refusal Base")

    enc_pdf = corpus_dir / "refusals" / "encrypted.pdf"
    _make_static_pdf(enc_pdf, pages=1, title="Encrypted")
    with pikepdf.open(enc_pdf, allow_overwriting_input=True) as pdf:
        pdf.save(enc_pdf, encryption=pikepdf.Encryption(user="secret", owner="owner", R=4))

    signed_pdf = corpus_dir / "refusals" / "signed.pdf"
    _make_static_pdf(signed_pdf, pages=1, title="Signed")
    with pikepdf.open(signed_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/AcroForm")] = pdf.make_indirect(Dictionary(Fields=Array([]), SigFlags=3))
        pdf.save(signed_pdf)

    locked_pdf = corpus_dir / "refusals" / "locked.pdf"
    _make_static_pdf(locked_pdf, pages=1, title="Locked")
    with pikepdf.open(locked_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/Perms")] = Dictionary(DocMDP=Dictionary())
        pdf.save(locked_pdf)

    xfa_pdf = corpus_dir / "refusals" / "xfa.pdf"
    _make_static_pdf(xfa_pdf, pages=1, title="XFA")
    with pikepdf.open(xfa_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/AcroForm")] = pdf.make_indirect(Dictionary(Fields=Array([]), XFA=String("<xdp/>")))
        pdf.save(xfa_pdf)

    js_pdf = corpus_dir / "refusals" / "untrusted_js.pdf"
    _make_static_pdf(js_pdf, pages=1, title="Scripted JS")
    with pikepdf.open(js_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root[Name("/OpenAction")] = Dictionary(S=Name("/JavaScript"), JS=String("app.alert(1);"))
        pdf.save(js_pdf)

    binder_pdf = corpus_dir / "refusals" / "private_binder.pdf"
    _make_static_pdf(binder_pdf, pages=1, title="Private Binder")
    with pikepdf.open(binder_pdf, allow_overwriting_input=True) as pdf:
        session_store.embed_session(pdf, {"formatVersion": 8, "pages": [], "sources": [], "marks": [], "tapes": [], "footingExceptions": []})
        pdf.save(binder_pdf)

    refusal_specs = [
        ("refuse_cycle", base_refuse_pdf, [
            {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05], "calculation": {"op": "sum", "fields": ["b"]}},
            {"kind": "text", "name": "b", "page_number": 1, "rect": [0.1, 0.2, 0.25, 0.05], "calculation": {"op": "sum", "fields": ["a"]}},
        ], "FORM_CALC_CYCLE"),
        ("refuse_unknown_ref", base_refuse_pdf, [
            {"kind": "text", "name": "a", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05], "calculation": {"op": "sum", "fields": ["ghost"]}},
        ], "FORM_CALC_UNKNOWN_REF"),
        ("refuse_div_zero", base_refuse_pdf, [
            {"kind": "text", "name": "n", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05], "default_value": "10"},
            {"kind": "text", "name": "d", "page_number": 1, "rect": [0.1, 0.2, 0.25, 0.05], "default_value": "0"},
            {"kind": "text", "name": "q", "page_number": 1, "rect": [0.1, 0.3, 0.25, 0.05],
             "calculation": {"op": "ratio", "numerator": "n", "denominator": "d"}},
        ], "FORM_CALC_DIV_ZERO"),
        ("refuse_overflow", base_refuse_pdf, [
            {"kind": "text", "name": "big", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05], "default_value": "999999999999999"},
            {"kind": "text", "name": "boom", "page_number": 1, "rect": [0.1, 0.2, 0.25, 0.05],
             "calculation": {"op": "product", "fields": ["big"], "constant": "10"}},
        ], "FORM_CALC_OVERFLOW"),
        ("refuse_invalid_date", base_refuse_pdf, [
            {"kind": "date", "name": "bad_dt", "page_number": 1, "rect": [0.1, 0.1, 0.25, 0.05],
             "date_format": "YYYY-MM-DD", "default_value": "2025-02-29"},
        ], "FORM_INVALID_DATE"),
        ("refuse_overlap", base_refuse_pdf, [
            {"kind": "text", "name": "x1", "page_number": 1, "rect": [0.1, 0.1, 0.30, 0.06]},
            {"kind": "text", "name": "x2", "page_number": 1, "rect": [0.2, 0.12, 0.30, 0.06]},
        ], "FORM_INVALID_VALUE"),
        ("refuse_encrypted", enc_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
        ("refuse_signed_sigflags", signed_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
        ("refuse_locked_perms", locked_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
        ("refuse_xfa", xfa_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
        ("refuse_untrusted_js", js_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
        ("refuse_private_binder", binder_pdf, [{"kind": "text", "name": "f", "page_number": 1, "rect": [0.1, 0.1, 0.3, 0.05]}], "FORM_UNSAFE_DOCUMENT"),
    ]
    for cid, spdf, flds, code in refusal_specs:
        cases.append({
            "id": cid,
            "category": "expected_refusal",
            "subtype": "author_refusal",
            "source_pdf": str(spdf.relative_to(corpus_dir)),
            "source_sha256": _sha_file(spdf),
            "author_fields": flds,
            "expected_code": code,
        })

    # Fill-time & batch refusals (bad numeric input, signature fill, calculated overwrite, batch invalid input, disabled override)
    for cid, target, val, subtype, extra, code in [
        ("refuse_fill_invalid_num", "rev_q1", "not-a-num", "fill_refusal", {}, "FORM_CALC_INVALID_INPUT"),
        ("refuse_fill_signature", "officer_sig", "John Doe", "fill_refusal", {}, "FORM_PROTECTED_FIELD"),
        ("refuse_fill_readonly", "net_income", "12345", "fill_refusal", {}, "FORM_PROTECTED_FIELD"),
        ("refuse_batch_invalid_num", "rev_q1", "not-a-num", "batch_refusal", {}, "FORM_CALC_INVALID_INPUT"),
        ("refuse_override_disabled", "tax_due", "100", "override_refusal", {"overrides": {"tax_due": "100"}}, "FORM_CALC_INVALID_SPEC"),
    ]:
        cases.append({
            "id": cid,
            "category": "expected_refusal",
            "subtype": subtype,
            "source_case": "tax_return_3page_full_dag",
            "target_field": target,
            "value": val,
            **extra,
            "expected_code": code,
        })

    manifest = {
        "schema_version": 1,
        "base_commit": "e5a530ef19abf3fce231345e496b9525f4e52932",
        "counts": {
            "actual_edit": sum(1 for c in cases if c["category"] == "actual_edit"),
            "inspection": sum(1 for c in cases if c["category"] == "inspection"),
            "expected_refusal": sum(1 for c in cases if c["category"] == "expected_refusal"),
        },
        "cases": cases,
    }
    manifest_path = corpus_dir / "expected_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    args = parser.parse_args()
    manifest = generate_corpus(args.out_dir)
    print(json.dumps(manifest["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
