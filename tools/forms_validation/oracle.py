"""Independent multi-reader verification oracle for authored/filled PDFs.

Checks saved PDFs using:
1. pypdf (independent AcroForm /Fields, /V, /AP /N literal text, /Annots tab order, /SigFlags)
2. PDFium (pypdfium2 render_and_pixel_diff: independent form init, page geometry, visual pixel diff)
3. Poppler (pdftoppm & pdfinfo info_and_render_smoke: independent C++ rendering & metadata)
4. Apple PDFKit / Quartz (PyObjC independent native annotation count & widget value verification on macOS)
5. Adobe Acrobat status (read-only binary check; NEVER launches GUI or activation)
"""
from __future__ import annotations

from decimal import Decimal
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
    checkbox_on_states: dict[str, str] | None = None,
) -> dict:
    """PDFKit widget readback. Checkbox on-states come from the saved /AP /N names (never a
    hardcoded "Yes"); radio selections are matched by export value only, never by description."""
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
    on_states = checkbox_on_states or {}
    for fname, exp in expected_values.items():
        if fname not in widgets_by_name:
            raise OracleFailure("pdfkit_missing_field", f"PDFKit missing field {fname}")
        ws = widgets_by_name[fname]
        fkind = kinds.get(fname) or (ws[0]["wtype"] if ws else "")
        if isinstance(exp, bool):
            if exp:
                on = on_states.get(fname)
                if not on:
                    raise OracleFailure("pdfkit_checkbox_on_state_unknown",
                                        f"{fname}: no saved on-state name was supplied for this checkbox")
                if not all(w["btn_state"] == 1 and w["btn_str"] == on and w["val"] in (on, "/" + on) for w in ws):
                    raise OracleFailure("pdfkit_checkbox_mismatch", f"{fname}: PDFKit saw {ws}, expected on-state '{on}'")
            elif not all(w["btn_state"] == 0 and w["val"] in ("Off", "/Off", "") for w in ws):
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
                # Export value only: a description/label never satisfies a radio expectation.
                on_kids = [w for w in ws if w["btn_state"] == 1]
                off_kids = [w for w in ws if w["btn_state"] == 0]
                if (
                    len(on_kids) != 1
                    or len(off_kids) != len(ws) - 1
                    or on_kids[0]["btn_str"] != exp_s
                    or any(w["btn_str"] == exp_s for w in off_kids)
                    or not all(w["val"].lstrip("/") == exp_s for w in ws)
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


def _btn_widget_states(pf) -> list[tuple[object, str | None]]:
    """Each widget of a button field with its single non-Off /AP /N state name (the export
    value, without the slash), or None when that widget does not carry exactly one."""
    widgets = list(pf.Kids) if pikepdf.Name("/Kids") in pf else [pf]
    out: list[tuple[object, str | None]] = []
    for w in widgets:
        ap = w.get(pikepdf.Name("/AP"))
        normal = ap.get(pikepdf.Name("/N")) if isinstance(ap, pikepdf.Dictionary) else None
        ons = [str(k) for k in normal.keys() if str(k) != "/Off"] if isinstance(normal, pikepdf.Dictionary) else []
        out.append((w, ons[0][1:] if len(ons) == 1 else None))
    return out


def _checkbox_on_state(pf) -> str | None:
    """The one on-state name shared by every widget of a checkbox, read from the saved file."""
    states = {on for _, on in _btn_widget_states(pf)}
    if len(states) != 1 or None in states:
        return None
    return next(iter(states))


def _plain_number(shown: str) -> str:
    """Independent of the app: the plain number a formatted amount or percent must be saved as."""
    text = shown.strip()
    if not text:
        return ""
    negative = text.startswith(("-", "("))
    percent = text.endswith("%")
    number = Decimal(re.sub(r"[^0-9.]", "", text))
    if percent:
        number /= 100
    out = format(number.normalize(), "f")
    return f"-{out}" if negative and number else out


def _stored_text(pf, shown: str) -> str:
    """A box with Acrobat's number or percent format must hold a plain number in /V (FORM-05)."""
    actions = pf.get(pikepdf.Name("/AA"))
    script = actions.get(pikepdf.Name("/F")) if isinstance(actions, pikepdf.Dictionary) else None
    code = str(script.get(pikepdf.Name("/JS"), "")) if isinstance(script, pikepdf.Dictionary) else ""
    return _plain_number(shown) if code.startswith(("AFNumber_Format(", "AFPercent_Format(")) else shown


def _inherited(page_obj, key: str):
    node = page_obj
    for _ in range(64):
        if node is None:
            return None
        val = node.get(pikepdf.Name(key))
        if val is not None:
            return val
        node = node.get(pikepdf.Name("/Parent"))
    return None


def _page_display_geometry(page_obj) -> tuple[tuple[float, float, float, float], int]:
    """(CropBox in user space, clockwise /Rotate) as viewers display the page."""
    media = _inherited(page_obj, "/MediaBox")
    if media is None:
        raise OracleFailure("page_geometry_mismatch", "page has no MediaBox")
    crop = _inherited(page_obj, "/CropBox")
    box = [float(v) for v in (crop if crop is not None else media)]
    rotate = int(_inherited(page_obj, "/Rotate") or 0) % 360
    if rotate not in (0, 90, 180, 270):
        raise OracleFailure("page_geometry_mismatch", f"unsupported /Rotate {rotate}")
    return (min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3])), rotate


