"""Milestone 6: Enterprise PDF to Excel (.xlsx) Exporter.

Supports 4 conversion profiles (`exact_appearance`, `editable_accounting`,
`clean_analysis`, `evidence_linked`), 5 sheet layout modes, real typed numeric/
currency/percent/date Excel cells, accounting formatting (double-underline totals,
hierarchical indentation, merged headers, frozen panes, autofilter, print setup),
optional separated check formulas (never overwriting observed PDF numbers),
Reconciliation & Source Provenance sheets, strict Excel formula-injection
sanitization, and collision-safe atomic output writes.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import date
from decimal import MAX_PREC, Context, Decimal
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import (
    CancelToken,
    DocumentIntelligenceError,
    ProgressCallback,
    check_cancelled,
    emit_progress,
)
from .analyzer import AnalysisOptions, analyze_pdf
from .financial import (
    FinancialAnalysisResult,
    parse_date_string,
    parse_financial_amount,
    validate_financial_tables,
)
from .tables import ExtractedTable, extract_tables

EXCEL_PROFILES = (
    "exact_appearance",
    "editable_accounting",
    "clean_analysis",
    "normalized_transactions",
    "evidence_linked",
    "prior_year_comparison",
    "reconciliation_review",
    "client_facing",
)
EXCEL_LAYOUT_MODES = (
    "one_sheet_per_table",
    "one_sheet_per_page",
    "single_sheet_document",
    "joined_multipage",
    "multi_document_batch",
)

_FORMULA_INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_INVALID_SHEET_CHARS = re.compile(r"[\[\]\:\*\?\/\\]")


def sanitize_excel_text(value: str) -> str:
    """Prevent CSV/Excel formula injection on untrusted extracted text cells."""
    if not value:
        return value
    if value[0] in _FORMULA_INJECTION_PREFIXES:
        return "'" + value
    return value


def _safe_sheet_title(raw: str, existing: set[str]) -> str:
    cleaned = _INVALID_SHEET_CHARS.sub("_", raw).strip() or "Sheet"
    base = cleaned[:28]
    candidate = base
    n = 2
    while candidate in existing:
        candidate = f"{base[:25]}_{n}"
        n += 1
    existing.add(candidate)
    return candidate


@dataclass(frozen=True)
class ExcelExportOptions:
    profile: str = "editable_accounting"  # exact_appearance | editable_accounting | clean_analysis | evidence_linked
    layout_mode: str = "one_sheet_per_table"
    include_formulas: bool = False  # Adds separate check column/row without altering observed PDF cells
    include_reconciliation_sheet: bool = True
    include_provenance_sheet: bool = False  # Auto-enabled for evidence_linked
    include_confidence_columns: bool = False  # Adds Confidence & Review Flag columns without altering data columns
    enable_row_grouping: bool = True  # Collapsible Excel outline grouping for indented detail rows
    deduplicate_repeated_headers: bool = True  # Removes repeated header rows in stitched multi-page tables
    streaming_row_threshold: int = 5000  # Threshold for write_only streaming workbook helper
    overwrite: bool = False
    pages: list[int] | None = None


@dataclass
class ExcelExportReport:
    output_path: str
    profile: str
    layout_mode: str
    sheet_names: list[str]
    table_count: int
    cell_count: int
    numeric_cell_count: int
    sanitized_formula_cells: int
    discrepancy_count: int
    row_groups_created: int = 0
    repeated_headers_removed: int = 0
    streaming_mode_used: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "outputPath": self.output_path,
            "profile": self.profile,
            "layoutMode": self.layout_mode,
            "sheetNames": self.sheet_names,
            "tableCount": self.table_count,
            "cellCount": self.cell_count,
            "numericCellCount": self.numeric_cell_count,
            "sanitizedFormulaCells": self.sanitized_formula_cells,
            "discrepancyCount": self.discrepancy_count,
            "rowGroupsCreated": self.row_groups_created,
            "repeatedHeadersRemoved": self.repeated_headers_removed,
            "streamingModeUsed": self.streaming_mode_used,
            "warnings": self.warnings,
        }


def _atomic_save_workbook(wb: openpyxl.Workbook, out_path: Path, *, overwrite: bool, source_paths: list[Path]) -> None:
    resolved_out = out_path.resolve()
    for sp in source_paths:
        if sp.resolve() == resolved_out:
            raise DocumentIntelligenceError("ORIGINAL_PROTECTED", "Refusing to overwrite original source document.")
    if out_path.exists() and not overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output file already exists: {out_path.name}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ledgerpdf_xlsx_", suffix=".xlsx", dir=str(out_path.parent))
    os.close(fd)
    try:
        wb.save(tmp_name)
        os.replace(tmp_name, str(out_path))
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _deduplicate_repeated_table_headers(table: ExtractedTable) -> tuple[ExtractedTable, int]:
    """Remove duplicate repeated header rows inside a stitched multi-page table."""
    if not table.header_rows or table.row_count <= 2:
        return table, 0
    hdr_row_idx = min(table.header_rows)
    hdr_sig = tuple(
        c.text.strip().lower()
        for c in sorted((c for c in table.cells if c.row == hdr_row_idx), key=lambda x: x.col)
    )
    if not any(hdr_sig):
        return table, 0

    rows_by_idx: dict[int, list[Any]] = {}
    for c in table.cells:
        rows_by_idx.setdefault(c.row, []).append(c)

    drop_rows: set[int] = set()
    for r_i, r_cells in sorted(rows_by_idx.items()):
        if r_i <= max(table.header_rows):
            continue
        sig = tuple(c.text.strip().lower() for c in sorted(r_cells, key=lambda x: x.col))
        if sig == hdr_sig:
            drop_rows.add(r_i)

    if not drop_rows:
        return table, 0

    from dataclasses import replace as dc_replace
    new_cells = []
    row_map: dict[int, int] = {}
    next_r = 0
    for old_r in range(table.row_count):
        if old_r in drop_rows:
            continue
        row_map[old_r] = next_r
        next_r += 1
    for c in table.cells:
        if c.row in drop_rows:
            continue
        new_cells.append(dc_replace(c, row=row_map[c.row]))

    cleaned = dc_replace(
        table,
        row_count=next_r,
        cells=new_cells,
        header_rows=[row_map[h] for h in table.header_rows if h in row_map],
    )
    return cleaned, len(drop_rows)


def export_large_table_streaming(
    rows: list[list[Any]],
    output_path: str | Path,
    *,
    sheet_title: str = "Large_Table",
    overwrite: bool = False,
) -> ExcelExportReport:
    """Milestone 32: Low-memory write-only streaming .xlsx export for >5,000-row schedules."""
    out = Path(output_path)
    if out.exists() and not overwrite:
        raise DocumentIntelligenceError("OUTPUT_EXISTS", f"Output file already exists: {out.name}")
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet(title=sheet_title[:31])
    total_cells = 0
    numeric_cells = 0
    sanitized_cells = 0
    for r_idx, row in enumerate(rows):
        out_row = []
        for val in row:
            total_cells += 1
            if r_idx == 0 or val is None:
                s = "" if val is None else str(val)
                safe = sanitize_excel_text(s)
                if safe != s:
                    sanitized_cells += 1
                out_row.append(safe)
            elif isinstance(val, (int, float)):
                numeric_cells += 1
                out_row.append(val)
            else:
                s = str(val).strip()
                pa = parse_financial_amount(s)
                if pa.amount is not None and pa.state in ("verified_positive", "verified_negative", "verified_zero"):
                    numeric_cells += 1
                    out_row.append(float(pa.amount))
                else:
                    safe = sanitize_excel_text(s)
                    if safe != s:
                        sanitized_cells += 1
                    out_row.append(safe)
        ws.append(out_row)

    _atomic_save_workbook(wb, out, overwrite=overwrite, source_paths=[])
    return ExcelExportReport(
        output_path=str(out),
        profile="clean_analysis",
        layout_mode="single_sheet_document",
        sheet_names=[sheet_title[:31]],
        table_count=1,
        cell_count=total_cells,
        numeric_cell_count=numeric_cells,
        sanitized_formula_cells=sanitized_cells,
        discrepancy_count=0,
        streaming_mode_used=True,
    )


def _write_table_to_sheet(
    ws: Any,
    table: ExtractedTable,
    *,
    start_row: int,
    options: ExcelExportOptions,
    provenance_rows: list[list[Any]],
    doc_label: str,
    imprecise: list[str] | None = None,
) -> tuple[int, int, int, int, int, int]:
    """Write a single ExtractedTable onto `ws` starting at 1-based `start_row`.

    Returns `(next_row, cells_written, numeric_written, sanitized_count, row_groups, repeated_hdrs_removed)`.
    """
    repeated_removed = 0
    if options.deduplicate_repeated_headers:
        table, repeated_removed = _deduplicate_repeated_table_headers(table)

    thin = Side(style="thin", color="CBD5E1")
    med_top = Side(style="thin", color="0F172A")
    double_bot = Side(style="double", color="0F172A")

    hdr_fill = PatternFill("solid", fgColor="1E293B" if options.profile != "clean_analysis" else "E2E8F0")
    hdr_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF" if options.profile != "clean_analysis" else "0F172A")
    sub_fill = PatternFill("solid", fgColor="F8FAFC")
    tot_fill = PatternFill("solid", fgColor="EFF6FF")
    body_font = Font(name="Calibri", size=10, color="0F172A")
    bold_font = Font(name="Calibri", size=10, bold=True, color="0F172A")

    cells_written = 0
    numeric_written = 0
    sanitized = 0
    col_widths: dict[int, int] = {}

    merge_ranges: list[tuple[int, int, int, int]] = []
    numeric_cols_seen: set[int] = set()
    row_confidences: dict[int, list[float]] = {}
    row_indents: dict[int, int] = {}

    for cell in table.cells:
        r = start_row + cell.row
        c = 1 + cell.col
        ws_cell = ws.cell(row=r, column=c)
        raw = cell.text.strip()

        if cell.col == 0:
            row_indents[r] = cell.indent_level
        if cell.source_ref:
            row_confidences.setdefault(r, []).append(cell.source_ref.confidence)

        if cell.is_header or not raw:
            safe_txt = sanitize_excel_text(raw)
            if safe_txt != raw:
                sanitized += 1
            ws_cell.value = safe_txt
        else:
            iso_date = parse_date_string(raw) if cell.data_type == "date" else None
            if iso_date:
                y, m, d = (int(p) for p in iso_date.split("-"))
                ws_cell.value = date(y, m, d)
                ws_cell.number_format = "yyyy-mm-dd"
            else:
                pa = parse_financial_amount(raw)
                figure = pa.amount if pa.state in ("verified_positive", "verified_negative", "verified_zero") else None
                if figure is not None and pa.is_percent:
                    figure = figure.scaleb(-2, Context(prec=MAX_PREC))
                # Excel keeps 15 significant digits. A longer figure stays text, with every digit.
                if figure is not None and Decimal(format(float(figure), ".15g")) != figure:
                    figure = None
                    if imprecise is not None:
                        imprecise.append(f"{ws.title}!{get_column_letter(c)}{r}")
                if figure is not None:
                    numeric_written += 1
                    numeric_cols_seen.add(c)
                    # Show the decimals the page prints, and never fewer than cents.
                    fraction = "." + "0" * min(30, max(2, -int(pa.amount.as_tuple().exponent)))
                    ws_cell.value = float(figure)
                    if pa.is_percent:
                        ws_cell.number_format = f"0{fraction}%"
                    elif pa.currency == "USD" or "$" in raw:
                        ws_cell.number_format = f"$#,##0{fraction};($#,##0{fraction});\"-\""
                    else:
                        ws_cell.number_format = f"#,##0{fraction};(#,##0{fraction});\"-\""
                else:
                    safe_txt = sanitize_excel_text(raw)
                    if safe_txt != raw:
                        sanitized += 1
                    ws_cell.value = safe_txt

        cells_written += 1
        col_widths[c] = max(col_widths.get(c, 10), min(52, len(raw) + 4 + cell.indent_level * 2))

        if cell.is_header:
            ws_cell.font = hdr_font
            ws_cell.fill = hdr_fill
            ws_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if options.profile != "clean_analysis":
                ws_cell.border = Border(left=thin, right=thin, top=thin, bottom=med_top)
        elif cell.row_role == "grand_total":
            ws_cell.font = bold_font
            if options.profile != "clean_analysis":
                ws_cell.fill = tot_fill
                ws_cell.border = Border(top=med_top, bottom=double_bot)
            ws_cell.alignment = Alignment(horizontal=cell.alignment, vertical="center", indent=cell.indent_level)
        elif cell.row_role == "subtotal":
            ws_cell.font = bold_font
            if options.profile != "clean_analysis":
                ws_cell.fill = sub_fill
                ws_cell.border = Border(top=thin, bottom=med_top)
            ws_cell.alignment = Alignment(horizontal=cell.alignment, vertical="center", indent=cell.indent_level)
        else:
            ws_cell.font = bold_font if cell.row_role == "section_header" else body_font
            if options.profile == "exact_appearance":
                ws_cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
            ws_cell.alignment = Alignment(
                horizontal=cell.alignment,
                vertical="center",
                indent=cell.indent_level if cell.col == 0 else 0,
                wrap_text=("\n" in raw),
            )

        if cell.row_span > 1 or cell.col_span > 1:
            merge_ranges.append((r, c, r + cell.row_span - 1, c + cell.col_span - 1))

        if cell.source_ref and raw:
            provenance_rows.append([
                doc_label,
                ws.title,
                f"{get_column_letter(c)}{r}",
                table.table_id,
                cell.source_ref.page_number,
                str(cell.source_ref.box.to_list()),
                cell.source_ref.provenance,
                round(cell.source_ref.confidence, 4),
                cell.source_ref.file_sha256[:16],
            ])

    # Optional Confidence & Review Flag columns (Milestone 32)
    extra_cols = 0
    if options.include_confidence_columns:
        conf_col = table.col_count + 1
        flag_col = table.col_count + 2
        extra_cols = 2
        hdr_r = start_row + (min(table.header_rows) if table.header_rows else 0)
        for col_i, title in ((conf_col, "Row Confidence"), (flag_col, "Review Flag")):
            hc = ws.cell(row=hdr_r, column=col_i, value=title)
            hc.font = hdr_font
            hc.fill = hdr_fill
            col_widths[col_i] = 16
        for r_i in range(start_row, start_row + table.row_count):
            if r_i == hdr_r:
                continue
            confs = row_confidences.get(r_i, [])
            min_conf = min(confs) if confs else 1.0
            cc = ws.cell(row=r_i, column=conf_col, value=round(min_conf, 4))
            cc.number_format = "0.0%"
            ws.cell(row=r_i, column=flag_col, value="NEEDS_REVIEW" if min_conf < 0.85 else "OK")

    if options.profile != "clean_analysis":
        for r0, c0, r1, c1 in merge_ranges:
            ws.merge_cells(start_row=r0, start_column=c0, end_row=r1, end_column=c1)

    end_row = start_row + table.row_count - 1

    # Hierarchical collapsible Excel row grouping for indented detail rows (Milestone 32)
    row_groups_created = 0
    if options.enable_row_grouping and options.profile != "clean_analysis":
        grp_start: int | None = None
        for r_i in range(start_row, end_row + 1):
            if row_indents.get(r_i, 0) > 0:
                if grp_start is None:
                    grp_start = r_i
            else:
                if grp_start is not None:
                    ws.row_dimensions.group(grp_start, r_i - 1, outline_level=1, hidden=False)
                    row_groups_created += 1
                    grp_start = None
        if grp_start is not None:
            ws.row_dimensions.group(grp_start, end_row, outline_level=1, hidden=False)
            row_groups_created += 1

    # Optional separate Excel verification formula row (NEVER overwrites observed PDF amounts!)
    if options.include_formulas and numeric_cols_seen and table.row_count >= 2:
        check_row = end_row + 1
        ws.cell(row=check_row, column=1, value="Engine Formula Check (SUM of detail rows)").font = Font(
            name="Calibri", size=9, italic=True, color="1D4ED8"
        )
        first_data = start_row + (max(table.header_rows) + 1 if table.header_rows else 1)
        last_detail = end_row
        last_row_cells = [c for c in table.cells if c.row == table.row_count - 1]
        if any(c.row_role == "grand_total" for c in last_row_cells) and last_detail > first_data:
            last_detail -= 1
        for nc in sorted(numeric_cols_seen):
            col_ltr = get_column_letter(nc)
            fcell = ws.cell(row=check_row, column=nc, value=f"=SUM({col_ltr}{first_data}:{col_ltr}{last_detail})")
            fcell.font = Font(name="Calibri", size=9, italic=True, color="1D4ED8")
            fcell.number_format = "#,##0.00;(#,##0.00);\"-\""
        end_row = check_row

    for col_idx, width in col_widths.items():
        ltr = get_column_letter(col_idx)
        prev = ws.column_dimensions[ltr].width or 0
        ws.column_dimensions[ltr].width = max(prev, float(width))

    for r_i in range(start_row, end_row + 1):
        ws.row_dimensions[r_i].height = 20 if r_i == start_row else 18

    if start_row == 1:
        freeze_r = (max(table.header_rows) + 2) if table.header_rows else 2
        ws.freeze_panes = f"A{freeze_r}"
        ws.auto_filter.ref = f"A1:{get_column_letter(max(1, table.col_count + extra_cols))}{end_row}"
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE if (table.col_count + extra_cols) >= 5 else ws.ORIENTATION_PORTRAIT
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.print_title_rows = f"1:{max(1, len(table.header_rows))}"

    return end_row + 2, cells_written, numeric_written, sanitized, row_groups_created, repeated_removed


def export_pdf_to_excel(
    pdf_paths: str | Path | list[str | Path],
    output_path: str | Path,
    *,
    options: ExcelExportOptions | None = None,
    cancel: CancelToken = None,
    progress_cb: ProgressCallback = None,
) -> ExcelExportReport:
    """Convert one or more PDFs into an enterprise-grade editable Excel workbook."""
    opts = options or ExcelExportOptions()
    if opts.profile not in EXCEL_PROFILES:
        raise DocumentIntelligenceError("INVALID_PROFILE", f"Unsupported Excel profile '{opts.profile}'.")
    if opts.layout_mode not in EXCEL_LAYOUT_MODES:
        raise DocumentIntelligenceError("INVALID_LAYOUT", f"Unsupported Excel layout_mode '{opts.layout_mode}'.")

    paths = [Path(pdf_paths)] if isinstance(pdf_paths, (str, Path)) else [Path(p) for p in pdf_paths]
    if not paths:
        raise DocumentIntelligenceError("EMPTY_INPUT", "At least one source PDF is required.")

    wb = openpyxl.Workbook()
    default_ws = wb.active
    used_names: set[str] = set()
    provenance_rows: list[list[Any]] = []
    all_fin_results: list[tuple[str, FinancialAnalysisResult]] = []

    total_tables = 0
    total_cells = 0
    total_numeric = 0
    total_sanitized = 0
    total_groups = 0
    total_rep_hdrs = 0
    warnings: list[str] = []
    imprecise: list[str] = []

    single_sheet_ws = None
    single_sheet_next_row = 1

    for idx, src_path in enumerate(paths):
        check_cancelled(cancel, phase=f"excel_export_{src_path.name}")
        emit_progress(progress_cb, idx, len(paths), f"Converting {src_path.name} to Excel")

        model = analyze_pdf(
            str(src_path),
            options=AnalysisOptions(
                page_indices=tuple(opts.pages) if opts.pages is not None else None,
                detect_handwriting=False,
            ),
            cancel=cancel,
        )
        join_mp = opts.layout_mode in ("joined_multipage", "one_sheet_per_table", "single_sheet_document", "multi_document_batch")
        tbl_res = extract_tables(src_path, doc_model=model, pages=opts.pages, join_multipage=join_mp, cancel=cancel)
        full_text = "\n".join(ln.text for p in model.pages for ln in p.lines)
        fin_res = validate_financial_tables(tbl_res.tables, full_text=full_text, file_sha256=model.file_sha256)
        all_fin_results.append((src_path.name, fin_res))

        if not tbl_res.tables:
            warnings.append(f"No structured tables detected in {src_path.name}; exported text fallback sheet.")
            ws = wb.create_sheet(title=_safe_sheet_title(f"{src_path.stem}_Text", used_names))
            ws.cell(row=1, column=1, value="Page").font = Font(bold=True)
            ws.cell(row=1, column=2, value="Extracted Line").font = Font(bold=True)
            r_idx = 2
            for page in model.pages:
                for ln in page.lines:
                    ws.cell(row=r_idx, column=1, value=page.page_number)
                    ws.cell(row=r_idx, column=2, value=sanitize_excel_text(ln.text))
                    r_idx += 1
            continue

        total_tables += len(tbl_res.tables)

        if opts.layout_mode in ("single_sheet_document", "multi_document_batch"):
            if single_sheet_ws is None:
                single_sheet_ws = wb.create_sheet(title=_safe_sheet_title("Extracted_Tables", used_names))
            for t in tbl_res.tables:
                single_sheet_ws.cell(row=single_sheet_next_row, column=1, value=f"{src_path.name} — {t.table_id}").font = Font(bold=True)
                single_sheet_next_row, cw, nw, san, grp, rh = _write_table_to_sheet(
                    single_sheet_ws, t, start_row=single_sheet_next_row + 1, options=opts, provenance_rows=provenance_rows, doc_label=src_path.name, imprecise=imprecise
                )
                total_cells += cw
                total_numeric += nw
                total_sanitized += san
                total_groups += grp
                total_rep_hdrs += rh
        elif opts.layout_mode == "one_sheet_per_page":
            by_page: dict[int, list[ExtractedTable]] = {}
            for t in tbl_res.tables:
                by_page.setdefault(t.page_index, []).append(t)
            for p_idx, p_tables in sorted(by_page.items()):
                ws = wb.create_sheet(title=_safe_sheet_title(f"Page_{p_idx + 1}", used_names))
                r_cursor = 1
                for t in p_tables:
                    r_cursor, cw, nw, san, grp, rh = _write_table_to_sheet(
                        ws, t, start_row=r_cursor, options=opts, provenance_rows=provenance_rows, doc_label=src_path.name, imprecise=imprecise
                    )
                    total_cells += cw
                    total_numeric += nw
                    total_sanitized += san
                    total_groups += grp
                    total_rep_hdrs += rh
        else:
            for t_i, t in enumerate(tbl_res.tables, start=1):
                title = f"{src_path.stem[:14]}_T{t_i}" if len(paths) > 1 else f"Table_{t_i}_P{t.page_index + 1}"
                ws = wb.create_sheet(title=_safe_sheet_title(title, used_names))
                _, cw, nw, san, grp, rh = _write_table_to_sheet(
                    ws, t, start_row=1, options=opts, provenance_rows=provenance_rows, doc_label=src_path.name, imprecise=imprecise
                )
                total_cells += cw
                total_numeric += nw
                total_sanitized += san
                total_groups += grp
                total_rep_hdrs += rh

    if imprecise:
        shown = ", ".join(imprecise[:5]) + (", and more" if len(imprecise) > 5 else "")
        warnings.append(
            f"{len(imprecise)} figure(s) have more digits than Excel can hold and were kept as text: {shown}. "
            "Excel sums skip them."
        )
    total_discrepancies = sum(len(fr.discrepancies) for _, fr in all_fin_results)
    if opts.profile == "prior_year_comparison":
        ws_var = wb.create_sheet(title=_safe_sheet_title("Prior_Year_Comparison", used_names))
        var_headers = ["Source Sheet", "Account", "Prior Period", "Current Period", "Variance ($)", "Variance (%)"]
        for ci, h in enumerate(var_headers, start=1):
            c_hdr = ws_var.cell(row=1, column=ci, value=h)
            c_hdr.font = Font(bold=True, color="FFFFFF")
            c_hdr.fill = PatternFill("solid", fgColor="1E3A8A")
        vr = 2
        for sname in list(wb.sheetnames):
            if sname in ("Prior_Year_Comparison", "Reconciliation", "Source_Provenance", "Sheet"):
                continue
            src_ws = wb[sname]
            if src_ws.max_column >= 3 and src_ws.max_row >= 2:
                for r_i in range(2, src_ws.max_row + 1):
                    lbl = src_ws.cell(row=r_i, column=1).value
                    v_prior = src_ws.cell(row=r_i, column=2).value
                    v_curr = src_ws.cell(row=r_i, column=3).value
                    if isinstance(v_prior, (int, float)) and isinstance(v_curr, (int, float)):
                        ws_var.cell(row=vr, column=1, value=sname)
                        ws_var.cell(row=vr, column=2, value=sanitize_excel_text(str(lbl or "")))
                        ws_var.cell(row=vr, column=3, value=v_prior).number_format = "#,##0.00;(#,##0.00);\"-\""
                        ws_var.cell(row=vr, column=4, value=v_curr).number_format = "#,##0.00;(#,##0.00);\"-\""
                        ws_var.cell(row=vr, column=5, value=f"=D{vr}-C{vr}").number_format = "#,##0.00;(#,##0.00);\"-\""
                        ws_var.cell(row=vr, column=6, value=f"=IF(C{vr}=0,0,(D{vr}-C{vr})/ABS(C{vr}))").number_format = "0.0%"
                        vr += 1
        ws_var.freeze_panes = "A2"

    is_client_facing = opts.profile == "client_facing"

    if (not is_client_facing) and (
        opts.include_reconciliation_sheet or opts.profile in ("editable_accounting", "evidence_linked", "reconciliation_review")
    ):
        ws_rec = wb.create_sheet(title=_safe_sheet_title("Reconciliation", used_names))
        rec_headers = ["Document", "Check Type", "Severity", "Status", "Table ID", "Expected", "Observed", "Difference", "Summary", "Methodology"]
        for ci, h in enumerate(rec_headers, start=1):
            cell = ws_rec.cell(row=1, column=ci, value=h)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1E293B")
        rr = 2
        for doc_name, fr in all_fin_results:
            for d in fr.discrepancies:
                vals = [
                    doc_name,
                    d.check_type,
                    d.severity,
                    d.review_status,
                    d.table_id or "",
                    str(d.expected_amount) if d.expected_amount is not None else "",
                    str(d.observed_amount) if d.observed_amount is not None else "",
                    str(d.difference) if d.difference is not None else "",
                    sanitize_excel_text(d.summary),
                    d.methodology,
                ]
                for ci, v in enumerate(vals, start=1):
                    ws_rec.cell(row=rr, column=ci, value=v)
                rr += 1
        ws_rec.freeze_panes = "A2"

    if (not is_client_facing) and (
        opts.include_provenance_sheet or opts.profile in ("evidence_linked", "reconciliation_review")
    ):
        ws_prov = wb.create_sheet(title=_safe_sheet_title("Source_Provenance", used_names))
        prov_headers = ["Document", "Sheet", "Cell", "Table ID", "Page", "Normalized BBox", "Provenance", "Confidence", "Source SHA-256"]
        for ci, h in enumerate(prov_headers, start=1):
            cell = ws_prov.cell(row=1, column=ci, value=h)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="0F172A")
        for rr, prow in enumerate(provenance_rows, start=2):
            for ci, v in enumerate(prow, start=1):
                ws_prov.cell(row=rr, column=ci, value=v)
        ws_prov.freeze_panes = "A2"

    if len(wb.sheetnames) > 1 and default_ws is not None:
        wb.remove(default_ws)

    # Apply commercial print setup & page layout; strip confidential metadata for client_facing profile
    for ws_item in wb.worksheets:
        ws_item.sheet_properties.pageSetUpPr.fitToPage = True
        ws_item.page_setup.fitToWidth = 1
        ws_item.page_setup.fitToHeight = 0
        if ws_item.max_column >= 5:
            ws_item.page_setup.orientation = ws_item.ORIENTATION_LANDSCAPE
        if ws_item.max_row >= 2 and ws_item.max_column >= 2:
            ws_item.auto_filter.ref = f"A1:{get_column_letter(ws_item.max_column)}{ws_item.max_row}"
        if is_client_facing:
            ws_item.views.sheetView[0].showGridLines = False

    if is_client_facing:
        wb.properties.creator = ""
        wb.properties.lastModifiedBy = ""
        wb.properties.comments = ""
        wb.properties.subject = ""
        wb.properties.keywords = ""

    out_path = Path(output_path)
    _atomic_save_workbook(wb, out_path, overwrite=opts.overwrite, source_paths=paths)
    emit_progress(progress_cb, len(paths), len(paths), "Excel export complete")

    return ExcelExportReport(
        output_path=str(out_path),
        profile=opts.profile,
        layout_mode=opts.layout_mode,
        sheet_names=list(wb.sheetnames),
        table_count=total_tables,
        cell_count=total_cells,
        numeric_cell_count=total_numeric,
        sanitized_formula_cells=total_sanitized,
        discrepancy_count=total_discrepancies,
        row_groups_created=total_groups,
        repeated_headers_removed=total_rep_hdrs,
        streaming_mode_used=False,
        warnings=warnings,
    )
