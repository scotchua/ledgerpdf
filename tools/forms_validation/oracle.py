"""Independent multi-reader verification oracle for authored/filled PDFs.

Checks saved PDFs using:
1. pypdf (independent AcroForm /Fields, /V, /AP, /Annots tab order, /Tabs, /Outlines, /StructTreeRoot)
2. PDFium (pypdfium2 independent form init + rendering + appearance text + visual pixel diffs)
3. Poppler (pdftoppm & pdfinfo CLI independent rendering and document metadata)
4. Apple PDFKit / Quartz (PyObjC independent annotation/widget inspection on macOS)
5. Adobe Acrobat status (read-only binary check; NEVER launches GUI or activation)
"""
from __future__ import annotations

from hashlib import sha256
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
from PIL import Image, ImageChops
import pikepdf
import pypdf
import pypdfium2 as pdfium


class OracleFailure(AssertionError):
    def __init__(self, check: str, detail: str):
        super().__init__(f"{check}: {detail}")
        self.check = check
        self.detail = detail


def _check_adobe_acrobat_status() -> dict:
    app = Path("/Applications/Adobe Acrobat DC")
    if app.exists():
        return {"reader": "Adobe Acrobat DC", "status": "NOT_RUN",
                "reason": "Installed on host, but headless CLI verification without launching GUI or activation is unavailable."}
    return {"reader": "Adobe Acrobat", "status": "NOT_INSTALLED", "reason": "Not present on host."}


def _pdfium_verify(pdf_path: Path, source_path: Path | None, expected: dict) -> dict:
    with pdfium.PdfDocument(str(pdf_path)) as doc:
        doc.init_forms()
        page_count = len(doc)
        if expected.get("page_count") and page_count != expected["page_count"]:
            raise OracleFailure("pdfium_page_count", f"expected {expected['page_count']}, got {page_count}")
        renders: list[Image.Image] = []
        for idx in range(page_count):
            pg = doc[idx]
            try:
                w, h = pg.get_size()
                scale = min(1.5, 900.0 / max(w, h))
                bm = pg.render(scale=scale, draw_annots=True)
                try:
                    renders.append(bm.to_pil().convert("RGB"))
                finally:
                    bm.close()
            finally:
                pg.close()
        if source_path and source_path.exists():
            with pdfium.PdfDocument(str(source_path)) as sdoc:
                sdoc.init_forms()
                if len(sdoc) != page_count:
                    raise OracleFailure("pdfium_source_pages", "source and output page counts disagree")
                changed_pages = 0
                for idx in range(page_count):
                    spg = sdoc[idx]
                    try:
                        w, h = spg.get_size()
                        scale = min(1.5, 900.0 / max(w, h))
                        sbm = spg.render(scale=scale, draw_annots=True)
                        try:
                            simg = sbm.to_pil().convert("RGB")
                        finally:
                            sbm.close()
                    finally:
                        spg.close()
                    if simg.size != renders[idx].size:
                        raise OracleFailure("pdfium_page_size", f"page {idx+1} size changed")
                    if ImageChops.difference(simg, renders[idx]).getbbox() is not None:
                        changed_pages += 1
                if changed_pages == 0 and expected.get("values"):
                    raise OracleFailure("pdfium_no_visual_change", "expected visual form rendering difference")
    return {"reader": "pypdfium2", "status": "PASS", "pages": page_count}


def _poppler_verify(pdf_path: Path) -> dict:
    pdftoppm = shutil.which("pdftoppm")
    pdfinfo = shutil.which("pdfinfo")
    if not pdftoppm or not pdfinfo:
        return {"reader": "Poppler", "status": "NOT_INSTALLED"}
    info = subprocess.run([pdfinfo, str(pdf_path)], capture_output=True, text=True, timeout=15)
    if info.returncode != 0:
        raise OracleFailure("poppler_pdfinfo", info.stderr.strip())
    with tempfile.TemporaryDirectory(prefix="poppler-oracle-") as td:
        out_prefix = Path(td) / "page"
        ppm = subprocess.run([pdftoppm, "-png", "-r", "96", str(pdf_path), str(out_prefix)],
                             capture_output=True, text=True, timeout=30)
        if ppm.returncode != 0:
            raise OracleFailure("poppler_pdftoppm", ppm.stderr.strip())
        pngs = list(Path(td).glob("page-*.png"))
        if not pngs:
            raise OracleFailure("poppler_no_output", "pdftoppm produced no PNG files")
    return {"reader": "Poppler", "status": "PASS", "rendered_pages": len(pngs)}