def _display_size(geom: tuple[tuple[float, float, float, float], int]) -> tuple[float, float]:
    (cx0, cy0, cx1, cy1), rotate = geom
    w, h = cx1 - cx0, cy1 - cy0
    return (h, w) if rotate in (90, 270) else (w, h)


def _display_rect(geom: tuple[tuple[float, float, float, float], int], rect: list[float]) -> list[float]:
    """Normalized top-left [left, top, width, height] of a user-space /Rect on the displayed page.
    Independent restatement of PDF display rules: CropBox origin, /Rotate clockwise."""
    (cx0, cy0, cx1, cy1), rotate = geom
    dw, dh = _display_size(geom)
    pts = []
    for ux in (rect[0], rect[2]):
        for uy in (rect[1], rect[3]):
            if rotate == 0:
                dx, dy = ux - cx0, cy1 - uy
            elif rotate == 90:
                dx, dy = uy - cy0, ux - cx0
            elif rotate == 180:
                dx, dy = cx1 - ux, uy - cy0
            else:
                dx, dy = cy1 - uy, cx1 - ux
            pts.append((dx / dw, dy / dh))
    left, top = min(p[0] for p in pts), min(p[1] for p in pts)
    return [left, top, max(p[0] for p in pts) - left, max(p[1] for p in pts) - top]


