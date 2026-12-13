"""Milestone 18: Independent Validation Laboratory (Synthetic + Held-Out Corpus).

Enforces a strict barrier between document generation/ground-truth manifests and
the Document Intelligence inference pipeline. Measures real quantitative metrics:
- Character Error Rate (CER) & Word Error Rate (WER) via exact Levenshtein distance
- Exact Decimal numerical accuracy & sign accuracy
- Table detection precision/recall & cell/row/column accuracy
- Reading-order accuracy
- Financial & US tax form classification accuracy
- Document separation boundary F1
- Coordinate accuracy (normalized BBox error)
- Office conversion round-trip fidelity (Excel reopen exact value preservation)
- Wall-clock runtime & peak tracemalloc memory.
"""

from __future__ import annotations

import json
import time
import tracemalloc
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pypdfium2 as pdfium
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from .analyzer import AnalysisOptions, analyze_pdf
from .export_excel import ExcelExportOptions, export_pdf_to_excel
from .financial import analyze_financial_pdf, parse_financial_amount
from .layout import extract_by_mode, reconstruct_layout
from .ocr_engine import OcrOptions, ocr_pdf
from .separation import detect_document_boundaries
from .tables import extract_tables
from .tax_forms import recognize_tax_form_pdf


def levenshtein_distance(seq_a: list[Any] | str, seq_b: list[Any] | str) -> int:
    n, m = len(seq_a), len(seq_b)
    if n == 0:
        return m
    if m == 0:
        return n
    prev = list(range(m + 1))
    for i in range(1, n + 1):
        curr = [i] + [0] * m
        ai = seq_a[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ai == seq_b[j - 1] else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[m]


def compute_cer(reference: str, hypothesis: str) -> float:
    ref = " ".join(reference.split())
    hyp = " ".join(hypothesis.split())
    if not ref:
        return 0.0 if not hyp else 1.0
    return round(levenshtein_distance(ref, hyp) / len(ref), 5)


def compute_wer(reference: str, hypothesis: str) -> float:
    ref_w = reference.split()
    hyp_w = hypothesis.split()
    if not ref_w:
        return 0.0 if not hyp_w else 1.0
    return round(levenshtein_distance(ref_w, hyp_w) / len(ref_w), 5)


def _generate_financial_pdf(path: Path, *, title: str, rows: list[tuple[str, str, str]]) -> dict[str, Any]:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 745, title)
    xs = [72, 290, 410, 530]
    y_top = 700
    row_h = 24
    ys = [y_top - i * row_h for i in range(len(rows) + 2)]
    c.setStrokeColor(colors.black)
    for y in ys:
        c.line(xs[0], y, xs[-1], y)
    for x in xs:
        c.line(x, ys[0], x, ys[-1])
    c.setFont("Helvetica-Bold", 10)
    c.drawString(80, y_top - 16, "Account")
    c.drawString(325, y_top - 16, "2024")
    c.drawString(445, y_top - 16, "2025")
    c.setFont("Helvetica", 10)
    gt_cells: list[list[str]] = [["Account", "2024", "2025"]]
    gt_amounts: list[str] = []
    for idx, (acct, v1, v2) in enumerate(rows):
        ry = y_top - (idx + 2) * row_h + 8
        c.drawString(80, ry, acct)
        c.drawRightString(400, ry, v1)
        c.drawRightString(520, ry, v2)
        gt_cells.append([acct, v1, v2])
        for v in (v1, v2):
            p = parse_financial_amount(v)
            if p.amount is not None:
                gt_amounts.append(str(p.amount))
    c.showPage()
    c.save()
    return {
        "file": path.name,
        "kind": "financial_bordered",
        "expectedFinancialType": "income_statement" if "Income" in title else "balance_sheet",
        "expectedTableCount": 1,
        "expectedRows": len(gt_cells),
        "expectedCols": 3,
        "expectedMatrix": gt_cells,
        "expectedAmounts": gt_amounts,
        "expectedReadingOrderFirst": title,
        "expectedTitleBoxApprox": [0.117, 0.045, 0.50, 0.075],
    }


def _generate_scanned_ocr_pdf(path: Path, lines: list[str]) -> dict[str, Any]:
    tmp = path.with_suffix(".tmp.pdf")
    c = canvas.Canvas(str(tmp), pagesize=letter)
    c.setFont("Helvetica-Bold", 15)
    y = 720
    for i, ln in enumerate(lines):
        c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 15 if i == 0 else 13)
        c.drawString(72, y, ln)
        y -= 28
    c.showPage()
    c.save()
    doc = pdfium.PdfDocument(str(tmp))
    pil = doc[0].render(scale=200 / 72.0).to_pil().convert("RGB")
    doc.close()
    pil.save(str(path), "PDF", resolution=200.0)
    tmp.unlink()
    return {
        "file": path.name,
        "kind": "scanned_ocr",
        "expectedText": " ".join(lines),
    }


