"""Milestone 9: Universal 16-Format PDF Export Engine.

Supports exporting PDFs (full document, selected pages, or selected region) to:
  docx, xlsx, pptx, csv, tsv, json, xml, html, markdown, txt, rtf,
  png, jpeg, tiff, webp, svg

Features collision-safe atomic output writes (never overwriting originals),
pre-export size estimates, DPI/compression/color-space/transparency options,
formula-injection-safe CSV/TSV, self-contained offline HTML, valid RTF 1.5,
multipage TIFF, and selectable-text vector SVG. Zero AGPL/GPL dependencies.
"""

from __future__ import annotations

import csv
import html
import io
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
from lxml import etree

from . import (
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .analyzer import AnalysisOptions, analyze_pdf
from .export_excel import ExcelExportOptions, export_pdf_to_excel, sanitize_excel_text
from .export_pptx import PptxExportOptions, export_pdf_to_pptx
from .export_word import WordExportOptions, export_pdf_to_word
from .ir import BBox
from .layout import extract_by_mode, reconstruct_layout
from .tables import extract_tables

UNIVERSAL_EXPORT_FORMATS: tuple[str, ...] = (
    "docx",
    "xlsx",
    "pptx",
    "csv",
    "tsv",
    "json",
    "xml",
    "html",
    "markdown",
    "txt",
    "rtf",
    "png",
    "jpeg",
    "tiff",
    "webp",
    "svg",
)


@dataclass(frozen=True)
class UniversalExportOptions:
    fmt: str  # one of UNIVERSAL_EXPORT_FORMATS
    pages: list[int] | None = None
    region: BBox | None = None
    dpi: int = 150
    quality: int = 85  # for jpeg/webp
    color_space: str = "RGB"  # "RGB" | "L" (grayscale) | "RGBA"
    transparent_bg: bool = False  # for png/webp
    tiff_compression: str = "tiff_deflate"
    overwrite: bool = False


@dataclass
class UniversalExportReport:
    format: str
    output_paths: list[str]
    page_count: int
    total_bytes: int
    estimated_bytes: int
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "outputPaths": self.output_paths,
            "pageCount": self.page_count,
            "totalBytes": self.total_bytes,
            "estimatedBytes": self.estimated_bytes,
            "warnings": self.warnings,
        }


def estimate_export_size(pdf_path: str | Path, fmt: str, *, page_count: int | None = None, dpi: int = 150) -> int:
    """Estimate output size in bytes before writing."""
    p = Path(pdf_path)
    src_bytes = p.stat().st_size if p.exists() else 4096
    pages = page_count or 1
    fmt_l = fmt.lower()
    if fmt_l in ("png", "tiff"):
        return int(pages * (dpi / 72.0) ** 2 * 45_000)
    if fmt_l in ("jpeg", "webp"):
        return int(pages * (dpi / 72.0) ** 2 * 18_000)
    if fmt_l in ("docx", "xlsx", "pptx"):
        return max(12_000, int(src_bytes * 1.4))
    if fmt_l in ("json", "xml", "svg"):
        return max(4_000, int(src_bytes * 1.2))
    return max(1_024, int(src_bytes * 0.5))