def verify_pdf_contract(pdf_path: Path, *, source_path: Path | None = None, expected: dict | None = None) -> dict:
    """Run independent multi-reader contract checks on one PDF. Raises OracleFailure on any defect.

    Optional geometry expectations:
    - ``page_geometry``: one ``{"rotate": int, "display_size": [w, h]}`` per page.
    - ``widget_display_rects``: ``{name: [[left, top, width, height], ...]}`` in widget order, or for a
      radio group ``{name: {export_value: [left, top, width, height]}}``; normalized on the displayed page.
    """
    expected = expected or {}
    reader = pypdf.PdfReader(str(pdf_path))
    if reader.is_encrypted:
        raise OracleFailure("pypdf_encrypted", "Saved PDF unexpectedly encrypted")
    fields = reader.get_fields() or {}

    values_spec = expected.get("values", {})
    option_labels: dict[str, dict[str, str]] = {}
    field_kinds: dict[str, str] = {}

    # 0. Checkbox on-state names come from each saved checkbox's own /AP /N, never a hardcoded "Yes"
    checkbox_on_states: dict[str, str] = {}
    bool_names = [n for n, v in values_spec.items() if isinstance(v, bool)]
    if bool_names:
        with pikepdf.open(pdf_path) as pre:
            pre_acro = pre.Root.get(pikepdf.Name("/AcroForm"))
            pre_fields = pre_acro.get(pikepdf.Name("/Fields"), []) if pre_acro is not None else []
            pre_by_name = {str(f.get(pikepdf.Name("/T"))): f for f in pre_fields if pikepdf.Name("/T") in f}
            for n in bool_names:
                on = _checkbox_on_state(pre_by_name[n]) if n in pre_by_name else None
                if on:
                    checkbox_on_states[n] = on

    with pikepdf.open(pdf_path) as pre:
        pre_acro = pre.Root.get(pikepdf.Name("/AcroForm"))
        pre_fields = pre_acro.get(pikepdf.Name("/Fields"), []) if pre_acro is not None else []
        stored_spec = {
            n: _stored_text(f, str(values_spec[n]))
            for f in pre_fields for n in [str(f.get(pikepdf.Name("/T"), ""))]
            if isinstance(values_spec.get(n), str) and f.get(pikepdf.Name("/FT")) == pikepdf.Name("/Tx")
        }

    # 1. Verify expected field values independently via pypdf first
    for name, exp_val in values_spec.items():
        if name not in fields:
            raise OracleFailure("pypdf_missing_field", f"pypdf missing field {name}")
        py_v = fields[name].get("/V")
        if isinstance(exp_val, bool):
            on = checkbox_on_states.get(name)
            if exp_val and not on:
                raise OracleFailure("checkbox_on_state_ambiguous",
                                    f"{name}: expected exactly one shared non-Off /AP /N state")
            want_py = f"/{on}" if exp_val else "/Off"
            if str(py_v) != want_py:
                raise OracleFailure("pypdf_checkbox_mismatch", f"{name}: pypdf got {py_v}, expected {want_py}")
        elif str(fields[name].get("/FT", "")) == "/Btn":
            want_py = f"/{exp_val}" if exp_val else "/Off"
            if str(py_v) != want_py:
                raise OracleFailure("pypdf_radio_mismatch", f"{name}: pypdf got {py_v}, expected {want_py}")
        else:
            want_v = stored_spec.get(name, str(exp_val))
            if ("" if py_v is None else str(py_v)) != want_v:
                raise OracleFailure("pypdf_value_mismatch", f"{name}: pypdf got '{py_v}', expected '{want_v}'")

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
                on = checkbox_on_states.get(name)
                want = pikepdf.Name("/" + on) if exp_val and on else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("checkbox_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
                for w_idx, (w, _) in enumerate(_btn_widget_states(pf)):
                    if w.get(pikepdf.Name("/AS")) != want:
                        raise OracleFailure("checkbox_appearance_state_mismatch",
                                            f"{name}[{w_idx}]: /AS {w.get(pikepdf.Name('/AS'))}, expected {want}")
            elif ft == pikepdf.Name("/Btn"):
                want = pikepdf.Name("/" + exp_val) if exp_val else pikepdf.Name("/Off")
                if pf.get(pikepdf.Name("/V")) != want:
                    raise OracleFailure("radio_value_mismatch", f"{name}: expected {want}, got {pf.get(pikepdf.Name('/V'))}")
                # The specific option is identified by its export value (on-state name), never its description.
                states = _btn_widget_states(pf)
                if any(on is None for _, on in states):
                    raise OracleFailure("radio_option_mismatch", f"{name}: every option needs exactly one export on-state")
                matching = [w for w, on in states if on == exp_val]
                if exp_val and len(matching) != 1:
                    raise OracleFailure("radio_option_mismatch",
                                        f"{name}: export value '{exp_val}' matches {len(matching)} options")
                for w, on in states:
                    want_as = pikepdf.Name("/" + on) if exp_val and on == exp_val else pikepdf.Name("/Off")
                    if w.get(pikepdf.Name("/AS")) != want_as:
                        raise OracleFailure("radio_option_mismatch",
                                            f"{name}: option '{on}' /AS {w.get(pikepdf.Name('/AS'))}, expected {want_as}")
                field_kinds[name] = "radio"
                option_labels[name] = {str(on): str(w.get(pikepdf.Name("/TU"), "")) for w, on in states}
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
                if actual_v != stored_spec.get(name, exp_val):
                    raise OracleFailure("value_mismatch", f"{name}: expected '{stored_spec.get(name, exp_val)}', got '{actual_v}'")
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

        # Displayed page geometry: raw /Rect values survive a later /Rotate or CropBox change, so the
        # rotation and display size are checked directly.
        exp_geom = expected.get("page_geometry")
        if exp_geom is not None:
            if len(exp_geom) != len(pike.pages):
                raise OracleFailure("page_geometry_mismatch", f"expected {len(exp_geom)} pages, got {len(pike.pages)}")
            for p_idx, (page, eg) in enumerate(zip(pike.pages, exp_geom)):
                geom = _page_display_geometry(page.obj)
                disp = _display_size(geom)
                if geom[1] != int(eg["rotate"]) % 360 or any(abs(a - float(b)) > 0.5 for a, b in zip(disp, eg["display_size"])):
                    raise OracleFailure("page_geometry_mismatch",
                                        f"page {p_idx + 1}: expected rotate {eg['rotate']} display {eg['display_size']}, "
                                        f"got rotate {geom[1]} display {[round(v, 2) for v in disp]}")

        # Widget positions as displayed (normalized, top-left), keyed by export value for radio options.
        exp_display = expected.get("widget_display_rects", {})
        if exp_display:
            tol = float(expected.get("display_rect_tolerance", 0.003))
            annot_page: dict[tuple[int, int], int] = {}
            for p_idx, page in enumerate(pike.pages):
                for a in page.obj.get(pikepdf.Name("/Annots"), []):
                    key = tuple(a.objgen)
                    if key[0] > 0:
                        annot_page[key] = p_idx
            for name, exp_pos in exp_display.items():
                pf = pike_by_name.get(name)
                if pf is None:
                    raise OracleFailure("missing_field", f"Missing field {name} for display position check")
                if isinstance(exp_pos, dict):
                    by_export: dict[str, object] = {}
                    for w, on in _btn_widget_states(pf):
                        if on is None or on in by_export:
                            raise OracleFailure("widget_display_rect_mismatch", f"{name}: options need unique export on-states")
                        by_export[on] = w
                    if set(by_export) != set(exp_pos):
                        raise OracleFailure("widget_display_rect_mismatch",
                                            f"{name}: expected options {sorted(exp_pos)}, got {sorted(by_export)}")
                    pairs = [(f"{name}[{k}]", by_export[k], exp_pos[k]) for k in sorted(exp_pos)]
                else:
                    widgets = list(pf.Kids) if pikepdf.Name("/Kids") in pf else [pf]
                    if len(widgets) != len(exp_pos):
                        raise OracleFailure("widget_count_mismatch", f"{name}: expected {len(exp_pos)} widgets, got {len(widgets)}")
                    pairs = [(f"{name}[{i}]", w, er) for i, (w, er) in enumerate(zip(widgets, exp_pos))]
                for label, w, er in pairs:
                    key = tuple(w.objgen)
                    if key not in annot_page:
                        raise OracleFailure("widget_display_rect_mismatch", f"{label}: widget is not on any page")
                    geom = _page_display_geometry(pike.pages[annot_page[key]].obj)
                    got = _display_rect(geom, [float(v) for v in w.Rect])
                    if any(abs(a - float(b)) > tol for a, b in zip(got, er)):
                        raise OracleFailure("widget_display_rect_mismatch",
                                            f"{label}: expected {list(er)}, got {[round(v, 4) for v in got]}")

    pdfium_res = _pdfium_verify(pdf_path, source_path, expected)
    poppler_res = _poppler_verify(pdf_path)
    pdfkit_res = _pdfkit_verify(pdf_path, {**values_spec, **stored_spec}, option_labels, field_kinds, checkbox_on_states)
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
