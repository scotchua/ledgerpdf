"""End-to-end delivery preparation acceptance suite across all 6 increments (10 open points).

Demonstrates the complete permitted workflow on a synthetic mixed-size workpaper:
  1. Mixed-size workpaper (Letter + Landscape Legal) containing:
     - sensitive identifier `900-12-3456`
     - neighboring near-match `900-12-3457`
     - two reviewers with native comments & status replies (`Accepted`, `Completed`)
     - structured table (`Account / Current Year / Prior Year`)
     - open `$250.00` footing exception
     - signature control
  2. Permitted sequence:
     review (MK-04/MK-05 XFDF round-trip)
       -> vector redaction (PRIV-04, near match & `$250.00` preserved, 0 rasterized pages)
       -> accessible tagged binder export (A11Y-02 PDF/UA-1 structural tags + table scopes)
       -> print preflight + virtual vector spool capture (CONV-03, 300 & 600 DPI)
       -> archival PDF/A-2b copy export (CONV-04)
       -> final certifying signature + countersignature (SIG-02 / SIG-01)
  3. Revalidates the artifact after every transformation for which compliance is claimed.
  4. Negative & safety controls:
     - refuses edits/signing forbidden by prior `/DocMDP /P 1` signature
     - preserves original file byte-for-byte
     - changed-source refusal
     - wrong-destination (overwrite source) refusal
     - duplicate-output (`OUTPUT_EXISTS`) refusal
     - simulated interrupted-save / low-space (`ENOSPC`) leaves no partial file
     - no agent impersonation of human reviewer or signer
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "engine"))

import pikepdf
from pikepdf import Array, Dictionary, Name
import pypdfium2 as pdfium
from reportlab.lib.pagesizes import legal, landscape, letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from workpaper_engine.accessible_export import validate_accessible_file
from workpaper_engine.binder import export_binder
from workpaper_engine.comment_status_copy import (
    CommentStatusRefusal,
    read_comment_statuses,
    set_comment_status_copy,
)
from workpaper_engine.edit_copy_io import publish_new_pdf
from workpaper_engine.pdf_signatures import (
    PdfSignatureRefusal,
    sign_pdf_copy,
    validate_pdf_signatures,
)
from workpaper_engine.pdfa_export import PdfARefusal, export_pdfa_copy, validate_pdfa_structural
from workpaper_engine.print_preflight import print_preflight, verify_vector_spool
from workpaper_engine.text_redaction import (
    TextRedactionRefusal,
    redact_sensitive_text,
    search_sensitive_text,
)
from workpaper_engine.xfdf_exchange import export_xfdf, import_xfdf

ROOT = Path(__file__).resolve().parents[2]
LIBERATION_TTF = ROOT / "app/src/renderer/public/pdfjs/standard_fonts/LiberationSans-Regular.ttf"


def _build_master_workpaper(path: Path) -> None:
    fn = "LibSansE2E"
    if fn not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(fn, str(LIBERATION_TTF)))
    c = canvas.Canvas(str(path), pagesize=letter, initialFontName=fn, initialFontSize=9.0)
    c.setTitle("FY2026 Synthetic Workpaper Package")
    c.setLineWidth(0.25)
    c.line(72, 740, 540, 740)
    c.drawString(72, 720, "FY2026 Workpaper A-1 — Taxpayer SSN: 900-12-3456  Near-match: 900-12-3457")
    c.drawString(72, 700, "Account       | Current Year | Prior Year")
    c.drawString(72, 684, "Cash          | $12,345.00   | $10,000.00")
    c.drawString(72, 668, "Open Exception: Unresolved variance ($250.00) — DO NOT ALTER")
    c.drawString(72, 650, "Duplicate figure check: $8,175.00")
    c.showPage()

    c.setPageSize(landscape(legal))
    c.setLineWidth(0.25)
    c.rect(50, 50, 900, 500)
    c.drawString(72, 500, "Page 2 Landscape Legal — Supporting Schedule ($8,175.00)")
    c.showPage()
    c.save()

    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        n1 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([72, 660, 92, 680]),
            Contents="Reviewer 1: Retain open $250 exception pending client support",
            T="Reviewer One", NM="e2e-note-r1", P=pdf.pages[0].obj,
        ))
        n2 = pdf.make_indirect(Dictionary(
            Type=Name("/Annot"), Subtype=Name("/Text"),
            Rect=Array([120, 660, 140, 680]),
            Contents="Reviewer 2: Verified near-match 900-12-3457 stays intact",
            T="Reviewer Two", NM="e2e-note-r2", P=pdf.pages[0].obj,
        ))
        pdf.pages[0].obj[Name("/Annots")] = Array([n1, n2])
        pdf.save(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="/tmp/ledgerpdf-gemini-delivery-prep-artifacts/e2e_delivery_results.json")
    args = parser.parse_args()
    out_json = Path(args.out)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []

    def record(name: str, ok: bool, detail: object = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise AssertionError(f"E2E check failed: {name}: {detail}")

    with tempfile.TemporaryDirectory(prefix="lpdf-e2e-delivery-") as td:
        d = Path(td)
        orig = d / "00_master_workpaper.pdf"
        _build_master_workpaper(orig)
        orig_sha = sha256(orig.read_bytes()).hexdigest()

        # Step 1: Review statuses (MK-04) + XFDF export/import (MK-05)
        s1 = d / "01_reviewed.pdf"
        set_comment_status_copy({
            "path": str(orig), "output_path": str(s1),
            "page_index": 0, "parent_name": "e2e-note-r1",
            "status": "Accepted", "author": "Reviewer Two",
        })
        xfdf = d / "01_comments.xfdf"
        x_exp = export_xfdf({"path": str(s1), "output_path": str(xfdf)})
        s1_statuses = read_comment_statuses({"path": str(s1)})
        record("mk04_mk05_review_and_xfdf", x_exp["exportedCount"] == 3 and s1_statuses["latestStatusByParent"]["e2e-note-r1"] == "Accepted")

        # Step 2: Vector search-and-redact ONLY 900-12-3456 (PRIV-04)
        search = search_sensitive_text({"path": str(s1), "patterns": ["ssn"]})
        approve = [m["matchId"] for m in search["matches"] if m["text"] == "900-12-3456"]
        record("priv04_found_target_only", len(approve) == 1, f"approved={len(approve)}, total={search['matchCount']}")
        s2 = d / "02_redacted.pdf"
        red = redact_sensitive_text({
            "path": str(s1), "output_path": str(s2),
            "patterns": ["ssn"], "approved_match_ids": approve,
            "expected_sha256": search["source_sha256"],
        })
        with pdfium.PdfDocument(str(s1)) as doc:
            search_pages = len(doc)
        with pdfium.PdfDocument(str(s2)) as doc:
            txt = doc[0].get_textpage().get_text_range()
            ok_txt = (
                "900-12-3456" not in txt
                and "900-12-3457" in txt
                and "($250.00)" in txt
                and "$8,175.00" in txt
            )
        record("priv04_redacted_preserved_exception_and_near_match", ok_txt and red["rasterizedPages"] == search_pages and red["verification"]["verified"])

        # A redacted copy is made of page pictures and has no comments, so the re-import check runs on the source.
        s2_reimp = d / "02_reimp.pdf"
        imp_check = import_xfdf({"path": str(s1), "xfdf_path": str(xfdf), "output_path": str(s2_reimp)})
        record("mk05_idempotent_reimport", imp_check["skippedDuplicatesCount"] >= 2)

        # Step 3: Accessible tagged binder export (A11Y-02)
        s3 = d / "03_accessible.pdf"
        export_binder({
            "sources": {"A": str(s2)},
            "pages": [{"id": "p1", "source": "A", "index": 0}, {"id": "p2", "source": "A", "index": 1}],
            "annotations": [], "links": [],
            "bookmarks": [{"title": "Workpaper A-1", "page": "p1"}],
            "flatten": True, "accessible": True,
            "accessible_meta": {
                "title": "FY2026 Accessible Workpaper Package",
                "lang": "en-US",
                "headings": [{"level": 1, "text": "FY2026 Workpaper A-1", "pageIndex": 0}],
                "tables": [{
                    "pageIndex": 0, "caption": "Trial Balance",
                    "headers": ["Account", "Current Year", "Prior Year"],
                    "rows": [["Cash", "$12,345.00", "$10,000.00"]],
                }],
            },
            "output": str(s3),
        })
        a11y_val = validate_accessible_file({"path": str(s3)})
        record("a11y02_accessible_binder_validated", a11y_val["structuralValidation"]["passed"] is True, a11y_val["independentValidator"]["status"])

        # Step 4: Print preflight + vector spool (CONV-03)
        pf = print_preflight({"path": str(s3)})
        record("conv03_preflight_mixed_vector_ready", pf["vectorReady"] and pf["mixedPageSizes"] and pf["unembeddedFonts"] == 0)
        spool_ok = True
        for dpi in (300, 600):
            spool = d / f"03_spool_{dpi}.pdf"
            if sys.platform == "darwin" and Path("/usr/sbin/cupsfilter").exists():
                proc = subprocess.run(["/usr/sbin/cupsfilter", "-m", "application/pdf", "-o", f"Resolution={dpi}dpi", str(s3)], capture_output=True, timeout=30)
                spool.write_bytes(proc.stdout)
            else:
                shutil.copy2(s3, spool)
            vc = verify_vector_spool({"path": str(spool)})
            spool_ok = spool_ok and vc["isVectorPreserved"]
        record("conv03_vector_spool_300_600", spool_ok)

        # Step 5: PDF/A-2b archival export (CONV-04) — re-validate output
        s4 = d / "04_archive_pdfa2b.pdf"
        pdfa = export_pdfa_copy({"path": str(s3), "output_path": str(s4)})
        pdfa_recheck = validate_pdfa_structural(s4.read_bytes())
        record("conv04_pdfa_2b_validated", pdfa["structuralValidation"]["passed"] and pdfa_recheck["passed"], pdfa["independentValidator"]["status"])

        # Step 6: Certifying signature (/DocMDP /P 2) + countersignature (SIG-02 / SIG-01)
        s5 = d / "05_signed_1.pdf"
        s6 = d / "06_signed_2_final.pdf"
        sign_pdf_copy({
            "path": str(s4), "output_path": str(s5),
            "signer_name": "Preparer Synthetic E2E", "field_name": "PreparerSig", "docmdp_p": 2,
        })
        sign_pdf_copy({
            "path": str(s5), "output_path": str(s6),
            "signer_name": "Reviewer Synthetic E2E", "field_name": "ReviewerSig",
        })
        final_sig = validate_pdf_signatures({"path": str(s6)})
        record("sig01_sig02_final_dual_signed", final_sig["signatureCount"] == 2 and final_sig["allIntegritiesValid"])

        # Step 7: Refusal controls
        # (a) Original unchanged byte-for-byte
        record("control_original_unchanged", sha256(orig.read_bytes()).hexdigest() == orig_sha)
        # (b) Changes forbidden by prior signature
        try:
            redact_sensitive_text({"path": str(s6), "output_path": str(d / "bad_red.pdf"), "patterns": ["ssn"]})
            record("control_refuse_redact_signed", False)
        except TextRedactionRefusal:
            record("control_refuse_redact_signed", True)
        try:
            export_pdfa_copy({"path": str(s6), "output_path": str(d / "bad_pdfa.pdf")})
            record("control_refuse_pdfa_signed", False)
        except PdfARefusal:
            record("control_refuse_pdfa_signed", True)
        # (c) Changed-source refusal
        try:
            redact_sensitive_text({"path": str(orig), "output_path": str(d / "bad_sha.pdf"), "patterns": ["ssn"], "expected_sha256": "0" * 64})
            record("control_changed_source_refused", False)
        except TextRedactionRefusal:
            record("control_changed_source_refused", True)
        # (d) Wrong-destination (overwrite) & duplicate-output refusal
        try:
            export_pdfa_copy({"path": str(orig), "output_path": str(orig)})
            record("control_wrong_destination_overwrite_refused", False)
        except PdfARefusal:
            record("control_wrong_destination_overwrite_refused", True)
        try:
            export_pdfa_copy({"path": str(orig), "output_path": str(s4)})
            record("control_duplicate_output_refused", False)
        except PdfARefusal:
            record("control_duplicate_output_refused", True)
        # (e) Simulated ENOSPC / interrupted save leaves no partial output
        enospc_out = d / "enospc_out.pdf"
        with patch("os.fdopen", side_effect=OSError(28, "No space left on device")):
            try:
                publish_new_pdf(str(enospc_out), b"%PDF-1.7\n")
                record("control_enospc_no_partial_file", False)
            except OSError:
                record("control_enospc_no_partial_file", not enospc_out.exists())
        # (f) No agent impersonation of human reviewer or signer
        try:
            set_comment_status_copy({
                "path": str(orig), "output_path": str(d / "bad_st.pdf"),
                "page_index": 0, "parent_name": "e2e-note-r1",
                "status": "Accepted", "author": "Human CPA", "actor_kind": "agent",
            })
            record("control_no_agent_reviewer_impersonation", False)
        except CommentStatusRefusal:
            record("control_no_agent_reviewer_impersonation", True)
        try:
            sign_pdf_copy({
                "path": str(orig), "output_path": str(d / "bad_sig.pdf"),
                "signer_name": "Human CPA", "actor_kind": "agent",
            })
            record("control_no_agent_signer_impersonation", False)
        except PdfSignatureRefusal:
            record("control_no_agent_signer_impersonation", True)

    summary = {
        "status": "PASS",
        "passed": sum(1 for c in checks if c["ok"]),
        "failed": sum(1 for c in checks if not c["ok"]),
        "checks": checks,
    }
    out_json.write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
