"""Independent multi-reader verification oracle for authored/filled PDFs.

Checks saved PDFs using:
1. pypdf (independent AcroForm /Fields, /V, /AP /N literal text, /Annots tab order, /SigFlags)
2. PDFium (pypdfium2 render_and_pixel_diff: independent form init, page geometry, visual pixel diff)
3. Poppler (pdftoppm & pdfinfo info_and_render_smoke: independent C++ rendering & metadata)
4. Apple PDFKit / Quartz (PyObjC independent native annotation count & widget value verification on macOS)
5. Adobe Acrobat status (read-only binary check; NEVER launches GUI or activation)
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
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
    return {"reader": "pypdfium2", "status": "PASS", "check_level": "render_and_pixel_diff", "pages": page_count}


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
    return {"reader": "Poppler", "status": "PASS", "check_level": "info_and_render_smoke", "rendered_pages": len(pngs)}


def _pdfkit_verify(
    pdf_path: Path,
    expected_values: dict,
    option_labels: dict[str, dict[str, str]],
    field_kinds: dict[str, str] | None = None,
) -> dict:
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
    widgets_by_name: dict[str, list[dict]] = {}
    for idx in range(doc.pageCount()):
        page = doc.pageAtIndex_(idx)
        annots = page.annotations() or []
        annot_count += len(annots)
        for a in annots:
            if a.type() == "Widget":
                fn = a.fieldName()
                if fn:
                    key = str(fn)
                    val = a.widgetStringValue()
                    btn_str = a.buttonWidgetStateString()
                    widgets_by_name.setdefault(key, []).append({
                        "wtype": "" if a.widgetFieldType() is None else str(a.widgetFieldType()),
                        "val": "" if val is None else str(val),
                        "btn_state": int(a.buttonWidgetState()),
                        "btn_str": "" if btn_str is None else str(btn_str).lstrip("/"),
                    })
    if annot_count == 0 and expected_values:
        raise OracleFailure("pdfkit_no_annots", "PDFKit saw zero annotations")
    kinds = field_kinds or {}
    for fname, exp in expected_values.items():
        if fname not in widgets_by_name:
            raise OracleFailure("pdfkit_missing_field", f"PDFKit missing field {fname}")
        ws = widgets_by_name[fname]
        fkind = kinds.get(fname) or (ws[0]["wtype"] if ws else "")
        if isinstance(exp, bool):
            want_on = 1 if exp else 0
            want_strs = ("Yes", "/Yes") if exp else ("Off", "/Off", "")
            if not all(w["btn_state"] == want_on and w["val"] in want_strs for w in ws):
                raise OracleFailure("pdfkit_checkbox_mismatch", f"{fname}: PDFKit saw {ws}, expected {exp}")
        elif fkind in ("/Ch", "choice", "dropdown"):
            exp_s = str(exp)
            if exp_s == "":
                if not all(w["val"] == "" for w in ws):
                    raise OracleFailure("pdfkit_choice_mismatch", f"{fname}: PDFKit saw {ws}, expected blank ''")
            else:
                lbl = option_labels.get(fname, {}).get(exp_s, exp_s)
                allowed = {exp_s, lbl}
                if not all(w["val"] != "" and w["val"] in allowed for w in ws):
                    raise OracleFailure("pdfkit_choice_mismatch", f"{fname}: PDFKit saw {ws}, expected one of {sorted(allowed)}")
        elif fkind in ("/Btn", "radio"):
            exp_s = str(exp)
            if exp_s == "":
                if any(w["btn_state"] == 1 for w in ws):
                    raise OracleFailure("pdfkit_radio_mismatch", f"{fname}: PDFKit saw selected kid {ws}, expected Off")
            else:
                lbl = option_labels.get(fname, {}).get(exp_s, exp_s)
                on_kids = [w for w in ws if w["btn_state"] == 1]
                off_kids = [w for w in ws if w["btn_state"] == 0]
                if (
                    len(on_kids) != 1
                    or len(off_kids) != len(ws) - 1
                    or on_kids[0]["btn_str"] != exp_s
                    or any(w["btn_str"] == exp_s for w in off_kids)
                    or not all(w["val"].lstrip("/") in {exp_s, lbl} for w in ws)
                ):
                    raise OracleFailure("pdfkit_radio_mismatch", f"{fname}: PDFKit saw {ws}, expected exact option '{exp_s}'")
        else:
            if not all(w["val"] == str(exp) for w in ws):
                raise OracleFailure("pdfkit_value_mismatch", f"{fname}: PDFKit saw {ws}, expected '{exp}'")
    return {"reader": "Apple PDFKit/Quartz", "status": "PASS", "check_level": "widget_values", "annotations": annot_count}


def _decode_pdf_literal(raw: str, start: int) -> tuple[str, int]:
    j = start + 1
    depth = 1
    buf: list[str] = []
    while j < len(raw):
        ch = raw[j]
        if ch == "\\" and j + 1 < len(raw):
            nxt = raw[j + 1]
            if nxt in ("\r", "\n"):
                j += 3 if nxt == "\r" and j + 2 < len(raw) and raw[j + 2] == "\n" else 2
                continue
            if "0" <= nxt <= "7":
                oct_digits = nxt
                k = j + 2
                while k < len(raw) and k < j + 4 and "0" <= raw[k] <= "7":
                    oct_digits += raw[k]
                    k += 1
                buf.append(chr(int(oct_digits, 8)))
                j = k
                continue
            esc_map = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
            buf.append(esc_map.get(nxt, nxt))
            j += 2
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
            j += 1
            continue
        if ch == ")":
            depth -= 1
            if depth == 0:
                return "".join(buf), j + 1
            buf.append(ch)
            j += 1
            continue
        buf.append(ch)
        j += 1
    return "".join(buf), j


def _decode_pdf_hex(raw: str, start: int) -> tuple[str, int]:
    j = start + 1
    digits: list[str] = []
    while j < len(raw) and raw[j] != ">":
        if not raw[j].isspace():
            digits.append(raw[j])
        j += 1
    if len(digits) % 2 == 1:
        digits.append("0")
    try:
        decoded = bytes.fromhex("".join(digits)).decode("latin1")
    except ValueError:
        decoded = ""
    return decoded, (j + 1 if j < len(raw) else j)


def _extract_ap_text(ap_stream) -> str:
    """Tokenize Tj and [...] TJ text runs supporting nested parens, escaped brackets, octal & <hex> strings."""
    raw = ap_stream.read_bytes().decode("latin1", errors="replace")
    parts: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "(":
            txt, nxt = _decode_pdf_literal(raw, i)
            if raw[nxt:nxt + 12].lstrip().startswith("Tj"):
                parts.append(txt)
            i = nxt
        elif ch == "<" and not raw.startswith("<<", i):
            txt, nxt = _decode_pdf_hex(raw, i)
            if raw[nxt:nxt + 12].lstrip().startswith("Tj"):
                parts.append(txt)
            i = nxt
        elif ch == "[":
            seg: list[str] = []
            k = i + 1
            while k < n and raw[k] != "]":
                if raw[k] == "(":
                    lit, k = _decode_pdf_literal(raw, k)
                    seg.append(lit)
                elif raw[k] == "<" and not raw.startswith("<<", k):
                    hx, k = _decode_pdf_hex(raw, k)
                    seg.append(hx)
                else:
                    k += 1
            if k < n and raw[k] == "]":
                if raw[k + 1:k + 13].lstrip().startswith("TJ"):
                    parts.append("".join(seg))
                i = k + 1
            else:
                i += 1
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

    values_spec = expected.get("values", {})
    option_labels: dict[str, dict[str, str]] = {}
    field_kinds: dict[str, str] = {}

    # 1. Verify expected field values independently via pypdf first
    for name, exp_val in values_spec.items():
        if name not in fields:
            raise OracleFailure("pypdf_missing_field", f"pypdf missing field {name}")
        py_v = fields[name].get("/V")
        if isinstance(exp_val, bool):
            want_py = "/Yes" if exp_val else "/Off"
            if str(py_v) != want_py:
                raise OracleFailure("pypdf_checkbox_mismatch", f"{name}: pypdf got {py_v}, expected {want_py}")
        elif str(fields[name].get("/FT", "")) == "/Btn":
            want_py = f"/{exp_val}" if exp_val else "/Off"
            if str(py_v) != want_py:
                raise OracleFailure("pypdf_radio_mismatch", f"{name}: pypdf got {py_v}, expected {want_py}")
        else:
            if ("" if py_v is None else str(py_v)) != str(exp_val):
                raise OracleFailure("pypdf_value_mismatch", f"{name}: pypdf got '{py_v}', expected '{exp_val}'")

    # 2. Cross-check pikepdf tree, /AP streams, geometry, tab order, signatures, and optional widget rects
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

        if expected.get("tab_order_names_p1"):
            p0_widgets = [a for a in pike.pages[0].obj.get(pikepdf.Name("/Annots"), [])
                          if a.get(pikepdf.Name("/Subtype")) == pikepdf.Name("/Widget")]
            actual_order = [
                str(a.get(pikepdf.Name("/T")) or a.get(pikepdf.Name("/TU")) or a.get(pikepdf.Name("/Parent")).get(pikepdf.Name("/T")))
                for a in p0_widgets
            ]
            if actual_order != expected["tab_order_names_p1"]:
                raise OracleFailure("tab_order_mismatch", f"expected {expected['tab_order_names_p1']}, got {actual_order}")

        for sig_name in expected.get("unsigned_signatures", []):
            sig_obj = next((f for f in acro.Fields if str(f.get(pikepdf.Name("/T"))) == sig_name), None)
            if sig_obj is None:
                raise OracleFailure("missing_signature_field", f"Missing signature field {sig_name}")
            if pikepdf.Name("/V") in sig_obj or pikepdf.Name("/ByteRange") in sig_obj or pikepdf.Name("/SigFlags") in acro:
                raise OracleFailure("false_signature_claim", f"Blank signature field {sig_name} carries signature claim keys")

        pike_by_name = {str(f.get(pikepdf.Name("/T"))): f for f in acro.Fields if pikepdf.Name("/T") in f}
        for name, exp_val in values_spec.items():
            if name not in pike_by_name:
                raise OracleFailure("missing_field", f"Field {name} missing from reopened tree")
            pf = pike_by_name[name]
            ft = pf.get(pikepdf.Name("/FT"))
            if isinstance(exp_val, bool):
                want = pikepdf.Name("/Yes") if exp_val else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("checkbox_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
            elif ft == pikepdf.Name("/Btn"):
                want = pikepdf.Name("/" + exp_val) if exp_val else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("radio_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
                field_kinds[name] = "radio"
                option_labels[name] = {str(k.get(pikepdf.Name("/TU"), "")): str(k.get(pikepdf.Name("/TU"), "")) for k in pf.get(pikepdf.Name("/Kids"), [])}
            elif ft == pikepdf.Name("/Ch"):
                actual_v = str(pf.get(pikepdf.Name("/V"), ""))
                if actual_v != exp_val:
                    raise OracleFailure("dropdown_export_mismatch", f"{name}: expected export '{exp_val}', got '{actual_v}'")
                field_kinds[name] = "choice"
                opt_map = {str(o[0]): str(o[1]) for o in pf.get(pikepdf.Name("/Opt"), []) if len(o) == 2}
                option_labels[name] = opt_map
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

        # Check expected widget count & normalized bounding rects across all widgets if provided
        for name, exp_rects in expected.get("widget_rects", {}).items():
            pf = pike_by_name.get(name)
            if pf is None:
                raise OracleFailure("missing_field", f"Missing field {name} for rect check")
            widgets = list(pf.Kids) if pikepdf.Name("/Kids") in pf else [pf]
            if len(widgets) != len(exp_rects):
                raise OracleFailure("widget_count_mismatch", f"{name}: expected {len(exp_rects)} widgets, got {len(widgets)}")
            for w_idx, (w, er) in enumerate(zip(widgets, exp_rects)):
                actual_r = [float(x) for x in w.Rect]
                if any(abs(a - b) > 1.0 for a, b in zip(actual_r, er)):
                    raise OracleFailure("widget_rect_mismatch", f"{name}[{w_idx}]: expected {er}, got {actual_r}")

    pdfium_res = _pdfium_verify(pdf_path, source_path, expected)
    poppler_res = _poppler_verify(pdf_path)
    pdfkit_res = _pdfkit_verify(pdf_path, values_spec, option_labels, field_kinds)
    acrobat_res = _check_adobe_acrobat_status()

    return {
        "sha256": sha256(pdf_path.read_bytes()).hexdigest(),
        "readers": {
            "pypdf": {"reader": "pypdf", "status": "PASS", "check_level": "structure_and_values", "field_count": len(fields)},
            "pypdfium2": pdfium_res,
            "poppler": poppler_res,
            "pdfkit": pdfkit_res,
            "acrobat": acrobat_res,
        },
    }