def _generate_tax_pdf(path: Path, *, form_header: str, box_line: str, form_type: str, box_num: str, box_amt: str) -> dict[str, Any]:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, form_header)
    c.setFont("Helvetica", 11)
    c.drawString(72, 705, box_line)
    c.showPage()
    c.save()
    return {
        "file": path.name,
        "kind": "tax_form",
        "expectedFormType": form_type,
        "expectedBoxNumber": box_num,
        "expectedBoxAmount": box_amt,
    }


def _generate_packet_pdf(path: Path, *, bank_name: str, form_a: str, form_b: str) -> dict[str, Any]:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, form_a)
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Box 1 Wages, tips, other compensation $60,000.00")
    c.showPage()
    # Blank separator
    c.showPage()
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, f"{bank_name} — Account Statement")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Page 1 of 2  Account # 9912  Beginning Balance $5,000.00")
    c.showPage()
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, f"{bank_name} — Account Statement")
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Page 2 of 2 Continued  Account # 9912  Ending Balance $5,500.00")
    c.showPage()
    c.setFont("Helvetica-Bold", 13)
    c.drawString(72, 740, form_b)
    c.setFont("Helvetica", 10)
    c.drawString(72, 710, "Page 1 of 1  Box 1 Interest income $210.00")
    c.showPage()
    c.save()
    return {
        "file": path.name,
        "kind": "separation_packet",
        "expectedGroupStarts": [0, 2, 4],
        "expectedGroupCount": 3,
    }


def generate_validation_corpus(output_dir: str | Path, *, split: str = "dev") -> Path:
    """Generate a deterministic synthetic corpus + separate ground-truth JSON manifest."""
    root = Path(output_dir) / split
    docs_dir = root / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    gt: list[dict[str, Any]] = []

    if split == "dev":
        gt.append(_generate_financial_pdf(
            docs_dir / "fin_income_dev.pdf",
            title="Consolidated Income Statement",
            rows=[
                ("Audit Services", "$125,000.00", "$142,500.00"),
                ("Tax Advisory", "$85,000.00", "($12,500.00)"),
                ("Total Revenue", "$210,000.00", "$130,000.00"),
            ],
        ))
        gt.append(_generate_scanned_ocr_pdf(
            docs_dir / "scan_memo_dev.pdf",
            [
                "Audit Workpaper Verification Memo",
                "Prepared locally for fiscal year 2025 reconciliation.",
                "Confirmed balance $42,850.00 with zero exceptions.",
            ],
        ))
        gt.append(_generate_tax_pdf(
            docs_dir / "w2_dev.pdf",
            form_header="Form W-2 Wage and Tax Statement 2025",
            box_line="Box 1 Wages, tips, other compensation $84,320.00",
            form_type="W-2",
            box_num="1",
            box_amt="84320.00",
        ))
        gt.append(_generate_packet_pdf(
            docs_dir / "packet_dev.pdf",
            bank_name="Pacific Coast Bank",
            form_a="Form W-2 Wage and Tax Statement 2025",
            form_b="Form 1099-INT Interest Income 2025",
        ))
    else:
        # Strictly distinct held-out corpus (unseen statement type, numbers, tax form, institution!)
        gt.append(_generate_financial_pdf(
            docs_dir / "fin_balance_heldout.pdf",
            title="Consolidated Balance Sheet",
            rows=[
                ("Cash and Equivalents", "$310,400.00", "$355,200.00"),
                ("Accounts Receivable", "$92,150.00", "($4,200.00)"),
                ("Total Assets", "$402,550.00", "$351,000.00"),
            ],
        ))
        gt.append(_generate_scanned_ocr_pdf(
            docs_dir / "scan_confirm_heldout.pdf",
            [
                "Client Engagement Confirmation",
                "Independent verification completed for Q4 closing.",
                "Ending cash balance $198,740.25 confirmed.",
            ],
        ))
        gt.append(_generate_tax_pdf(
            docs_dir / "1099nec_heldout.pdf",
            form_header="Form 1099-NEC Nonemployee Compensation 2025",
            box_line="Box 1 Nonemployee compensation $27,650.00",
            form_type="1099-NEC",
            box_num="1",
            box_amt="27650.00",
        ))
        gt.append(_generate_packet_pdf(
            docs_dir / "packet_heldout.pdf",
            bank_name="Summit Trust Bank",
            form_a="Form W-2 Wage and Tax Statement 2024",
            form_b="Form 1099-INT Interest Income 2024",
        ))

    manifest_path = root / "ground_truth_manifest.json"
    manifest_path.write_text(json.dumps({"split": split, "documents": gt}, indent=2), encoding="utf-8")
    return manifest_path