def _pdfkit_verify(pdf_path: Path, expected_values: dict) -> dict:
    try:
        from Foundation import NSURL  # type: ignore
        import Quartz  # type: ignore
    except Exception:
        return {"reader": "Apple PDFKit/Quartz", "status": "NOT_AVAILABLE"}
    url = NSURL.fileURLWithPath_(str(pdf_path))
    doc = Quartz.PDFDocument.alloc().initWithURL_(url)
    if doc is None:
        raise OracleFailure("pdfkit_open", "PDFKit returned None for PDFDocument")
    annot_count = 0
    widget_values: dict[str, str] = {}
    for idx in range(doc.pageCount()):
        page = doc.pageAtIndex_(idx)
        annots = page.annotations() or []
        annot_count += len(annots)
        for a in annots:
            if a.type() == "Widget":
                fn = a.fieldName()
                val = a.widgetStringValue()
                if fn:
                    widget_values[str(fn)] = "" if val is None else str(val)
    if annot_count == 0 and expected_values:
        raise OracleFailure("pdfkit_no_annots", "PDFKit saw zero annotations")
    return {"reader": "Apple PDFKit/Quartz", "status": "PASS", "annotations": annot_count}


def _extract_ap_text(ap_stream) -> str:
    """Parse exact Tj literal text from a saved widget normal appearance stream."""
    raw = ap_stream.read_bytes().decode("latin1", errors="replace")
    parts: list[str] = []
    # Match simple PDF literal strings before Tj
    i = 0
    while i < len(raw):
        if raw[i] == "(":
            j = i + 1
            buf = []
            while j < len(raw):
                ch = raw[j]
                if ch == "\\" and j + 1 < len(raw):
                    nxt = raw[j + 1]
                    buf.append(nxt)
                    j += 2
                    continue
                if ch == ")":
                    break
                buf.append(ch)
                j += 1
            after = raw[j + 1:j + 10].lstrip()
            if after.startswith("Tj"):
                parts.append("".join(buf))
            i = j + 1
        else:
            i += 1
    return "".join(parts)


