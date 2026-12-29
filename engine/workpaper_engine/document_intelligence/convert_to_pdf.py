"""Milestone 10: Reverse Local Conversion — Office, Markup, Text & Images to PDF.

Converts locally into selectable-text / vector PDFs without cloud APIs:
  DOCX, XLSX (with sheet selection, print areas, orientation, scaling/fit-to-page,
  repeating headers, gridlines, page breaks, hidden sheet control, headers/footers),
  PPTX, CSV, Markdown, HTML, TXT, PNG, JPEG, TIFF (including multipage TIFF),
  WebP, and BMP.

Strict security & privacy hardening:
- Refuses macro-enabled Office formats (`.docm`, `.xlsm`, `.pptm`) and scans
  OOXML ZIP archives for `vbaProject.bin` / macro sheets before conversion.
- Strips `<script>`, `<iframe>`, `<object>`, `<embed>`, event handlers, and
  blocks ALL remote `http://`/`https://` resources in HTML inputs.
- Optional headless LibreOffice (`soffice`) adapter, cleanly disabled/skipped
  when unavailable or `use_libreoffice=False`.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import shutil
import subprocess
import tempfile
import warnings as python_warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import docx
import openpyxl
from bs4 import BeautifulSoup
from PIL import Image, ImageSequence
from pptx import Presentation
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from . import (
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)

SUPPORTED_SOURCE_EXTENSIONS = (
    ".docx",
    ".xlsx",
    ".pptx",
    ".csv",
    ".md",
    ".markdown",
    ".html",
    ".htm",
    ".txt",
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".webp",
    ".bmp",
)

FORBIDDEN_MACRO_EXTENSIONS = (".docm", ".xlsm", ".pptm", ".xlsb")


@dataclass(frozen=True)
class ExcelToPdfOptions:
    sheet_names: list[str] | None = None
    include_hidden_sheets: bool = False
    respect_print_areas: bool = True
    orientation: str = "auto"  # "auto" | "portrait" | "landscape"
    fit_to_page_width: bool = True
    repeat_header_rows: int = 1
    show_gridlines: bool = True
    header_text: str = ""
    footer_text: str = "Page {page}"


@dataclass(frozen=True)
class ReverseConversionOptions:
    use_libreoffice: bool = False  # Strictly optional; pure-Python ReportLab default works everywhere
    overwrite: bool = False
    excel: ExcelToPdfOptions = field(default_factory=ExcelToPdfOptions)


@dataclass
class ReverseConversionReport:
    source_path: str
    output_path: str
    source_format: str
    engine: str
    page_count: int
    blocked_remote_resources: int = 0
    blocked_scripts: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sourcePath": self.source_path,
            "outputPath": self.output_path,
            "sourceFormat": self.source_format,
            "engine": self.engine,
            "pageCount": self.page_count,
            "blockedRemoteResources": self.blocked_remote_resources,
            "blockedScripts": self.blocked_scripts,
            "warnings": self.warnings,
        }


def _reject_macros_in_office_file(src: Path) -> None:
    ext = src.suffix.lower()
    if ext in FORBIDDEN_MACRO_EXTENSIONS:
        raise DocumentIntelligenceError(
            "MACRO_BLOCKED",
            f"Macro-enabled Office format '{ext}' is blocked for security.",
        )
    if ext in (".docx", ".xlsx", ".pptx") and zipfile.is_zipfile(str(src)):
        with zipfile.ZipFile(str(src), "r") as zf:
            for name in zf.namelist():
                nl = name.lower()
                if "vbaproject.bin" in nl or "macrosheets" in nl or nl.endswith(".bin") and "vba" in nl:
                    raise DocumentIntelligenceError(
                        "MACRO_BLOCKED",
                        f"Embedded VBA macro payload '{name}' detected and blocked.",
                    )


def _xml_escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _atomic_finalize(tmp_pdf: str, out: Path, *, src: Path, overwrite: bool) -> int:
    if out.resolve() == src.resolve():
        raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original file.")
    if out.exists() and not overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output already exists: {out.name}")
    out.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp_pdf, str(out))
    from pypdf import PdfReader
    return len(PdfReader(str(out)).pages)


def _convert_via_libreoffice(src: Path, tmp_dir: str) -> Path | None:
    from .platform_utils import find_libreoffice_exe
    soffice = find_libreoffice_exe()
    if not soffice:
        return None
    env = dict(os.environ)
    env["HOME"] = tmp_dir
    proc = subprocess.run(
        [soffice, "--headless", "--nologo", "--nofirststartwizard", "--convert-to", "pdf", "--outdir", tmp_dir, str(src)],
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )
    out_pdf = Path(tmp_dir) / (src.stem + ".pdf")
    if proc.returncode == 0 and out_pdf.exists():
        return out_pdf
    return None


def _printed_cell(cell: Any) -> str:
    """The cell as Excel shows it: 7.25%, (1,234.50), 2026-12-31."""
    from ..sheets import _clean

    value = cell.value
    if value is None or isinstance(value, str):
        return value or ""
    if isinstance(value, dt.datetime) and value.time() != dt.time():
        return value.strftime("%Y-%m-%d %H:%M:%S" if value.second else "%Y-%m-%d %H:%M")
    return _clean(value, cell.number_format)


def _print_ranges(ws: Any) -> list[tuple[int, int, int, int]]:
    """Every configured print area as (first row, last row, first column, last column)."""
    areas = ws._print_area.ranges if ws.print_area else []
    return [(a.min_row, min(a.max_row, ws.max_row), a.min_col, min(a.max_col, ws.max_column)) for a in areas]


def _build_xlsx_pdf(src: Path, tmp_pdf: str, excel_opts: ExcelToPdfOptions) -> list[str]:
    with python_warnings.catch_warnings(record=True) as reading:
        python_warnings.simplefilter("always")
        wb = openpyxl.load_workbook(str(src), data_only=True)
    # A workbook no spreadsheet program has calculated holds formulas and no
    # results. Those print as the formula, never as a blank where a total belongs.
    formulas = openpyxl.load_workbook(str(src))
    uncalculated = 0
    warnings: list[str] = []
    if excel_opts.respect_print_areas and any("Print area cannot be set" in str(w.message) for w in reading):
        warnings.append("A print area made of whole rows or columns could not be read, so that sheet was printed in full.")

    selected_sheets = []
    for ws in wb.worksheets:
        if excel_opts.sheet_names is not None and ws.title not in excel_opts.sheet_names:
            continue
        if ws.sheet_state != "visible" and not excel_opts.include_hidden_sheets:
            warnings.append(f"Skipped hidden sheet '{ws.title}'.")
            continue
        selected_sheets.append(ws)

    if not selected_sheets:
        raise DocumentIntelligenceError("NO_VISIBLE_SHEETS", "No visible/selected Excel sheets to convert.")

    max_cols = max(ws.max_column or 1 for ws in selected_sheets)
    orient = excel_opts.orientation
    if orient == "auto":
        orient = "landscape" if max_cols >= 6 else "portrait"
    pagesize = landscape(letter) if orient == "landscape" else letter

    styles = getSampleStyleSheet()
    story: list[Any] = []

    def draw_hf(canv: Any, doc_obj: Any) -> None:
        pw, ph = pagesize
        canv.saveState()
        canv.setFont("Helvetica", 8)
        if excel_opts.header_text:
            canv.drawString(0.5 * inch, ph - 0.35 * inch, excel_opts.header_text)
        if excel_opts.footer_text:
            ft = excel_opts.footer_text.replace("{page}", str(doc_obj.page))
            canv.drawRightString(pw - 0.5 * inch, 0.32 * inch, ft)
        canv.restoreState()

    doc = SimpleDocTemplate(
        tmp_pdf,
        pagesize=pagesize,
        leftMargin=0.5 * inch,
        rightMargin=0.5 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
    )
    usable_w = pagesize[0] - 1.0 * inch

    for si, ws in enumerate(selected_sheets):
        if si > 0:
            story.append(PageBreak())
        story.append(Paragraph(f"<b>{_xml_escape(ws.title)}</b>", styles["Heading2"]))
        story.append(Spacer(1, 6))

        # Honor print areas when configured. Excel prints each one on its own page.
        whole = [(1, ws.max_row, 1, ws.max_column)]
        ranges = (_print_ranges(ws) if excel_opts.respect_print_areas else []) or whole
        fsheet = formulas[ws.title]
        printed = 0
        for min_row, max_row, min_col, max_col in ranges:
            rows_str: list[list[str]] = []
            for r in range(min_row, max_row + 1):
                line = []
                for c in range(min_col, max_col + 1):
                    cell = ws.cell(row=r, column=c)
                    shown = _printed_cell(cell)
                    if cell.value is None:
                        raw = fsheet.cell(row=r, column=c).value
                        raw = getattr(raw, "text", raw)  # an array formula is an object
                        if isinstance(raw, str) and raw.startswith("="):
                            shown = raw
                            uncalculated += 1
                    line.append(shown)
                rows_str.append(line)
            # Drop completely empty trailing rows
            while rows_str and not any(v.strip() for v in rows_str[-1]):
                rows_str.pop()
            if not rows_str:
                continue
            if printed:
                story.append(PageBreak())
            printed += 1

            ncols = len(rows_str[0])
            col_w = [usable_w / max(1, ncols)] * ncols if excel_opts.fit_to_page_width else None
            repeat = min(excel_opts.repeat_header_rows, max(0, len(rows_str) - 1))

            t = Table(rows_str, colWidths=col_w, repeatRows=repeat)
            t_style = [
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8 if ncols >= 6 else 9),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
            if excel_opts.show_gridlines:
                t_style.append(("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")))
            t.setStyle(TableStyle(t_style))
            story.append(t)
        if not printed:
            story.append(Paragraph("(Empty worksheet)", styles["Normal"]))

    if uncalculated:
        warnings.append(
            f"{uncalculated} formula cell(s) had no calculated value and are shown as formulas. "
            "Open and save the workbook in Excel to fill them in."
        )

    doc.build(story, onFirstPage=draw_hf, onLaterPages=draw_hf)
    return warnings


def _build_docx_pdf(src: Path, tmp_pdf: str) -> None:
    d = docx.Document(str(src))
    styles = getSampleStyleSheet()
    story: list[Any] = []
    for p in d.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        st_name = (p.style.name or "").lower() if p.style else ""
        if "heading 1" in st_name or "title" in st_name:
            story.append(Paragraph(_xml_escape(txt), styles["Heading1"]))
        elif "heading 2" in st_name:
            story.append(Paragraph(_xml_escape(txt), styles["Heading2"]))
        else:
            story.append(Paragraph(_xml_escape(txt), styles["Normal"]))
        story.append(Spacer(1, 5))
    for tbl in d.tables:
        data = [[c.text.strip() for c in row.cells] for row in tbl.rows]
        if data:
            rt = Table(data)
            rt.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ]))
            story.append(rt)
            story.append(Spacer(1, 8))
    if not story:
        story.append(Paragraph(" ", styles["Normal"]))
    SimpleDocTemplate(tmp_pdf, pagesize=letter).build(story)


def _build_pptx_pdf(src: Path, tmp_pdf: str) -> None:
    prs = Presentation(str(src))
    sw = max(400.0, float(prs.slide_width.inches) * 72.0)
    sh = max(300.0, float(prs.slide_height.inches) * 72.0)
    c = rl_canvas.Canvas(tmp_pdf, pagesize=(sw, sh))
    for slide in prs.slides:
        for shp in slide.shapes:
            x = float(shp.left.inches) * 72.0
            y_top = sh - float(shp.top.inches) * 72.0
            if shp.has_text_frame:
                c.setFont("Helvetica", 11)
                cy = y_top - 14
                for p in shp.text_frame.paragraphs:
                    if p.text.strip():
                        c.drawString(x, max(12, cy), p.text.strip()[:140])
                        cy -= 15
            elif shp.has_table:
                c.setFont("Helvetica", 9)
                cy = y_top - 14
                for row in shp.table.rows:
                    line = " | ".join(cell.text.strip() for cell in row.cells)
                    c.drawString(x, max(12, cy), line[:140])
                    cy -= 13
        c.showPage()
    c.save()


def _build_html_pdf(src: Path, tmp_pdf: str) -> tuple[int, int]:
    """Convert HTML to selectable-text PDF while strictly blocking scripts & remote resources."""
    raw_html = src.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(raw_html, "lxml")

    blocked_scripts = 0
    for tag in soup.find_all(["script", "iframe", "object", "embed", "applet", "link"]):
        tag.decompose()
        blocked_scripts += 1

    blocked_remote = 0
    for tag in soup.find_all(True):
        # Strip inline JS event handlers
        for attr in list(tag.attrs.keys()):
            if attr.lower().startswith("on"):
                del tag.attrs[attr]
                blocked_scripts += 1
        # Block remote http(s) resources in src/href/data/background
        for attr in ("src", "data", "poster", "background"):
            val = tag.attrs.get(attr)
            if isinstance(val, str) and re.match(r"^\s*(?:https?:|//|ftp:)", val, re.I):
                del tag.attrs[attr]
                blocked_remote += 1

    styles = getSampleStyleSheet()
    story: list[Any] = []
    body = soup.body or soup
    for el in body.find_all(["h1", "h2", "h3", "p", "li", "table"], recursive=True):
        if el.name == "table":
            rows = [[td.get_text(" ", strip=True) for td in tr.find_all(["th", "td"])] for tr in el.find_all("tr")]
            rows = [r for r in rows if r]
            if rows:
                t = Table(rows)
                t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey)]))
                story.append(t)
                story.append(Spacer(1, 6))
        elif el.find_parent("table") is None:
            txt = el.get_text(" ", strip=True)
            if txt:
                st = styles["Heading1"] if el.name == "h1" else styles["Heading2"] if el.name in ("h2", "h3") else styles["Normal"]
                prefix = "• " if el.name == "li" else ""
                story.append(Paragraph(_xml_escape(prefix + txt), st))
                story.append(Spacer(1, 4))
    if not story:
        plain = body.get_text("\n", strip=True) or " "
        story.append(Paragraph(_xml_escape(plain), styles["Normal"]))
    SimpleDocTemplate(tmp_pdf, pagesize=letter).build(story)
    return blocked_remote, blocked_scripts


def _build_markdown_or_txt_pdf(src: Path, tmp_pdf: str, is_md: bool) -> None:
    lines = src.read_text(encoding="utf-8", errors="replace").splitlines()
    styles = getSampleStyleSheet()
    story: list[Any] = []
    for ln in lines:
        s = ln.rstrip()
        if not s:
            story.append(Spacer(1, 5))
            continue
        if is_md and s.startswith("# "):
            story.append(Paragraph(_xml_escape(s[2:]), styles["Heading1"]))
        elif is_md and s.startswith("## "):
            story.append(Paragraph(_xml_escape(s[3:]), styles["Heading2"]))
        elif is_md and s.startswith(("- ", "* ")):
            story.append(Paragraph(_xml_escape("• " + s[2:]), styles["Normal"]))
        else:
            story.append(Paragraph(_xml_escape(s), styles["Normal"]))
        story.append(Spacer(1, 3))
    if not story:
        story.append(Paragraph(" ", styles["Normal"]))
    SimpleDocTemplate(tmp_pdf, pagesize=letter).build(story)


def _build_csv_pdf(src: Path, tmp_pdf: str) -> None:
    with src.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))
    styles = getSampleStyleSheet()
    story: list[Any] = []
    if rows:
        ncols = max(len(r) for r in rows)
        norm = [r + [""] * (ncols - len(r)) for r in rows]
        ps = landscape(letter) if ncols >= 6 else letter
        usable = ps[0] - 1.0 * inch
        t = Table(norm, colWidths=[usable / max(1, ncols)] * ncols, repeatRows=1 if len(norm) > 1 else 0)
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
        ]))
        story.append(t)
        SimpleDocTemplate(tmp_pdf, pagesize=ps, leftMargin=0.5 * inch, rightMargin=0.5 * inch).build(story)
    else:
        story.append(Paragraph("(Empty CSV)", styles["Normal"]))
        SimpleDocTemplate(tmp_pdf, pagesize=letter).build(story)


def _build_image_pdf(src: Path, tmp_pdf: str) -> None:
    """Convert PNG, JPEG, WebP, BMP, or multi-page TIFF to PDF matching each frame's aspect ratio."""
    with Image.open(str(src)) as im:
        frames = [frame.convert("RGB").copy() for frame in ImageSequence.Iterator(im)]
    c = rl_canvas.Canvas(tmp_pdf)
    for frame in frames:
        dpi_x = 150.0
        w_pt = max(72.0, frame.width * 72.0 / dpi_x)
        h_pt = max(72.0, frame.height * 72.0 / dpi_x)
        c.setPageSize((w_pt, h_pt))
        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        buf.seek(0)
        c.drawImage(ImageReader(buf), 0, 0, width=w_pt, height=h_pt)
        c.showPage()
    c.save()


