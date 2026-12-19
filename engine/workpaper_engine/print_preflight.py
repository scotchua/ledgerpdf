"""Page-level PDF print preflight and vector-preservation verification.

Read-only inspection of:
- Fonts: embedded vs unembedded, subset tags, ToUnicode mappings, Standard-14
  substitution risks, Type 3 fonts.
- Color spaces: DeviceRGB, DeviceCMYK, DeviceGray, ICCBased, Separation/DeviceN,
  Indexed, Pattern, transparency groups, and OutputIntents.
- Page geometry: MediaBox, CropBox, TrimBox, BleedBox, ArtBox, inherited /Rotate,
  /UserUnit, clipping risks (box outside MediaBox or content outside CropBox),
  and mixed page sizes across the document.
- Vector preservation check: verifies that a captured print spool PDF retains
  vector text/path operators and embedded fonts instead of rasterized page images.
"""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import math
import re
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


def verify_vector_spool(command: dict[str, Any]) -> dict[str, Any]:
    """Confirm a captured spool PDF retains vector text/paths and is NOT rasterized page images."""
    path = command.get("path")
    if not isinstance(path, str) or not path:
        raise PreflightRefusal("INVALID_PATH", "Provide a captured spool PDF path.")
    try:
        data, digest = read_pdf_snapshot(path, operation="Vector spool check")
    except (OSError, ValueError):
        raise PreflightRefusal("UNSUPPORTED_PDF", "Captured spool PDF could not be read.") from None
    report = preflight_bytes(data, source_sha256=digest)
    raster_pages: list[int] = []
    vector_pages: list[int] = []
    with pikepdf.open(BytesIO(data), attempt_recovery=False) as pdf:
        for idx, page in enumerate(pdf.pages):
            info = _scan_stream_operators(pdf, page)
            _, _, images, _ = _collect_resources(_inherited(page.obj, "/Resources"))
            is_raster_wrapped = (not info["hasTextOps"] and not info["hasPathOps"] and len(images) >= 1)
            if is_raster_wrapped:
                raster_pages.append(idx + 1)
            if info["hasTextOps"] or info["hasPathOps"]:
                vector_pages.append(idx + 1)
    return {
        "spool_sha256": digest,
        "pageCount": report["pageCount"],
        "vectorPages": vector_pages,
        "rasterWrappedPages": raster_pages,
        "isVectorPreserved": len(raster_pages) == 0 and len(vector_pages) == report["pageCount"],
        "totalFonts": report["totalFonts"],
        "unembeddedFonts": report["unembeddedFonts"],
        "mixedPageSizes": report["mixedPageSizes"],
        "distinctSizesPt": report["distinctSizesPt"],
        "pages": report["pages"],
    }