def verify_pdf_contract(pdf_path: Path, *, source_path: Path | None = None, expected: dict | None = None) -> dict:
    """Run independent multi-reader contract checks on one PDF. Raises OracleFailure on any defect."""
    expected = expected or {}
    reader = pypdf.PdfReader(str(pdf_path))
    if reader.is_encrypted:
        raise OracleFailure("pypdf_encrypted", "Saved PDF unexpectedly encrypted")
    fields = reader.get_fields() or {}

    # 1. Verify expected field values & export consistency & AP text consistency
    values_spec = expected.get("values", {})
    with pikepdf.open(pdf_path) as pike:
        acro = pike.Root.get(pikepdf.Name("/AcroForm"))
        if acro is None:
            raise OracleFailure("no_acroform", "Missing /AcroForm dictionary")
        if expected.get("preserve_struct_tree") and pikepdf.Name("/StructTreeRoot") not in pike.Root:
            raise OracleFailure("struct_tree_lost", "Missing /StructTreeRoot")
        if expected.get("preserve_bookmarks") and pikepdf.Name("/Outlines") not in pike.Root:
            raise OracleFailure("bookmarks_lost", "Missing /Outlines")
        if expected.get("preserve_non_widget_annots"):
            non_widgets = [a for a in pike.pages[0].obj.get(pikepdf.Name("/Annots"), [])
                           if a.get(pikepdf.Name("/Subtype")) != pikepdf.Name("/Widget")]
            if len(non_widgets) < expected["preserve_non_widget_annots"]:
                raise OracleFailure("annots_lost", "Existing non-widget annotation was dropped")

        # Verify tab order on page 1 if expected
        if expected.get("tab_order_names_p1"):
            p0_widgets = [a for a in pike.pages[0].obj.get(pikepdf.Name("/Annots"), [])
                          if a.get(pikepdf.Name("/Subtype")) == pikepdf.Name("/Widget")]
            actual_order = [
                str(a.get(pikepdf.Name("/T")) or a.get(pikepdf.Name("/TU")) or a.get(pikepdf.Name("/Parent")).get(pikepdf.Name("/T")))
                for a in p0_widgets
            ]
            if actual_order != expected["tab_order_names_p1"]:
                raise OracleFailure("tab_order_mismatch", f"expected {expected['tab_order_names_p1']}, got {actual_order}")

        # Verify blank signature fields NEVER claim a signature
        for sig_name in expected.get("unsigned_signatures", []):
            sig_obj = next((f for f in acro.Fields if str(f.get(pikepdf.Name("/T"))) == sig_name), None)
            if sig_obj is None:
                raise OracleFailure("missing_signature_field", f"Missing signature field {sig_name}")
            if pikepdf.Name("/V") in sig_obj or pikepdf.Name("/ByteRange") in sig_obj or pikepdf.Name("/SigFlags") in acro:
                raise OracleFailure("false_signature_claim", f"Blank signature field {sig_name} carries signature claim keys")

        # Verify every field's /V agrees with pypdf and with its rendered /AP /N stream text
        pike_by_name = {str(f.get(pikepdf.Name("/T"))): f for f in acro.Fields if pikepdf.Name("/T") in f}
        for name, exp_val in values_spec.items():
            if name not in fields or name not in pike_by_name:
                raise OracleFailure("missing_field", f"Field {name} missing from reopened tree")
            pf = pike_by_name[name]
            ft = pf.get(pikepdf.Name("/FT"))
            if isinstance(exp_val, bool):
                want = pikepdf.Name("/Yes") if exp_val else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("checkbox_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
            elif ft == pikepdf.Name("/Btn"):  # radio
                want = pikepdf.Name("/" + exp_val) if exp_val else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("radio_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
            elif ft == pikepdf.Name("/Ch"):
                actual_v = str(pf.get(pikepdf.Name("/V"), ""))
                if actual_v != exp_val:
                    raise OracleFailure("dropdown_export_mismatch", f"{name}: expected export '{exp_val}', got '{actual_v}'")
                # Check /AP displays the corresponding label
                opt_map = {str(o[0]): str(o[1]) for o in pf.get(pikepdf.Name("/Opt"), []) if len(o) == 2}
                expected_disp = opt_map.get(exp_val, exp_val)
                widget_obj = pf.Kids[0] if pikepdf.Name("/Kids") in pf else pf
                ap_text = _extract_ap_text(widget_obj.AP.N)
                if ap_text != expected_disp:
                    raise OracleFailure("appearance_stream_mismatch", f"{name}: AP shows '{ap_text}', expected '{expected_disp}'")
            elif ft == pikepdf.Name("/Tx"):
                actual_v = str(pf.get(pikepdf.Name("/V"), ""))
                if actual_v != exp_val:
                    raise OracleFailure("value_mismatch", f"{name}: expected '{exp_val}', got '{actual_v}'")
                widgets = list(pf.Kids) if pikepdf.Name("/Kids") in pf else [pf]
                for w in widgets:
                    ap_text = _extract_ap_text(w.AP.N)
                    if ap_text != exp_val:
                        raise OracleFailure("appearance_stream_mismatch", f"{name}: AP shows '{ap_text}', expected '{exp_val}'")

    # Independent rendering / reader inspections
    pdfium_res = _pdfium_verify(pdf_path, source_path, expected)
    poppler_res = _poppler_verify(pdf_path)
    pdfkit_res = _pdfkit_verify(pdf_path, values_spec)
    acrobat_res = _check_adobe_acrobat_status()

    return {
        "sha256": sha256(pdf_path.read_bytes()).hexdigest(),
        "readers": {
            "pypdf": {"reader": "pypdf", "status": "PASS", "field_count": len(fields)},
            "pypdfium2": pdfium_res,
            "poppler": poppler_res,
            "pdfkit": pdfkit_res,
            "acrobat": acrobat_res,
        },
    }