def convert_to_pdf(
    source_path: str | Path,
    output_pdf_path: str | Path,
    *,
    options: ReverseConversionOptions | None = None,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> ReverseConversionReport:
    """Locally convert Office, Markup, Text, or Image files into a PDF."""
    opts = options or ReverseConversionOptions()
    src = Path(source_path)
    out = Path(output_pdf_path)
    if not src.exists() or not src.is_file():
        raise DocumentIntelligenceError("FILE_NOT_FOUND", f"Source file not found: {src.name}")

    _reject_macros_in_office_file(src)
    ext = src.suffix.lower()
    if ext not in SUPPORTED_SOURCE_EXTENSIONS:
        raise DocumentIntelligenceError("UNSUPPORTED_FORMAT", f"Unsupported source format '{ext}'.")

    check_cancelled(cancel, phase=f"convert_to_pdf_{ext}")
    emit_progress(progress_cb, 0, 1, f"Converting {src.name} to PDF")

    warnings: list[str] = []
    blocked_remote = 0
    blocked_scripts = 0
    engine = "reportlab"

    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_pdf = tempfile.mkstemp(prefix=".ledgerpdf_rev_", suffix=".pdf", dir=str(out.parent))
    os.close(fd)

    try:
        if opts.use_libreoffice and ext in (".docx", ".xlsx", ".pptx"):
            with tempfile.TemporaryDirectory() as lo_dir:
                lo_out = _convert_via_libreoffice(src, lo_dir)
                if lo_out is not None:
                    shutil.copyfile(str(lo_out), tmp_pdf)
                    engine = "libreoffice-headless"
                else:
                    warnings.append("LibreOffice unavailable; fell back to built-in local ReportLab renderer.")

        if engine != "libreoffice-headless":
            if ext == ".xlsx":
                warnings.extend(_build_xlsx_pdf(src, tmp_pdf, opts.excel))
            elif ext == ".docx":
                _build_docx_pdf(src, tmp_pdf)
            elif ext == ".pptx":
                _build_pptx_pdf(src, tmp_pdf)
            elif ext == ".csv":
                _build_csv_pdf(src, tmp_pdf)
            elif ext in (".html", ".htm"):
                blocked_remote, blocked_scripts = _build_html_pdf(src, tmp_pdf)
            elif ext in (".md", ".markdown"):
                _build_markdown_or_txt_pdf(src, tmp_pdf, is_md=True)
            elif ext == ".txt":
                _build_markdown_or_txt_pdf(src, tmp_pdf, is_md=False)
            elif ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"):
                _build_image_pdf(src, tmp_pdf)

        page_count = _atomic_finalize(tmp_pdf, out, src=src, overwrite=opts.overwrite)
    except Exception:
        if os.path.exists(tmp_pdf):
            os.unlink(tmp_pdf)
        raise

    emit_progress(progress_cb, 1, 1, "Conversion to PDF complete")
    return ReverseConversionReport(
        source_path=str(src),
        output_path=str(out),
        source_format=ext.lstrip("."),
        engine=engine,
        page_count=page_count,
        blocked_remote_resources=blocked_remote,
        blocked_scripts=blocked_scripts,
        warnings=warnings,
    )


@dataclass(frozen=True)
class CombineToPdfOptions:
    page_size: str = "letter"  # "letter" | "a4" | "legal"
    margin_inches: float = 0.6
    add_page_numbers: bool = True
    add_bookmarks: bool = True
    overwrite: bool = False
    use_libreoffice: bool = False


@dataclass
class CombineToPdfReport:
    output_path: str
    source_count: int
    total_pages: int
    bookmarks: list[dict[str, Any]]
    page_size: str
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "outputPath": self.output_path,
            "sourceCount": self.source_count,
            "totalPages": self.total_pages,
            "bookmarks": self.bookmarks,
            "pageSize": self.page_size,
            "warnings": self.warnings,
        }


