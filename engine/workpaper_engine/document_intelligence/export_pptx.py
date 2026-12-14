"""Milestone 8: Enterprise PDF to PowerPoint (.pptx) Exporter.

Supports 3 conversion modes (`max_fidelity`, `editable_reconstruction`,
`presentation_cleanup`), one PDF page per slide matching aspect ratio, editable
text boxes, native PowerPoint tables, cropped embedded images, vector shapes,
speaker notes with provenance & warnings, and an editable-vs-fallback report.
"""

from __future__ import annotations

import io
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pypdfium2 as pdfium
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from . import (
    PDFIUM_LOCK,
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .analyzer import AnalysisOptions, analyze_pdf
from .financial import parse_financial_amount
from .tables import ExtractedTable, extract_tables

PPTX_MODES = (
    "max_fidelity",
    "editable_reconstruction",
    "presentation_cleanup",
)


@dataclass(frozen=True)
class PptxExportOptions:
    mode: str = "editable_reconstruction"
    pages: list[int] | None = None
    embed_images: bool = True
    reconstruct_charts: bool = True
    overwrite: bool = False


@dataclass
class PptxExportReport:
    output_path: str
    mode: str
    slide_count: int
    editable_slides: int
    editable_text_boxes: int
    native_tables: int
    native_charts: int
    embedded_images: int
    vector_shapes: int
    raster_fallback_slides: int
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "outputPath": self.output_path,
            "mode": self.mode,
            "slideCount": self.slide_count,
            "editableSlides": self.editable_slides,
            "editableTextBoxes": self.editable_text_boxes,
            "nativeTables": self.native_tables,
            "nativeCharts": self.native_charts,
            "embeddedImages": self.embedded_images,
            "vectorShapes": self.vector_shapes,
            "rasterFallbackSlides": self.raster_fallback_slides,
            "warnings": self.warnings,
        }


def _hex_to_rgb(hex_color: str) -> RGBColor:
    h = (hex_color or "#000000").lstrip("#")
    if len(h) != 6:
        return RGBColor(0x00, 0x00, 0x00)
    try:
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return RGBColor(0x00, 0x00, 0x00)


def _try_build_native_chart_from_table(slide: Any, tbl: ExtractedTable, sw: float, sh: float) -> bool:
    """Reconstruct a native editable PowerPoint column chart when a table has clean numeric series."""
    if tbl.row_count < 3 or tbl.col_count < 2 or tbl.col_count > 5:
        return False
    matrix = tbl.to_matrix()
    headers = matrix[0]
    detail_rows = []
    for r_idx in range(1, len(matrix)):
        row_cells = [c for c in tbl.cells if c.row == r_idx]
        if any(c.row_role in ("grand_total", "subtotal") for c in row_cells):
            continue
        lbl = matrix[r_idx][0].strip()
        if not lbl:
            continue
        vals: list[float] = []
        ok = True
        for c_idx in range(1, tbl.col_count):
            pa = parse_financial_amount(matrix[r_idx][c_idx])
            if pa.amount is None:
                ok = False
                break
            vals.append(float(pa.amount))
        if ok and vals:
            detail_rows.append((lbl[:32], vals))
    if len(detail_rows) < 2:
        return False

    chart_data = CategoryChartData()
    chart_data.categories = [r[0] for r in detail_rows[:8]]
    for s_idx in range(tbl.col_count - 1):
        series_name = headers[s_idx + 1].strip() or f"Series {s_idx + 1}"
        chart_data.add_series(series_name, [r[1][s_idx] for r in detail_rows[:8]])

    left = Inches(max(0.4, sw * 0.1))
    top = Inches(min(sh - 2.6, max(0.5, (tbl.box.y1 + 0.04) * sh)))
    width = Inches(min(sw - 0.8, max(3.5, sw * 0.78)))
    height = Inches(max(1.8, min(2.4, sh - float(top.inches) - 0.25)))
    if float(height.inches) < 1.4:
        return False
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, left, top, width, height, chart_data)
    return True


