"""Page-level PDF print preflight and vector-preservation verification.

Read-only inspection of:
- Fonts: embedded vs unembedded, subset tags, ToUnicode mappings, Standard-14
  substitution risks, Type 3 fonts.
- Color spaces: DeviceRGB, DeviceCMYK, DeviceGray, ICCBased, Separation/DeviceN,
  Indexed, Pattern, transparency groups, and OutputIntents.
- Page geometry: MediaBox, CropBox, TrimBox, BleedBox, ArtBox, inherited /Rotate,
  /UserUnit, clipping risks (box outside MediaBox or content outside CropBox),
  and mixed page sizes across the document.
- Vector preservation check: classifies every page of a captured print spool PDF
  from rendered evidence (see `classify_pages`), not from operator presence.
  Operators such as Tj or re only show that content was written, not that it
  paints anything (invisible OCR text, clip-only paths, zero-alpha fills).
"""

from __future__ import annotations

from ctypes import byref, c_int, c_void_p, cast
from hashlib import sha256
from io import BytesIO
import math
import re
import time
from typing import Any

import pikepdf
from pikepdf import Array, Dictionary, Name, Stream

from .pdf_snapshot import read_pdf_snapshot

MAX_PAGES = 2_000
MAX_FINDINGS = 500
STANDARD_14 = frozenset({
    "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
    "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
    "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique",
    "Symbol", "ZapfDingbats",
})
SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
SIZE_TOLERANCE_PT = 0.5

# Content classification bounds. Anything beyond a bound is reported as unknown
# (never as vector), so a hostile or huge file cannot make the check pass.
MAX_CLASSIFY_PAGES = 500
MAX_FORM_DEPTH = 8
MAX_PAGE_OBJECTS = 20_000
MAX_TOTAL_OBJECTS = 200_000
MAX_PAGE_ANNOTATIONS = 5_000
MAX_PAGE_PIXELS = 1_100_000
MAX_TOTAL_RENDER_PIXELS = 600_000_000
MAX_CLASSIFY_SECONDS = 120.0
RENDER_DPI_SCALE = 96 / 72
RENDER_MAX_SIDE_PX = 1024
# Smallest per-channel change, out of 255, that counts as ink. Both renders come
# from the same engine, so unchanged pixels match exactly; this only ignores
# differences nobody could see.
MIN_INK_DELTA = 8
_WHITE = (255, 255, 255, 255)
_BLACK = (0, 0, 0, 255)

CLASS_VECTOR = "vector"
CLASS_RASTER = "raster"
CLASS_HYBRID = "hybrid"
CLASS_UNKNOWN = "unknown"

CLASSIFICATION_LIMITATIONS = [
    "Each page is rendered in memory at no more than 96/72 scale and 1024 pixels on its longest side, "
    "and compared with the same page with its text, path and shading objects switched off, then with its "
    "images switched off. Vector art too thin or too faint to change that render is reported as unknown.",
    "Vector paint that matches the paper color is not counted as vector. An image that paints only the "
    "paper color is still reported as an image.",
    "Annotations and form-field appearances are not classified, and the renders above leave them out. A page "
    "with a printable annotation or form field that could paint (it prints, is not hidden, and is not a link "
    "without a visible border) is reported as unknown with the reason, never as vector, scanned or hybrid. "
    "Hidden annotations, annotations without the Print flag, popups and ordinary invisible links are ignored.",
    "Image resolution and the resolution of any output device are not measured.",
    "A page beyond the page, object, nesting, pixel or time limits is reported as unknown.",
]