def _atomic_write_bytes(target: Path, payload: bytes, *, source: Path, overwrite: bool) -> None:
    if target.resolve() == source.resolve():
        raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original PDF.")
    if target.exists() and not overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output already exists: {target.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ledgerpdf_exp_", suffix=target.suffix, dir=str(target.parent))
    os.close(fd)
    try:
        Path(tmp).write_bytes(payload)
        os.replace(tmp, str(target))
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _rtf_escape(text: str) -> str:
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in ("\\", "{", "}"):
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\par\n")
        elif code < 128:
            out.append(ch)
        else:
            out.append(f"\\u{code}?")
    return "".join(out)


def _page_to_svg(page: Any, region: BBox | None) -> str:
    w = page.width_pt
    h = page.height_pt
    rx0 = (region.x0 * w) if region else 0.0
    ry0 = (region.y0 * h) if region else 0.0
    rw = ((region.x1 - region.x0) * w) if region else w
    rh = ((region.y1 - region.y0) * h) if region else h

    parts = [
        f'<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{rx0:.2f} {ry0:.2f} {rw:.2f} {rh:.2f}" width="{rw:.2f}pt" height="{rh:.2f}pt">',
        f'  <rect x="{rx0:.2f}" y="{ry0:.2f}" width="{rw:.2f}" height="{rh:.2f}" fill="#ffffff"/>',
    ]
    for vec in page.vectors:
        if region and not region.intersects(vec.box):
            continue
        x0, y0, x1, y1 = vec.box.x0 * w, vec.box.y0 * h, vec.box.x1 * w, vec.box.y1 * h
        if vec.kind == "line":
            parts.append(
                f'  <line x1="{x0:.2f}" y1="{y0:.2f}" x2="{x1:.2f}" y2="{y1:.2f}" stroke="{html.escape(vec.stroke_color)}" stroke-width="{vec.line_width:.2f}"/>'
            )
        else:
            fill = vec.fill_color or "none"
            parts.append(
                f'  <rect x="{x0:.2f}" y="{y0:.2f}" width="{max(0.5, x1-x0):.2f}" height="{max(0.5, y1-y0):.2f}" stroke="{html.escape(vec.stroke_color)}" fill="{html.escape(fill)}" stroke-width="{vec.line_width:.2f}"/>'
            )
    for ln in page.lines:
        if region and not region.intersects(ln.box):
            continue
        tx = ln.box.x0 * w
        ty = ln.box.y1 * h
        fs = max(6.0, min(36.0, ln.font.size_pt))
        fw = "bold" if ln.font.weight == "bold" else "normal"
        parts.append(
            f'  <text x="{tx:.2f}" y="{ty:.2f}" font-family="Helvetica, Arial, sans-serif" font-size="{fs:.1f}" font-weight="{fw}" fill="{html.escape(ln.font.color_hex)}">{html.escape(ln.text)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def export_universal(
    pdf_path: str | Path,
    output_path: str | Path,
    *,
    options: UniversalExportOptions,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> UniversalExportReport:
    """Export a PDF to any of the 16 supported universal formats."""
    fmt = options.fmt.lower().strip()
    if fmt not in UNIVERSAL_EXPORT_FORMATS:
        raise DocumentIntelligenceError("UNSUPPORTED_FORMAT", f"Unsupported export format '{options.fmt}'.")

    src = Path(pdf_path)
    out = Path(output_path)
    if src.resolve() == out.resolve():
        raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original PDF.")

    check_cancelled(cancel, phase=f"universal_export_{fmt}")

    # Office delegates (M6-M8)
    if fmt == "xlsx":
        rep = export_pdf_to_excel(src, out, options=ExcelExportOptions(pages=options.pages, overwrite=options.overwrite), cancel=cancel, progress_cb=progress_cb)
        return UniversalExportReport(fmt, [rep.output_path], len(options.pages) if options.pages else 1, out.stat().st_size, estimate_export_size(src, fmt), rep.warnings)
    if fmt == "docx":
        rep = export_pdf_to_word(src, out, options=WordExportOptions(pages=options.pages, overwrite=options.overwrite), cancel=cancel, progress_cb=progress_cb)
        return UniversalExportReport(fmt, [rep.output_path], rep.page_count, out.stat().st_size, estimate_export_size(src, fmt, page_count=rep.page_count), rep.warnings)
    if fmt == "pptx":
        rep = export_pdf_to_pptx(src, out, options=PptxExportOptions(pages=options.pages, overwrite=options.overwrite), cancel=cancel, progress_cb=progress_cb)
        return UniversalExportReport(fmt, [rep.output_path], rep.slide_count, out.stat().st_size, estimate_export_size(src, fmt, page_count=rep.slide_count), rep.warnings)

    model = analyze_pdf(
        str(src),
        options=AnalysisOptions(page_indices=tuple(options.pages) if options.pages is not None else None, detect_handwriting=False),
        cancel=cancel,
    )
    est = estimate_export_size(src, fmt, page_count=len(model.pages), dpi=options.dpi)
    written: list[str] = []
    warnings: list[str] = []

    if fmt in ("csv", "tsv"):
        delim = "," if fmt == "csv" else "\t"
        tbl_res = extract_tables(src, doc_model=model, pages=options.pages, region=options.region, cancel=cancel)
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delim, lineterminator="\n")
        if tbl_res.tables:
            for ti, t in enumerate(tbl_res.tables):
                if ti > 0:
                    writer.writerow([])
                for row in t.to_matrix():
                    writer.writerow([sanitize_excel_text(cell) for cell in row])
        else:
            warnings.append("No structured tables detected; exported text lines.")
            for p in model.pages:
                for ln in p.lines:
                    if options.region is None or options.region.intersects(ln.box):
                        writer.writerow([p.page_number, sanitize_excel_text(ln.text)])
        _atomic_write_bytes(out, buf.getvalue().encode("utf-8"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "json":
        layout = reconstruct_layout(model)
        tbl_res = extract_tables(src, doc_model=model, pages=options.pages, region=options.region, cancel=cancel)
        payload = {
            "schemaVersion": model.schema_version,
            "fileSha256": model.file_sha256,
            "pageCount": model.page_count,
            "documentKind": model.document_kind,
            "layout": layout.to_dict(),
            "tables": tbl_res.to_dict(),
        }
        _atomic_write_bytes(out, json.dumps(payload, indent=2).encode("utf-8"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "xml":
        layout = reconstruct_layout(model)
        tbl_res = extract_tables(src, doc_model=model, pages=options.pages, region=options.region, cancel=cancel)
        root = etree.Element("Document", schemaVersion=model.schema_version, fileSha256=model.file_sha256)
        for pl in layout.pages:
            pe = etree.SubElement(root, "Page", number=str(pl.page_number))
            for el in pl.elements:
                if options.region is None or options.region.intersects(el.box):
                    ee = etree.SubElement(pe, "Element", type=el.element_type, provenance=el.provenance)
                    ee.text = el.text
        troot = etree.SubElement(root, "Tables")
        for t in tbl_res.tables:
            te = etree.SubElement(troot, "Table", id=t.table_id, strategy=t.strategy)
            for row in t.to_matrix():
                re_el = etree.SubElement(te, "Row")
                for cell_txt in row:
                    ce = etree.SubElement(re_el, "Cell")
                    ce.text = cell_txt
        xml_bytes = etree.tostring(root, xml_declaration=True, encoding="utf-8", pretty_print=True)
        _atomic_write_bytes(out, xml_bytes, source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "html":
        layout = reconstruct_layout(model)
        tbl_res = extract_tables(src, doc_model=model, pages=options.pages, region=options.region, cancel=cancel)
        body: list[str] = [
            "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
            f"<title>{html.escape(src.stem)}</title>",
            "<style>body{font-family:system-ui,sans-serif;max-width:900px;margin:2rem auto;color:#0f172a;line-height:1.5}table{border-collapse:collapse;width:100%;margin:1rem 0}th,td{border:1px solid #cbd5e1;padding:6px 10px;text-align:left}th{background:#1e293b;color:#fff}</style>",
            "</head><body>",
        ]
        for pl in layout.pages:
            body.append(f"<section data-page='{pl.page_number}'>")
            for el in pl.elements:
                if options.region and not options.region.intersects(el.box):
                    continue
                tag = {"title": "h1", "heading": "h2", "subheading": "h3"}.get(el.element_type, "p")
                body.append(f"<{tag}>{html.escape(el.text)}</{tag}>")
            for t in [tb for tb in tbl_res.tables if tb.page_index == pl.page_index]:
                body.append("<table>")
                for ri, row in enumerate(t.to_matrix()):
                    cell_tag = "th" if ri in t.header_rows else "td"
                    body.append("<tr>" + "".join(f"<{cell_tag}>{html.escape(c)}</{cell_tag}>" for c in row) + "</tr>")
                body.append("</table>")
            body.append("</section>")
        body.append("</body></html>")
        _atomic_write_bytes(out, "\n".join(body).encode("utf-8"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "markdown":
        layout = reconstruct_layout(model)
        tbl_res = extract_tables(src, doc_model=model, pages=options.pages, region=options.region, cancel=cancel)
        md_lines: list[str] = []
        for pl in layout.pages:
            for el in pl.elements:
                if options.region and not options.region.intersects(el.box):
                    continue
                if el.element_type == "title":
                    md_lines.append(f"# {el.text}")
                elif el.element_type == "heading":
                    md_lines.append(f"## {el.text}")
                elif el.element_type == "subheading":
                    md_lines.append(f"### {el.text}")
                elif el.element_type == "bullet_list":
                    md_lines.append(f"- {el.text}")
                else:
                    md_lines.append(el.text)
                md_lines.append("")
            for t in [tb for tb in tbl_res.tables if tb.page_index == pl.page_index]:
                mat = t.to_matrix()
                if mat:
                    md_lines.append("| " + " | ".join(c.replace("|", "\\|") for c in mat[0]) + " |")
                    md_lines.append("| " + " | ".join("---" for _ in mat[0]) + " |")
                    for row in mat[1:]:
                        md_lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
                    md_lines.append("")
        _atomic_write_bytes(out, "\n".join(md_lines).encode("utf-8"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "txt":
        layout = reconstruct_layout(model)
        raw_mode = extract_by_mode(model, layout, "logical_reading_order")
        txt = raw_mode if isinstance(raw_mode, str) else "\n".join(str(x) for x in raw_mode)
        if options.region is not None:
            txt = "\n".join(
                ln.text for p in model.pages for ln in p.lines if options.region.intersects(ln.box)
            )
        _atomic_write_bytes(out, txt.encode("utf-8"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "rtf":
        layout = reconstruct_layout(model)
        rtf_parts = [r"{\rtf1\ansi\deff0{\fonttbl{\f0 Helvetica;}}\fs20 "]
        for pl in layout.pages:
            for el in pl.elements:
                if options.region and not options.region.intersects(el.box):
                    continue
                if el.element_type in ("title", "heading"):
                    rtf_parts.append(r"{\b\fs28 " + _rtf_escape(el.text) + r"}\par" + "\n")
                else:
                    rtf_parts.append(_rtf_escape(el.text) + r"\par" + "\n")
        rtf_parts.append("}")
        _atomic_write_bytes(out, "".join(rtf_parts).encode("ascii", errors="replace"), source=src, overwrite=options.overwrite)
        written.append(str(out))

    elif fmt == "svg":
        for idx, page in enumerate(model.pages):
            svg_txt = _page_to_svg(page, options.region)
            target = out if len(model.pages) == 1 else out.with_name(f"{out.stem}_page{page.page_number}{out.suffix or '.svg'}")
            _atomic_write_bytes(target, svg_txt.encode("utf-8"), source=src, overwrite=options.overwrite)
            written.append(str(target))

    elif fmt in ("png", "jpeg", "tiff", "webp"):
        scale = max(0.5, min(6.0, options.dpi / 72.0))
        doc = pdfium.PdfDocument(str(src))
        rendered_imgs: list[Any] = []
        try:
            for idx, page in enumerate(model.pages):
                check_cancelled(cancel, phase=f"raster_export_page_{page.page_number}")
                pil = doc[page.page_index].render(scale=scale).to_pil()
                if options.region is not None:
                    pw, ph = pil.size
                    pil = pil.crop((
                        max(0, int(options.region.x0 * pw)),
                        max(0, int(options.region.y0 * ph)),
                        min(pw, int(options.region.x1 * pw)),
                        min(ph, int(options.region.y1 * ph)),
                    ))
                if fmt == "jpeg":
                    pil = pil.convert("L" if options.color_space == "L" else "RGB")
                elif options.transparent_bg and fmt in ("png", "webp"):
                    pil = pil.convert("RGBA")
                    # Convert near-pure white background pixels to transparent
                    px = pil.getdata()
                    pil.putdata([(r, g, b, 0) if (r > 248 and g > 248 and b > 248) else (r, g, b, a) for (r, g, b, a) in px])
                else:
                    pil = pil.convert(options.color_space if options.color_space in ("RGB", "L", "RGBA") else "RGB")
                rendered_imgs.append((page.page_number, pil))
        finally:
            doc.close()

        if fmt == "tiff" and rendered_imgs:
            buf = io.BytesIO()
            first = rendered_imgs[0][1]
            rest = [im for _, im in rendered_imgs[1:]]
            first.save(buf, format="TIFF", save_all=True, append_images=rest, compression=options.tiff_compression, dpi=(options.dpi, options.dpi))
            _atomic_write_bytes(out, buf.getvalue(), source=src, overwrite=options.overwrite)
            written.append(str(out))
        else:
            pil_fmt = {"png": "PNG", "jpeg": "JPEG", "webp": "WEBP"}[fmt]
            for page_num, im in rendered_imgs:
                target = out if len(rendered_imgs) == 1 else out.with_name(f"{out.stem}_page{page_num}{out.suffix or '.' + fmt}")
                buf = io.BytesIO()
                save_kw: dict[str, Any] = {"dpi": (options.dpi, options.dpi)} if fmt != "webp" else {}
                if fmt in ("jpeg", "webp"):
                    save_kw["quality"] = max(10, min(100, options.quality))
                im.save(buf, format=pil_fmt, **save_kw)
                _atomic_write_bytes(target, buf.getvalue(), source=src, overwrite=options.overwrite)
                written.append(str(target))

    total_bytes = sum(Path(p).stat().st_size for p in written if Path(p).exists())
    emit_progress(progress_cb, 1, 1, f"Export to {fmt} complete")
    return UniversalExportReport(
        format=fmt,
        output_paths=written,
        page_count=len(model.pages),
        total_bytes=total_bytes,
        estimated_bytes=est,
        warnings=warnings,
    )