def export_pdf_to_pptx(
    pdf_path: str | Path,
    output_path: str | Path,
    *,
    options: PptxExportOptions | None = None,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> PptxExportReport:
    """Convert a PDF into an editable PowerPoint (.pptx) presentation."""
    opts = options or PptxExportOptions()
    if opts.mode not in PPTX_MODES:
        raise DocumentIntelligenceError("INVALID_MODE", f"Unsupported PPTX mode '{opts.mode}'.")

    src = Path(pdf_path)
    out = Path(output_path)
    if src.resolve() == out.resolve():
        raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original PDF.")
    if out.exists() and not opts.overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output file already exists: {out.name}")

    model = analyze_pdf(
        str(src),
        options=AnalysisOptions(page_indices=tuple(opts.pages) if opts.pages is not None else None, detect_handwriting=False),
        cancel=cancel,
    )
    tbl_res = extract_tables(src, doc_model=model, pages=opts.pages, join_multipage=False, cancel=cancel)
    tables_by_page: dict[int, list[ExtractedTable]] = {}
    for t in tbl_res.tables:
        tables_by_page.setdefault(t.page_index, []).append(t)

    prs = Presentation()
    blank_layout = prs.slide_layouts[6]

    if model.pages:
        p0 = model.pages[0]
        sw = max(5.0, min(16.0, p0.width_pt / 72.0))
        sh = max(4.0, min(14.0, p0.height_pt / 72.0))
        if opts.mode == "presentation_cleanup":
            sw, sh = 13.333, 7.5
        prs.slide_width = Inches(sw)
        prs.slide_height = Inches(sh)
    else:
        sw, sh = 13.333, 7.5

    text_box_count = 0
    native_table_count = 0
    native_chart_count = 0
    image_count = 0
    vector_shape_count = 0
    raster_fallback_slides = 0
    editable_slides = 0
    warnings: list[str] = []

    with PDFIUM_LOCK:
        pdfium_doc = pdfium.PdfDocument(str(src))
        try:
            total = len(model.pages)
            for idx, page in enumerate(model.pages):
                check_cancelled(cancel, phase=f"pptx_export_page_{page.page_number}")
                emit_progress(progress_cb, idx, max(1, total), f"Converting page {page.page_number}/{total} to PowerPoint")

                slide = prs.slides.add_slide(blank_layout)
                slide_notes: list[str] = [
                    f"Source: {src.name} (Page {page.page_number}, SHA-256: {model.file_sha256[:16]})",
                    f"Mode: {opts.mode} | Classification: {page.classification.source_kind}",
                ]

                page_tables = tables_by_page.get(page.page_index, [])

                if page.classification.source_kind == "image_only" and not page.blocks:
                    pil_full = pdfium_doc[page.page_index].render(scale=150 / 72.0).to_pil().convert("RGB")
                    buf = io.BytesIO()
                    pil_full.save(buf, format="PNG")
                    buf.seek(0)
                    slide.shapes.add_picture(buf, Inches(0), Inches(0), width=Inches(sw), height=Inches(sh))
                    raster_fallback_slides += 1
                    image_count += 1
                    slide_notes.append("Raster fallback used because source page had no native text layer.")
                    slide.notes_slide.notes_text_frame.text = "\n".join(slide_notes)
                    continue

                editable_slides += 1

                # 1. Subtle vector accent rectangles / divider rules (outside table bounds)
                for vec in page.vectors[:20]:
                    if any(t.box.intersects(vec.box, pad=0.01) for t in page_tables):
                        continue
                    if vec.kind == "rect" and 0.04 <= vec.box.width <= 0.95 and 0.02 <= vec.box.height <= 0.35:
                        shp = slide.shapes.add_shape(
                            MSO_SHAPE.RECTANGLE,
                            Inches(vec.box.x0 * sw),
                            Inches(vec.box.y0 * sh),
                            Inches(max(0.1, vec.box.width * sw)),
                            Inches(max(0.05, vec.box.height * sh)),
                        )
                        if vec.fill_color:
                            shp.fill.solid()
                            shp.fill.fore_color.rgb = _hex_to_rgb(vec.fill_color)
                        else:
                            shp.fill.background()
                        shp.line.color.rgb = _hex_to_rgb(vec.stroke_color)
                        vector_shape_count += 1

                # 2. Native editable PowerPoint tables + optional native chart reconstruction
                for tbl in page_tables:
                    left = Inches(max(0.1, tbl.box.x0 * sw))
                    top = Inches(max(0.1, tbl.box.y0 * sh))
                    width = Inches(max(1.5, min(sw - 0.2, tbl.box.width * sw)))
                    height = Inches(max(0.6, min(sh - 0.2, tbl.box.height * sh)))
                    graphic_frame = slide.shapes.add_table(tbl.row_count, tbl.col_count, left, top, width, height)
                    ptbl = graphic_frame.table
                    for cell in tbl.cells:
                        if 0 <= cell.row < tbl.row_count and 0 <= cell.col < tbl.col_count:
                            pc = ptbl.cell(cell.row, cell.col)
                            pc.text = cell.text
                            for p in pc.text_frame.paragraphs:
                                p.font.size = Pt(9 if tbl.col_count >= 4 else 10)
                                if cell.is_header:
                                    p.font.bold = True
                                    p.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                                elif cell.row_role in ("subtotal", "grand_total"):
                                    p.font.bold = True
                            if cell.is_header:
                                pc.fill.solid()
                                pc.fill.fore_color.rgb = RGBColor(0x1E, 0x29, 0x3B)
                            if cell.row_span > 1 or cell.col_span > 1:
                                r1 = min(tbl.row_count - 1, cell.row + cell.row_span - 1)
                                c1 = min(tbl.col_count - 1, cell.col + cell.col_span - 1)
                                try:
                                    pc.merge(ptbl.cell(r1, c1))
                                except Exception:
                                    pass
                    native_table_count += 1
                    if opts.reconstruct_charts and _try_build_native_chart_from_table(slide, tbl, sw, sh):
                        native_chart_count += 1
                        slide_notes.append(f"Reconstructed editable native PowerPoint chart from {tbl.table_id}.")

                # 3. Editable text boxes for non-table text blocks
                for blk in page.blocks:
                    if not blk.text.strip():
                        continue
                    if any(t.box.intersects(blk.box, pad=0.006) for t in page_tables):
                        continue
                    left = Inches(max(0.1, blk.box.x0 * sw))
                    top = Inches(max(0.1, blk.box.y0 * sh))
                    width = Inches(max(1.0, min(sw - 0.2, (blk.box.width + 0.04) * sw)))
                    height = Inches(max(0.3, min(sh - 0.2, (blk.box.height + 0.03) * sh)))
                    tb = slide.shapes.add_textbox(left, top, width, height)
                    tf = tb.text_frame
                    tf.word_wrap = True
                    p = tf.paragraphs[0]
                    p.text = blk.text.strip()
                    font_obj = blk.lines[0].font if blk.lines else None
                    if font_obj:
                        p.font.size = Pt(max(8.0, min(32.0, font_obj.size_pt)))
                        p.font.bold = font_obj.weight == "bold"
                        p.font.italic = font_obj.italic
                        p.font.color.rgb = _hex_to_rgb(font_obj.color_hex)
                    text_box_count += 1

                # 4. Cropped embedded images (non-background)
                if opts.embed_images and page.images:
                    non_bg = [im for im in page.images if im.covers_page_ratio < 0.85 and im.box.width > 0.05]
                    if non_bg:
                        pil_full = pdfium_doc[page.page_index].render(scale=150 / 72.0).to_pil().convert("RGB")
                        pw, ph = pil_full.size
                        for im in non_bg[:4]:
                            crop = pil_full.crop((
                                max(0, int(im.box.x0 * pw)),
                                max(0, int(im.box.y0 * ph)),
                                min(pw, int(im.box.x1 * pw)),
                                min(ph, int(im.box.y1 * ph)),
                            ))
                            buf = io.BytesIO()
                            crop.save(buf, format="PNG")
                            buf.seek(0)
                            slide.shapes.add_picture(
                                buf,
                                Inches(im.box.x0 * sw),
                                Inches(im.box.y0 * sh),
                                width=Inches(max(0.5, im.box.width * sw)),
                            )
                            image_count += 1

                slide.notes_slide.notes_text_frame.text = "\n".join(slide_notes)
        finally:
            pdfium_doc.close()

    # Atomic save
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ledgerpdf_pptx_", suffix=".pptx", dir=str(out.parent))
    os.close(fd)
    try:
        prs.save(tmp_name)
        os.replace(tmp_name, str(out))
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    emit_progress(progress_cb, 1, 1, "PowerPoint export complete")
    return PptxExportReport(
        output_path=str(out),
        mode=opts.mode,
        slide_count=len(prs.slides),
        editable_slides=editable_slides,
        editable_text_boxes=text_box_count,
        native_tables=native_table_count,
        native_charts=native_chart_count,
        embedded_images=image_count,
        vector_shapes=vector_shape_count,
        raster_fallback_slides=raster_fallback_slides,
        warnings=warnings,
    )