class PreflightRefusal(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(f"PREFLIGHT_{code}: {message}")


def _inherited(node: Any, key: str) -> Any:
    current = node
    seen: set[tuple[int, int]] = set()
    while isinstance(current, Dictionary):
        if current.objgen != (0, 0):
            if current.objgen in seen:
                return None
            seen.add(current.objgen)
        if key in current:
            return current[key]
        current = current.get("/Parent")
    return None


def _box(obj: Any) -> list[float] | None:
    if not isinstance(obj, Array) or len(obj) != 4:
        return None
    values: list[float] = []
    for item in obj:
        if isinstance(item, bool):
            return None
        try:
            v = float(item)
        except (TypeError, ValueError, ArithmeticError):
            return None
        if not math.isfinite(v) or abs(v) > 100_000:
            return None
        values.append(round(v, 3))
    x0, y0, x1, y1 = values
    if x1 < x0:
        x0, x1 = x1, x0
    if y1 < y0:
        y0, y1 = y1, y0
    return [x0, y0, x1, y1]


def _color_space_name(cs: Any) -> str:
    if isinstance(cs, Name):
        return str(cs).lstrip("/")
    if isinstance(cs, Array) and len(cs) >= 1 and isinstance(cs[0], Name):
        head = str(cs[0]).lstrip("/")
        if head == "ICCBased" and len(cs) >= 2 and isinstance(cs[1], Stream):
            n = cs[1].get("/N")
            alt = cs[1].get("/Alternate")
            return f"ICCBased(N={n},alt={str(alt).lstrip('/') if alt else 'none'})"
        if head in ("Separation", "DeviceN") and len(cs) >= 2:
            return f"{head}({cs[1]})"
        return head
    return "Unknown"


def _inspect_font(name: str, font: Any) -> dict[str, Any]:
    if not isinstance(font, Dictionary):
        return {
            "resource": name,
            "baseFont": "unknown",
            "subtype": "unknown",
            "embedded": False,
            "subset": False,
            "hasToUnicode": False,
            "substitutionRisk": "high",
            "reason": "Font resource is not a dictionary.",
        }
    subtype = str(font.get("/Subtype", "")).lstrip("/")
    base_font = str(font.get("/BaseFont", "")).lstrip("/") or "unnamed"
    subset = bool(SUBSET_PREFIX.match(base_font))
    has_to_unicode = "/ToUnicode" in font and isinstance(font.get("/ToUnicode"), Stream)
    embedded = False
    descriptor = font.get("/FontDescriptor")
    if subtype == "Type0":
        descendants = font.get("/DescendantFonts")
        if isinstance(descendants, Array) and len(descendants) >= 1 and isinstance(descendants[0], Dictionary):
            desc = descendants[0].get("/FontDescriptor")
            if isinstance(desc, Dictionary):
                descriptor = desc
    if isinstance(descriptor, Dictionary):
        embedded = any(
            k in descriptor and isinstance(descriptor.get(k), Stream)
            for k in ("/FontFile", "/FontFile2", "/FontFile3")
        )
    if subtype == "Type3":
        return {
            "resource": name,
            "baseFont": base_font,
            "subtype": subtype,
            "embedded": True,
            "subset": False,
            "hasToUnicode": has_to_unicode,
            "substitutionRisk": "none" if has_to_unicode else "medium",
            "reason": "Type 3 vector/custom glyph font." if has_to_unicode else "Type 3 font lacks ToUnicode mapping.",
        }
    if embedded:
        risk = "none" if (has_to_unicode or subtype in ("TrueType", "Type1", "MMType1")) else "low"
        reason = "Embedded font stream present."
        if subset and not has_to_unicode:
            risk = "medium"
            reason = "Embedded subset font lacks ToUnicode mapping (extraction risk)."
    elif base_font in STANDARD_14:
        risk = "medium"
        reason = f"Unembedded Standard-14 font ({base_font}); viewers may substitute metrics."
    else:
        risk = "high"
        reason = f"Unembedded non-standard font ({base_font}); high substitution risk."
    return {
        "resource": name,
        "baseFont": base_font,
        "subtype": subtype or "unknown",
        "embedded": embedded,
        "subset": subset,
        "hasToUnicode": has_to_unicode,
        "substitutionRisk": risk,
        "reason": reason,
    }


def _collect_resources(res: Any, depth: int = 0, seen: set[tuple[int, int]] | None = None) -> tuple[dict[str, Any], set[str], list[dict[str, Any]], bool]:
    """Walk Resources including nested Form XObjects (bounded depth)."""
    if seen is None:
        seen = set()
    fonts: dict[str, Any] = {}
    color_spaces: set[str] = set()
    images: list[dict[str, Any]] = []
    has_transparency = False
    if not isinstance(res, Dictionary) or depth > 6:
        return fonts, color_spaces, images, has_transparency
    if res.objgen != (0, 0):
        if res.objgen in seen:
            return fonts, color_spaces, images, has_transparency
        seen.add(res.objgen)

    font_dict = res.get("/Font")
    if isinstance(font_dict, Dictionary):
        for k, v in font_dict.items():
            key = f"{k}" if depth == 0 else f"{k}@x{depth}"
            fonts[key] = _inspect_font(str(k), v)

    cs_dict = res.get("/ColorSpace")
    if isinstance(cs_dict, Dictionary):
        for _, v in cs_dict.items():
            color_spaces.add(_color_space_name(v))

    ext_gs = res.get("/ExtGState")
    if isinstance(ext_gs, Dictionary):
        for _, gs in ext_gs.items():
            if not isinstance(gs, Dictionary):
                continue
            for alpha_key in ("/ca", "/CA"):
                val = gs.get(alpha_key)
                if val is not None:
                    try:
                        if float(val) < 1.0:
                            has_transparency = True
                    except (TypeError, ValueError):
                        pass
            if "/SMask" in gs and gs.get("/SMask") != Name("/None"):
                has_transparency = True
            bm = gs.get("/BM")
            if bm is not None and bm not in (Name("/Normal"), Name("/Compatible")):
                has_transparency = True

    xobjs = res.get("/XObject")
    if isinstance(xobjs, Dictionary):
        for name, xobj in xobjs.items():
            if not isinstance(xobj, Stream):
                continue
            subtype = xobj.get("/Subtype")
            if subtype == Name("/Image"):
                cs = _color_space_name(xobj.get("/ColorSpace")) if "/ColorSpace" in xobj else "ImageMask"
                color_spaces.add(cs)
                if "/SMask" in xobj or "/Mask" in xobj:
                    has_transparency = True
                images.append({
                    "name": str(name),
                    "width": int(xobj.get("/Width", 0) or 0),
                    "height": int(xobj.get("/Height", 0) or 0),
                    "colorSpace": cs,
                })
            elif subtype == Name("/Form"):
                if "/Group" in xobj and isinstance(xobj["/Group"], Dictionary):
                    if xobj["/Group"].get("/S") == Name("/Transparency"):
                        has_transparency = True
                sub_f, sub_cs, sub_img, sub_tr = _collect_resources(xobj.get("/Resources"), depth + 1, seen)
                fonts.update(sub_f)
                color_spaces.update(sub_cs)
                images.extend(sub_img)
                has_transparency = has_transparency or sub_tr

    return fonts, color_spaces, images, has_transparency


def _scan_stream_operators(pdf: pikepdf.Pdf, page: Any) -> dict[str, Any]:
    """Detect inline color-space operators, clipping ops, vector paths, and text ops."""
    cs_found: set[str] = set()
    has_text_ops = False
    has_path_ops = False
    clip_ops = 0
    try:
        instructions = pikepdf.parse_content_stream(page)
    except (pikepdf.PdfError, ValueError, RuntimeError):
        return {
            "colorSpaces": set(),
            "hasTextOps": False,
            "hasPathOps": False,
            "clipOps": 0,
            "parseError": True,
        }
    for _, op in instructions:
        name = str(op)
        if name in ("rg", "RG"):
            cs_found.add("DeviceRGB")
        elif name in ("k", "K"):
            cs_found.add("DeviceCMYK")
        elif name in ("g", "G"):
            cs_found.add("DeviceGray")
        elif name in ("Tj", "TJ", "'", '"'):
            has_text_ops = True
        elif name in ("m", "l", "c", "v", "y", "re", "S", "s", "f", "F", "f*", "B", "B*", "b", "b*"):
            has_path_ops = True
        elif name in ("W", "W*"):
            clip_ops += 1
    return {
        "colorSpaces": cs_found,
        "hasTextOps": has_text_ops,
        "hasPathOps": has_path_ops,
        "clipOps": clip_ops,
        "parseError": False,
    }


def _output_intents(pdf: pikepdf.Pdf) -> list[dict[str, str]]:
    intents: list[dict[str, str]] = []
    raw = pdf.Root.get("/OutputIntents")
    if not isinstance(raw, Array):
        return intents
    for item in raw:
        if not isinstance(item, Dictionary):
            continue
        intents.append({
            "subtype": str(item.get("/S", "")).lstrip("/"),
            "identifier": str(item.get("/OutputConditionIdentifier", "")),
            "hasDestOutputProfile": "/DestOutputProfile" in item,
        })
    return intents


def preflight_bytes(data: bytes, source_sha256: str | None = None) -> dict[str, Any]:
    digest = source_sha256 or sha256(data).hexdigest()
    try:
        pdf = pikepdf.open(BytesIO(data), attempt_recovery=False)
    except (pikepdf.PasswordError, pikepdf.PdfError, ValueError) as exc:
        raise PreflightRefusal("UNSUPPORTED_PDF", f"Unable to open PDF for preflight: {exc}") from None
    with pdf:
        if pdf.is_encrypted:
            raise PreflightRefusal("ENCRYPTED_PDF", "Encrypted PDFs cannot be preflighted without unlocking first.")
        page_count = len(pdf.pages)
        if page_count < 1 or page_count > MAX_PAGES:
            raise PreflightRefusal("PAGE_LIMIT", f"Preflight supports 1 to {MAX_PAGES} pages.")
        intents = _output_intents(pdf)
        has_output_intent = bool(intents)
        pages_out: list[dict[str, Any]] = []
        findings: list[dict[str, Any]] = []
        unique_sizes: set[tuple[float, float]] = set()
        all_color_spaces: set[str] = set()
        total_fonts = 0
        unembedded_fonts = 0

        for idx, page in enumerate(pdf.pages):
            pobj = page.obj
            media = _box(_inherited(pobj, "/MediaBox")) or [0.0, 0.0, 612.0, 792.0]
            crop = _box(_inherited(pobj, "/CropBox")) or list(media)
            trim = _box(pobj.get("/TrimBox"))
            bleed = _box(pobj.get("/BleedBox"))
            art = _box(pobj.get("/ArtBox"))
            raw_rot = _inherited(pobj, "/Rotate")
            rotate = int(raw_rot) % 360 if type(raw_rot) is int else 0
            raw_unit = pobj.get("/UserUnit", 1.0)
            try:
                user_unit = float(raw_unit) if not isinstance(raw_unit, bool) else 1.0
            except (TypeError, ValueError):
                user_unit = 1.0

            vis_w = (crop[2] - crop[0]) * user_unit
            vis_h = (crop[3] - crop[1]) * user_unit
            if rotate in (90, 270):
                vis_w, vis_h = vis_h, vis_w
            unique_sizes.add((round(vis_w, 0), round(vis_h, 0)))

            clipping_risks: list[str] = []
            if crop[0] < media[0] - 0.1 or crop[1] < media[1] - 0.1 or crop[2] > media[2] + 0.1 or crop[3] > media[3] + 0.1:
                clipping_risks.append("CropBox extends outside MediaBox.")
            if trim is not None and (trim[0] < crop[0] - 0.1 or trim[1] < crop[1] - 0.1 or trim[2] > crop[2] + 0.1 or trim[3] > crop[3] + 0.1):
                clipping_risks.append("TrimBox extends outside CropBox.")
            if bleed is not None and (bleed[0] < media[0] - 0.1 or bleed[1] < media[1] - 0.1 or bleed[2] > media[2] + 0.1 or bleed[3] > media[3] + 0.1):
                clipping_risks.append("BleedBox extends outside MediaBox.")

            res_fonts, res_cs, res_images, res_tr = _collect_resources(_inherited(pobj, "/Resources"))
            if "/Group" in pobj and isinstance(pobj["/Group"], Dictionary):
                if pobj["/Group"].get("/S") == Name("/Transparency"):
                    res_tr = True
            stream_info = _scan_stream_operators(pdf, page)
            page_cs = sorted(res_cs | stream_info["colorSpaces"])
            all_color_spaces.update(page_cs)

            font_list = sorted(res_fonts.values(), key=lambda f: (f["resource"], f["baseFont"]))
            total_fonts += len(font_list)
            for f in font_list:
                if not f["embedded"]:
                    unembedded_fonts += 1
                    findings.append({
                        "severity": "error" if f["substitutionRisk"] == "high" else "warning",
                        "code": "FONT_NOT_EMBEDDED",
                        "pageNumber": idx + 1,
                        "message": f"Font {f['baseFont']} ({f['resource']}) is not embedded: {f['reason']}",
                    })
                elif f["substitutionRisk"] == "medium":
                    findings.append({
                        "severity": "warning",
                        "code": "FONT_UNICODE_MISSING",
                        "pageNumber": idx + 1,
                        "message": f"Font {f['baseFont']} ({f['resource']}): {f['reason']}",
                    })

            if "DeviceCMYK" in page_cs and not has_output_intent:
                findings.append({
                    "severity": "warning",
                    "code": "CMYK_NO_OUTPUT_INTENT",
                    "pageNumber": idx + 1,
                    "message": "DeviceCMYK used without an embedded OutputIntent ICC profile.",
                })
            if res_tr:
                findings.append({
                    "severity": "info",
                    "code": "TRANSPARENCY_PRESENT",
                    "pageNumber": idx + 1,
                    "message": "Page uses PDF transparency/blending; verify vector print path preserves appearance.",
                })
            for risk in clipping_risks:
                findings.append({
                    "severity": "warning",
                    "code": "BOX_CLIPPING_RISK",
                    "pageNumber": idx + 1,
                    "message": risk,
                })
            if stream_info["clipOps"] > 0:
                findings.append({
                    "severity": "info",
                    "code": "CLIP_PATHS_PRESENT",
                    "pageNumber": idx + 1,
                    "message": f"Page contains {stream_info['clipOps']} clipping path operator(s).",
                })
            if stream_info["parseError"]:
                findings.append({
                    "severity": "warning",
                    "code": "CONTENT_STREAM_PARSE_WARNING",
                    "pageNumber": idx + 1,
                    "message": "Content stream could not be completely tokenized for operator summary.",
                })

            pages_out.append({
                "pageIndex": idx,
                "pageNumber": idx + 1,
                "boxes": {
                    "mediaBox": media,
                    "cropBox": crop,
                    "trimBox": trim,
                    "bleedBox": bleed,
                    "artBox": art,
                },
                "rotate": rotate,
                "userUnit": user_unit,
                "displaySizePt": [round(vis_w, 2), round(vis_h, 2)],
                "fonts": font_list,
                "colorSpaces": page_cs,
                "imageCount": len(res_images),
                "hasTransparency": res_tr,
                "hasTextOps": stream_info["hasTextOps"],
                "hasPathOps": stream_info["hasPathOps"],
                "clipOpCount": stream_info["clipOps"],
                "clippingRisks": clipping_risks,
            })

        mixed_sizes = len(unique_sizes) > 1
        if mixed_sizes:
            findings.append({
                "severity": "info",
                "code": "MIXED_PAGE_SIZES",
                "pageNumber": None,
                "message": f"Document contains {len(unique_sizes)} distinct displayed page sizes.",
            })

        if len(findings) > MAX_FINDINGS:
            findings = findings[:MAX_FINDINGS]

        error_count = sum(1 for f in findings if f["severity"] == "error")
        warning_count = sum(1 for f in findings if f["severity"] == "warning")
        return {
            "source_sha256": digest,
            "pageCount": page_count,
            "mixedPageSizes": mixed_sizes,
            "distinctSizesPt": [list(s) for s in sorted(unique_sizes)],
            "colorSpaces": sorted(all_color_spaces),
            "outputIntents": intents,
            "totalFonts": total_fonts,
            "unembeddedFonts": unembedded_fonts,
            "errorCount": error_count,
            "warningCount": warning_count,
            "vectorReady": error_count == 0,
            "pages": pages_out,
            "findings": findings,
        }


def print_preflight(command: dict[str, Any]) -> dict[str, Any]:
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise PreflightRefusal("INVALID_PATH", "Provide a readable PDF path.")
    expected = command.get("expected_sha256")
    try:
        data, digest = read_pdf_snapshot(path, operation="Print preflight")
    except (OSError, ValueError):
        raise PreflightRefusal("UNSUPPORTED_PDF", "Choose a readable ordinary PDF up to 128 MiB.") from None
    if expected is not None and expected != digest:
        raise PreflightRefusal("SOURCE_CHANGED", "The selected PDF changed. Re-open it before preflight.")
    return preflight_bytes(data, source_sha256=digest)


class _Incomplete(Exception):
    """The analysis of a page could not be finished. The page is reported as unknown."""


class _Budget:
    """Shared limits for one document. Exceeding any of them raises _Incomplete."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.objects = 0
        self.pixels = 0

    def check_time(self) -> None:
        if time.monotonic() - self.started > MAX_CLASSIFY_SECONDS:
            raise _Incomplete("The time limit for checking page content was reached.")

    def spend_pixels(self, pixels: int) -> None:
        self.check_time()
        self.pixels += pixels
        if self.pixels > MAX_TOTAL_RENDER_PIXELS:
            raise _Incomplete("The rendering limit for checking page content was reached.")


def _collect_candidates(raw_page: Any, budget: _Budget) -> tuple[list[Any], list[Any]]:
    """List the active objects that might paint, including those inside nested Forms.

    Returns (vector, images). Text in an invisible or clip-only render mode and
    paths with neither fill nor stroke cannot paint, so they are left out; this
    only avoids work, because the renders decide what is visible. Anything the
    walk cannot account for raises _Incomplete.
    """
    import pypdfium2.raw as raw

    vector: list[Any] = []
    images: list[Any] = []
    count = raw.FPDFPage_CountObjects(raw_page)
    if count < 0 or count > MAX_PAGE_OBJECTS:
        raise _Incomplete("The page has too many objects, or they could not be counted.")
    stack: list[tuple[Any, int]] = []
    for index in range(count):
        obj = raw.FPDFPage_GetObject(raw_page, index)
        if not obj:
            raise _Incomplete("A page object could not be read.")
        stack.append((obj, 0))
    seen: set[int] = set()
    visited = 0
    while stack:
        obj, depth = stack.pop()
        key = cast(obj, c_void_p).value
        if key is None:
            raise _Incomplete("A page object could not be identified.")
        if key in seen:
            continue
        seen.add(key)
        visited += 1
        budget.objects += 1
        if visited > MAX_PAGE_OBJECTS or budget.objects > MAX_TOTAL_OBJECTS:
            raise _Incomplete("The object limit for checking page content was reached.")
        if visited % 256 == 0:
            budget.check_time()
        active = c_int()
        if not raw.FPDFPageObj_GetIsActive(obj, byref(active)):
            raise _Incomplete("A page object's state could not be read.")
        if not active.value:
            continue
        kind = raw.FPDFPageObj_GetType(obj)
        if kind == raw.FPDF_PAGEOBJ_FORM:
            if depth >= MAX_FORM_DEPTH:
                raise _Incomplete("Nested forms go deeper than the checking limit.")
            children = raw.FPDFFormObj_CountObjects(obj)
            if children < 0 or visited + len(stack) + children > MAX_PAGE_OBJECTS:
                raise _Incomplete("A form has too many objects, or they could not be counted.")
            for index in range(children):
                child = raw.FPDFFormObj_GetObject(obj, index)
                if not child:
                    raise _Incomplete("A form object could not be read.")
                stack.append((child, depth + 1))
        elif kind == raw.FPDF_PAGEOBJ_TEXT:
            # Render modes 3 (invisible, as OCR text layers use) and 7 (clip only) never paint.
            if raw.FPDFTextObj_GetTextRenderMode(obj) not in (3, 7):
                vector.append(obj)
        elif kind == raw.FPDF_PAGEOBJ_PATH:
            fill = c_int()
            stroke = c_int()
            if not raw.FPDFPath_GetDrawMode(obj, byref(fill), byref(stroke)):
                raise _Incomplete("A path object's paint mode could not be read.")
            if fill.value != 0 or stroke.value:
                vector.append(obj)
        elif kind == raw.FPDF_PAGEOBJ_SHADING:
            vector.append(obj)
        elif kind == raw.FPDF_PAGEOBJ_IMAGE:
            images.append(obj)
        else:
            raise _Incomplete("The page has an object of a kind the check does not recognize.")
    return vector, images


# Annotation flag bits (ISO 32000-1, table 165).
_FLAG_INVISIBLE = 1
_FLAG_HIDDEN = 2
_FLAG_PRINT = 4
# Subtypes the Invisible flag does not apply to. The flag only hides annotations of a
# type the viewer does not know, and PDFium and Poppler both paint a known type
# (a Stamp, say) whatever its Invisible bit says, so only unknown types are skipped by it.
_STANDARD_ANNOTATION_TYPES = frozenset({
    "Text", "Link", "FreeText", "Line", "Square", "Circle", "Polygon", "PolyLine", "Highlight",
    "Underline", "Squiggly", "StrikeOut", "Stamp", "Caret", "Ink", "Popup", "FileAttachment",
    "Sound", "Movie", "Widget", "Screen", "PrinterMark", "TrapNet", "Watermark", "3D", "Redact",
    "RichMedia",
})


def _is_null(value: Any) -> bool:
    if value is None:
        return True
    object_type = getattr(pikepdf, "ObjectType", None)
    return object_type is not None and getattr(value, "_type_code", None) == object_type.null


def _link_border_may_paint(annot: Any) -> bool:
    """A link paints only through an appearance stream or a border with a width above zero."""
    if "/AP" in annot:
        return True
    width: Any = 1  # the default border is one point wide
    border_style = annot.get("/BS")
    if isinstance(border_style, Dictionary) and "/W" in border_style:
        width = border_style["/W"]
    else:
        border = annot.get("/Border")
        if isinstance(border, Array) and len(border) >= 3:
            width = border[2]
    if isinstance(width, bool):
        return True
    try:
        value = float(width)
    except (TypeError, ValueError, ArithmeticError):
        return True
    return not math.isfinite(value) or value > 0


def _printable_annotation_reason(page_obj: Any) -> str | None:
    """Why the page has a printable annotation whose paint cannot be classified, or None.

    The renders in `_classify_page` leave annotations out, and an annotation or
    form-field appearance cannot be switched off like a page object, so a printable
    one can cover vector content, add an image, or add its own vector art without
    the check seeing it. Annotations that cannot print are skipped: hidden ones,
    ones without the Print flag, popups, links without an appearance or a border,
    and Invisible ones of an unknown type. Everything else is treated as able to
    paint, even when a viewer would draw nothing (viewers disagree about form
    painting, so that is never read as an absent appearance). Nothing here runs a
    script or changes the file. Anything unreadable raises _Incomplete.
    """
    annots = page_obj.get("/Annots")
    if _is_null(annots):
        return None
    if not isinstance(annots, Array):
        raise _Incomplete("The page's annotation list could not be read, so printable annotations could not be ruled out.")
    if len(annots) > MAX_PAGE_ANNOTATIONS:
        raise _Incomplete("The page has too many annotations to check.")
    kinds: set[str] = set()
    count = 0
    for annot in annots:
        if _is_null(annot):
            continue
        if not isinstance(annot, Dictionary):
            raise _Incomplete("An annotation could not be read, so printable annotations could not be ruled out.")
        flags = annot.get("/F", 0)
        if _is_null(flags):
            flags = 0
        if type(flags) is not int or flags < 0:
            raise _Incomplete("An annotation's flags could not be read, so printable annotations could not be ruled out.")
        if flags & _FLAG_HIDDEN or not flags & _FLAG_PRINT:
            continue
        subtype = annot.get("/Subtype")
        name = str(subtype).lstrip("/") if isinstance(subtype, Name) else ""
        standard = name in _STANDARD_ANNOTATION_TYPES
        if name == "Popup":
            continue
        if flags & _FLAG_INVISIBLE and not standard:
            continue
        if name == "Link" and not _link_border_may_paint(annot):
            continue
        count += 1
        kinds.add(name if standard else "unrecognized type")
    if not count:
        return None
    return (
        f"The page has {count} printable annotation or form field(s) ({', '.join(sorted(kinds))}) whose appearance "
        "can change what prints and cannot be separated into vector or image content, so no vector claim is made."
    )


_ANNOTATION_UNCERTAIN = (
    "The page annotations could not be fully read, so printable annotations could not be ruled out."
)


def _has_annotation_warning(pdf: Any) -> bool:
    """True when the parser reported anything about annotations, or its warnings cannot be read.

    The parser repairs a malformed /Annots (one that is not an array) by dropping it
    while opening, so the page then looks as if it had no annotations. The only trace
    is a warning. Only the fact that an annotation warning exists is used; its text
    (which can carry file details) is never kept or returned. Warnings about other
    things are ignored. Warnings can also surface late, as pages are read, so this is
    checked more than once and the caller keeps the result.
    """
    try:
        warnings = pdf.get_warnings()
        return any("annot" in str(item).lower() for item in warnings)
    except Exception:
        return True


def _render_rgb(page: Any, scale: float, pixels: int, budget: _Budget, background: tuple[int, int, int, int]) -> Any:
    budget.spend_pixels(pixels)
    bitmap = page.render(scale=scale, may_draw_forms=False, draw_annots=False, fill_color=background)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def _ink_changed(before: Any, after: Any) -> bool:
    from PIL import ImageChops

    if before.size != after.size:
        raise _Incomplete("The comparison renders did not match in size.")
    extrema = ImageChops.difference(before, after).getextrema()
    return max(high for _, high in extrema) >= MIN_INK_DELTA


def _painted_when_objects_off(
    page: Any,
    targets: list[Any],
    reference: Any,
    scale: float,
    pixels: int,
    budget: _Budget,
    background: tuple[int, int, int, int],
) -> bool:
    """True when switching `targets` off changes the render. Every object is switched back on."""
    import pypdfium2.raw as raw

    switched: list[Any] = []
    try:
        for obj in targets:
            active = c_int()
            if not raw.FPDFPageObj_GetIsActive(obj, byref(active)):
                raise _Incomplete("A page object's state could not be read.")
            if not active.value:
                continue
            if not raw.FPDFPageObj_SetIsActive(obj, False):
                raise _Incomplete("A page object could not be switched off for the comparison.")
            switched.append(obj)
            now = c_int()
            if not raw.FPDFPageObj_GetIsActive(obj, byref(now)) or now.value:
                raise _Incomplete("A page object did not switch off for the comparison.")
        if not switched:
            return False
        return _ink_changed(reference, _render_rgb(page, scale, pixels, budget, background))
    finally:
        restored = True
        for obj in switched:
            if not raw.FPDFPageObj_SetIsActive(obj, True):
                restored = False
                continue
            now = c_int()
            if not raw.FPDFPageObj_GetIsActive(obj, byref(now)) or not now.value:
                restored = False
        if not restored:
            raise _Incomplete("The page state could not be restored after the comparison.")


def _classification(vector: bool | None, image: bool | None, reason: str, complete: bool = True) -> dict[str, Any]:
    if vector and image:
        label = CLASS_HYBRID
    elif vector:
        label = CLASS_VECTOR
    elif image:
        label = CLASS_RASTER
    else:
        label = CLASS_UNKNOWN
    return {
        "classification": label,
        "vectorPainted": vector,
        "imagePainted": image,
        "reason": reason,
        "analysisComplete": complete,
    }


def _classify_page(page: Any, budget: _Budget) -> dict[str, Any]:
    """Classify one open PDFium page by what it visibly paints.

    The page must belong to a private in-memory document. Objects are switched
    off only for the length of one comparison and are always switched back on.
    """
    budget.check_time()
    vector, images = _collect_candidates(page.raw, budget)
    if not vector and not images:
        return _classification(
            False, False,
            "No object on the page can paint (the page is blank, or holds only invisible text or clip-only paths).",
        )
    width, height = page.get_size()
    if not all(isinstance(v, float) and math.isfinite(v) and v > 0 for v in (width, height)):
        raise _Incomplete("The page size could not be read.")
    scale = min(RENDER_DPI_SCALE, RENDER_MAX_SIDE_PX / max(width, height))
    pixels = math.ceil(width * scale) * math.ceil(height * scale)
    if pixels > MAX_PAGE_PIXELS:
        raise _Incomplete("The page is too large to check within the pixel limit.")
    reference = _render_rgb(page, scale, pixels, budget, _WHITE)
    vector_painted = bool(vector) and _painted_when_objects_off(
        page, vector, reference, scale, pixels, budget, _WHITE
    )
    image_painted = False
    if images:
        image_painted = _painted_when_objects_off(page, images, reference, scale, pixels, budget, _WHITE)
        if not image_painted:
            # An image that paints only the paper color (a blank scan) leaves no mark on white.
            # Against black it does, while a zero-alpha, clipped-out or covered image still does not.
            dark = _render_rgb(page, scale, pixels, budget, _BLACK)
            image_painted = _painted_when_objects_off(page, images, dark, scale, pixels, budget, _BLACK)
    if vector_painted and image_painted:
        reason = "Visible vector content and visible images were both found on the page."
    elif vector_painted:
        reason = "Visible vector content was found and no visible image was found."
    elif image_painted:
        reason = "A visible image was found and no visible vector content was found; the page prints as an image."
    else:
        reason = "Nothing on the page was confirmed as visible (blank, covered, transparent or faint content)."
    return _classification(vector_painted, image_painted, reason)


def _unknown_page(reason: str, complete: bool = False) -> dict[str, Any]:
    return _classification(None if not complete else False, None if not complete else False, reason, complete)


def classify_pages(data: bytes, page_count: int) -> list[dict[str, Any]]:
    """Classify each page as vector, raster, hybrid or unknown from rendered evidence.

    Per page, on a private in-memory PDFium copy of `data` (nothing is written
    and the input bytes are never changed): render the page, render it again
    with every active text, path and shading object switched off (nested Form
    contents included), then again with images switched off. A kind counts as
    painted only if switching it off changes the render.
    - vector: visible vector content and no visible image
    - raster: a visible image and no visible vector content
    - hybrid: both
    - unknown: neither confirmed (blank, hidden, covered, transparent), or the
      analysis could not be completed within its limits (`analysisComplete` false)
    A page with a printable annotation or form field that could paint is always
    unknown (`analysisComplete` false, with the reason): the renders leave
    annotations out, so a printable appearance could cover the vector content
    they confirm or add content of its own. See `_printable_annotation_reason`.
    Embedded scripts are never run: no form environment is created.
    """
    results: list[dict[str, Any]] = []

    def fill(reason: str, start: int) -> None:
        for number in range(start, page_count + 1):
            results.append({"pageNumber": number, **_unknown_page(reason)})

    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(bytes(data))
    except Exception:
        fill("The page content could not be opened for checking.", 1)
        return results
    # A second, read-only structural view of the same bytes, used only to read page
    # annotations. It is never saved and runs nothing.
    annot_pdf = None
    try:
        annot_pdf = pikepdf.open(BytesIO(bytes(data)), attempt_recovery=False)
        if len(annot_pdf.pages) != page_count:
            raise ValueError("page count mismatch")
    except Exception:
        if annot_pdf is not None:
            try:
                annot_pdf.close()
            except Exception:
                pass
        try:
            doc.close()
        except Exception:
            pass
        fill("The page annotations could not be read for checking, so printable annotations could not be ruled out.", 1)
        return results
    try:
        if len(doc) != page_count:
            results.clear()
            fill("The page count did not match while checking page content.", 1)
            return results
        # Read every page's annotations first, then look at the parser warnings: a
        # malformed /Annots is dropped on open or on first page access and leaves
        # only a warning, and the warning cannot be tied to one page, so it makes
        # every page uncertain.
        annotation_reasons: dict[int, str | None] = {}
        for index in range(min(page_count, MAX_CLASSIFY_PAGES)):
            try:
                annotation_reasons[index] = _printable_annotation_reason(annot_pdf.pages[index].obj)
            except _Incomplete as exc:
                annotation_reasons[index] = str(exc)
            except Exception:
                annotation_reasons[index] = _ANNOTATION_UNCERTAIN
        if _has_annotation_warning(annot_pdf):
            fill(_ANNOTATION_UNCERTAIN, 1)
            return results
        budget = _Budget()
        for index in range(page_count):
            number = index + 1
            if index >= MAX_CLASSIFY_PAGES:
                results.append({"pageNumber": number, **_unknown_page(
                    f"Only the first {MAX_CLASSIFY_PAGES} pages are checked for content type.")})
                continue
            page = None
            try:
                annotation_reason = annotation_reasons[index]
                if annotation_reason is not None:
                    results.append({"pageNumber": number, **_unknown_page(annotation_reason)})
                    continue
                page = doc[index]
                results.append({"pageNumber": number, **_classify_page(page, budget)})
            except _Incomplete as exc:
                results.append({"pageNumber": number, **_unknown_page(str(exc))})
            except Exception:
                results.append({"pageNumber": number, **_unknown_page("The page content could not be checked.")})
            finally:
                if page is not None:
                    try:
                        page.close()
                    except Exception:
                        pass
        # A warning that surfaced after the first check also makes the whole result uncertain.
        if _has_annotation_warning(annot_pdf):
            results.clear()
            fill(_ANNOTATION_UNCERTAIN, 1)
    finally:
        try:
            annot_pdf.close()
        except Exception:
            pass
        try:
            doc.close()
        except Exception:
            pass
    return results


def verify_vector_spool(command: dict[str, Any]) -> dict[str, Any]:
    """Classify a captured spool PDF page by page; claim vector only where it is confirmed.

    `vectorPages` lists pages with visible vector content and no visible image,
    `rasterWrappedPages` pages that show an image and no vector content,
    `hybridPages` pages with both, and `unknownPages` pages where neither was
    confirmed (blank, hidden or unverifiable content, including a page with a
    printable annotation or form field that could paint; the page's
    `contentClassReason` says which). `isVectorPreserved` is
    true only when every page is in `vectorPages`. This does not measure image
    resolution or what a printer driver does with the file.
    """
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise PreflightRefusal("INVALID_PATH", "Provide a captured spool PDF path.")
    try:
        data, digest = read_pdf_snapshot(path, operation="Vector spool check")
    except (OSError, ValueError):
        raise PreflightRefusal("UNSUPPORTED_PDF", "Captured spool PDF could not be read.") from None
    report = preflight_bytes(data, source_sha256=digest)
    classes = classify_pages(data, report["pageCount"])
    by_class: dict[str, list[int]] = {CLASS_VECTOR: [], CLASS_RASTER: [], CLASS_HYBRID: [], CLASS_UNKNOWN: []}
    for item in classes:
        by_class[item["classification"]].append(item["pageNumber"])
    for page_report, item in zip(report["pages"], classes):
        page_report["contentClass"] = item["classification"]
        page_report["vectorPainted"] = item["vectorPainted"]
        page_report["imagePainted"] = item["imagePainted"]
        page_report["contentClassReason"] = item["reason"]
    return {
        "spool_sha256": digest,
        "pageCount": report["pageCount"],
        "vectorPages": by_class[CLASS_VECTOR],
        "rasterWrappedPages": by_class[CLASS_RASTER],
        "hybridPages": by_class[CLASS_HYBRID],
        "unknownPages": by_class[CLASS_UNKNOWN],
        "isVectorPreserved": len(by_class[CLASS_VECTOR]) == report["pageCount"],
        "classificationComplete": all(item["analysisComplete"] for item in classes),
        "pageClassifications": classes,
        "limitations": list(CLASSIFICATION_LIMITATIONS),
        "totalFonts": report["totalFonts"],
        "unembeddedFonts": report["unembeddedFonts"],
        "mixedPageSizes": report["mixedPageSizes"],
        "distinctSizesPt": report["distinctSizesPt"],
        "pages": report["pages"],
    }