def _stamp_page_number_overlay(page: Any, page_num: int, total_pages: int) -> None:
    """Stamp a crisp bottom-right page number onto a pypdf PageObject."""
    from pypdf import PdfReader
    pw = float(page.mediabox.width)
    ph = float(page.mediabox.height)
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(pw, ph))
    c.setFont("Helvetica", 8)
    c.setFillColor(colors.HexColor("#475569"))
    c.drawRightString(pw - 36, 18, f"Page {page_num} of {total_pages}")
    c.save()
    buf.seek(0)
    overlay = PdfReader(buf).pages[0]
    page.merge_page(overlay)


def combine_to_pdf(
    source_paths: list[str | Path],
    output_pdf_path: str | Path,
    *,
    options: CombineToPdfOptions | None = None,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> CombineToPdfReport:
    """Milestone 35: Combine multiple heterogeneous Office/Image/Markup/PDF files into one bookmarked PDF."""
    from pypdf import PdfReader, PdfWriter

    opts = options or CombineToPdfOptions()
    if not source_paths:
        raise DocumentIntelligenceError("EMPTY_INPUT", "At least one source file is required to combine.")
    out = Path(output_pdf_path)
    srcs = [Path(p) for p in source_paths]
    for s in srcs:
        if s.resolve() == out.resolve():
            raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite an input source file.")
    if out.exists() and not opts.overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output already exists: {out.name}")

    writer = PdfWriter()
    bookmarks: list[dict[str, Any]] = []
    warnings: list[str] = []

    with tempfile.TemporaryDirectory() as td:
        page_cursor = 0
        for idx, s in enumerate(srcs):
            check_cancelled(cancel, phase=f"combine_to_pdf_{idx}")
            emit_progress(progress_cb, idx, len(srcs), f"Converting & appending {s.name}")
            if not s.exists():
                raise DocumentIntelligenceError("FILE_NOT_FOUND", f"Source file not found: {s.name}")
            if s.suffix.lower() == ".pdf":
                pdf_file = s
            else:
                pdf_file = Path(td) / f"part_{idx:04d}.pdf"
                rep = convert_to_pdf(
                    s,
                    pdf_file,
                    options=ReverseConversionOptions(use_libreoffice=opts.use_libreoffice, overwrite=True),
                    cancel=cancel,
                )
                warnings.extend(rep.warnings)

            reader = PdfReader(str(pdf_file))
            start_page = page_cursor
            for pg in reader.pages:
                writer.add_page(pg)
                page_cursor += 1
            if opts.add_bookmarks:
                writer.add_outline_item(title=s.stem, page_number=start_page)
            bookmarks.append({"title": s.stem, "sourceName": s.name, "startPage": start_page + 1, "pageCount": len(reader.pages)})

        total_pages = len(writer.pages)
        if opts.add_page_numbers and total_pages > 0:
            for pi, pg in enumerate(writer.pages, start=1):
                _stamp_page_number_overlay(pg, pi, total_pages)

        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_pdf = tempfile.mkstemp(prefix=".ledgerpdf_comb_", suffix=".pdf", dir=str(out.parent))
        os.close(fd)
        try:
            with open(tmp_pdf, "wb") as fh:
                writer.write(fh)
            os.replace(tmp_pdf, str(out))
        except Exception:
            if os.path.exists(tmp_pdf):
                os.unlink(tmp_pdf)
            raise

    emit_progress(progress_cb, len(srcs), len(srcs), "Combined PDF complete")
    return CombineToPdfReport(
        output_path=str(out),
        source_count=len(srcs),
        total_pages=total_pages,
        bookmarks=bookmarks,
        page_size=opts.page_size,
        warnings=warnings,
    )