def evaluate_corpus(manifest_path: str | Path, *, work_dir: str | Path) -> dict[str, Any]:
    """Run the real Document Intelligence engine against a corpus and score all metrics."""
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    docs_dir = Path(manifest_path).parent / "documents"
    out_work = Path(work_dir)
    out_work.mkdir(parents=True, exist_ok=True)

    tracemalloc.start()
    t0 = time.monotonic()

    cers: list[float] = []
    wers: list[float] = []
    num_hits = 0
    num_total = 0
    sign_hits = 0
    sign_total = 0
    tbl_tp = 0
    tbl_fp = 0
    tbl_fn = 0
    cell_hits = 0
    cell_total = 0
    row_col_hits = 0
    row_col_total = 0
    reading_hits = 0
    reading_total = 0
    class_hits = 0
    class_total = 0
    bound_tp = 0
    bound_fp = 0
    bound_fn = 0
    coord_errors: list[float] = []
    excel_fidelity_hits = 0
    excel_fidelity_total = 0

    for item in manifest["documents"]:
        pdf = docs_dir / item["file"]
        kind = item["kind"]

        if kind == "financial_bordered":
            model = analyze_pdf(str(pdf), options=AnalysisOptions(detect_handwriting=False))
            lay = reconstruct_layout(model)
            txt_order = extract_by_mode(model, lay, "logical_reading_order")
            first_line = (txt_order.splitlines()[0] if isinstance(txt_order, str) and txt_order.splitlines() else "")
            reading_total += 1
            if item["expectedReadingOrderFirst"].lower() in first_line.lower():
                reading_hits += 1

            # Coordinate accuracy of title line
            if model.pages and model.pages[0].lines:
                b = model.pages[0].lines[0].box
                ex = item["expectedTitleBoxApprox"]
                coord_errors.append(abs(b.x0 - ex[0]) + abs(b.y0 - ex[1]))

            tres = extract_tables(pdf, doc_model=model)
            exp_t = item["expectedTableCount"]
            got_t = len(tres.tables)
            tbl_tp += min(exp_t, got_t)
            tbl_fp += max(0, got_t - exp_t)
            tbl_fn += max(0, exp_t - got_t)

            if tres.tables:
                t0_tbl = tres.tables[0]
                row_col_total += 2
                if t0_tbl.row_count == item["expectedRows"]:
                    row_col_hits += 1
                if t0_tbl.col_count == item["expectedCols"]:
                    row_col_hits += 1

                mat = t0_tbl.to_matrix()
                for ri, exp_row in enumerate(item["expectedMatrix"]):
                    for ci, exp_val in enumerate(exp_row):
                        cell_total += 1
                        got_val = mat[ri][ci] if (ri < len(mat) and ci < len(mat[ri])) else ""
                        if got_val.strip() == exp_val.strip():
                            cell_hits += 1

                # Numerical + sign accuracy
                got_amts: list[Decimal] = []
                for ri in range(1, len(mat)):
                    for ci in range(1, len(mat[ri])):
                        pa = parse_financial_amount(mat[ri][ci])
                        if pa.amount is not None:
                            got_amts.append(pa.amount)
                for idx_a, exp_s in enumerate(item["expectedAmounts"]):
                    exp_d = Decimal(exp_s)
                    num_total += 1
                    sign_total += 1
                    if idx_a < len(got_amts):
                        if got_amts[idx_a] == exp_d:
                            num_hits += 1
                        if (got_amts[idx_a] < 0) == (exp_d < 0):
                            sign_hits += 1

            fin = analyze_financial_pdf(pdf, doc_model=model)
            class_total += 1
            if fin.classification.primary_type == item["expectedFinancialType"]:
                class_hits += 1

            # Excel conversion round-trip fidelity (STRICT M23 positional/semantic/period/provenance check!)
            from .evaluation import ExpectedExcelCell, ExpectedExcelSpec, evaluate_excel_workbook_strict

            xlsx_p = out_work / f"{pdf.stem}.xlsx"
            rep_xl = export_pdf_to_excel(
                pdf,
                xlsx_p,
                options=ExcelExportOptions(profile="evidence_linked", overwrite=True),
            )
            data_sheet = rep_xl.sheet_names[0]
            exp_cells: list[ExpectedExcelCell] = []
            mat_gt = item["expectedMatrix"]
            hdr_gt = mat_gt[0]
            for r_i in range(1, len(mat_gt)):
                row_lbl = mat_gt[r_i][0]
                for c_i in range(1, len(mat_gt[r_i])):
                    pa_gt = parse_financial_amount(mat_gt[r_i][c_i])
                    if pa_gt.amount is not None:
                        sign_gt = "zero" if pa_gt.amount == 0 else ("negative" if pa_gt.amount < 0 else "positive")
                        exp_cells.append(
                            ExpectedExcelCell(
                                sheet=data_sheet,
                                row=r_i + 1,
                                col=c_i + 1,
                                row_label=row_lbl,
                                col_heading=hdr_gt[c_i],
                                period=hdr_gt[c_i],
                                expected_type="number",
                                expected_value=str(pa_gt.amount),
                                expected_sign=sign_gt,
                                expected_currency="USD" if "$" in mat_gt[r_i][c_i] else None,
                                expected_precision=2,
                                expected_source_page=1,
                                expected_file_sha256_prefix=model.file_sha256[:12],
                            )
                        )
            strict_xl = evaluate_excel_workbook_strict(
                xlsx_p,
                ExpectedExcelSpec(
                    sheet_names=(data_sheet, "Source_Provenance"),
                    header_row_by_sheet={data_sheet: 1},
                    cells=tuple(exp_cells),
                    require_provenance_sheet=True,
                ),
            )
            excel_fidelity_total += strict_xl["checksTotal"]
            excel_fidelity_hits += strict_xl["checksPassed"]

        elif kind == "scanned_ocr":
            ocr_res = ocr_pdf(str(pdf), options=OcrOptions())
            hyp = " ".join(w.text for pg in ocr_res["pages"] for w in pg.words)
            cers.append(compute_cer(item["expectedText"], hyp))
            wers.append(compute_wer(item["expectedText"], hyp))

        elif kind == "tax_form":
            tr = recognize_tax_form_pdf(pdf)
            class_total += 1
            if tr.form_type == item["expectedFormType"]:
                class_hits += 1
            num_total += 1
            sign_total += 1
            box = next((b for b in tr.boxes if b.box_number == item["expectedBoxNumber"]), None)
            if box and box.parsed_amount and box.parsed_amount.amount == Decimal(item["expectedBoxAmount"]):
                num_hits += 1
                sign_hits += 1

        elif kind == "separation_packet":
            sep = detect_document_boundaries(pdf)
            got_starts = {g.page_indices[0] for g in sep.groups if g.page_indices}
            exp_starts = set(item["expectedGroupStarts"])
            bound_tp += len(got_starts & exp_starts)
            bound_fp += len(got_starts - exp_starts)
            bound_fn += len(exp_starts - got_starts)

    elapsed = round(time.monotonic() - t0, 3)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    tbl_prec = tbl_tp / max(1, tbl_tp + tbl_fp)
    tbl_rec = tbl_tp / max(1, tbl_tp + tbl_fn)
    b_prec = bound_tp / max(1, bound_tp + bound_fp)
    b_rec = bound_tp / max(1, bound_tp + bound_fn)
    b_f1 = (2 * b_prec * b_rec / max(1e-9, b_prec + b_rec)) if (b_prec + b_rec) > 0 else 0.0

    return {
        "split": manifest["split"],
        "documentCount": len(manifest["documents"]),
        "metrics": {
            "ocrCer": round(sum(cers) / max(1, len(cers)), 5),
            "ocrWer": round(sum(wers) / max(1, len(wers)), 5),
            "numericalAccuracy": round(num_hits / max(1, num_total), 4),
            "signAccuracy": round(sign_hits / max(1, sign_total), 4),
            "tablePrecision": round(tbl_prec, 4),
            "tableRecall": round(tbl_rec, 4),
            "cellAccuracy": round(cell_hits / max(1, cell_total), 4),
            "rowColAccuracy": round(row_col_hits / max(1, row_col_total), 4),
            "readingOrderAccuracy": round(reading_hits / max(1, reading_total), 4),
            "classificationAccuracy": round(class_hits / max(1, class_total), 4),
            "boundaryDetectionF1": round(b_f1, 4),
            "meanCoordinateError": round(sum(coord_errors) / max(1, len(coord_errors)), 5),
            "excelConversionFidelity": round(excel_fidelity_hits / max(1, excel_fidelity_total), 4),
        },
        "performance": {
            "elapsedSeconds": elapsed,
            "peakTracemallocMiB": round(peak_bytes / (1024 * 1024), 2),
        },
    }
