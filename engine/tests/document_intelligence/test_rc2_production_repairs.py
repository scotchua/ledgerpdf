"""RC2 production repairs (synthetic cases only).

1. Header inference + reconciliation: a headerless schedule's first detail row is never treated as a
   heading (false critical footing variance), while real headers, signed rows, repeated values,
   multi-page behavior, one-cent exceptions and omitted rows are preserved and reported exactly.
2. Exact money verification of reopened product workbooks: no cent tolerance, no rounding, no
   acceptance of extra/duplicate/swapped/missing rows; negative controls for the M99 kit.
3. OCR reading order and malformed money: page words follow visual reading order across lines;
   slash/cents fragments are merged and kept visibly uncertain; explicit backends stay clean.
"""

from __future__ import annotations

import copy
from decimal import Decimal
import json
from pathlib import Path
import random
import sys
import tempfile
from unittest.mock import MagicMock, patch

import openpyxl
from PIL import Image
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from workpaper_engine.document_intelligence import ocr_engine as oe
from workpaper_engine.document_intelligence.export_excel import ExcelExportOptions, export_pdf_to_excel
from workpaper_engine.document_intelligence.financial import validate_financial_tables
from workpaper_engine.document_intelligence.financial_reconstructor import (
    merge_fragmented_financial_tokens,
    reading_order_line_groups,
)
from workpaper_engine.document_intelligence.ir import BBox, SourceRef
from workpaper_engine.document_intelligence.money_verification import (
    ExpectedScheduleRow,
    exact_cell_decimal,
    read_reconciliation_findings,
    verify_reopened_schedule,
)
from workpaper_engine.document_intelligence.multipage_tables import stitch_multipage_statement_tables
from workpaper_engine.document_intelligence.ocr_evaluation import (
    extract_recognized_amounts_from_ocr_page,
    normalize_financial_token,
)
from workpaper_engine.document_intelligence.tables import (
    ExtractedCell,
    ExtractedTable,
    _detect_indents_and_roles,
    extract_tables,
    infer_cell_data_type,
    join_multipage_tables,
    resolve_header_rows,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOLS_DIR = REPO_ROOT / "tools/document-intelligence"
KIT_DIR = TOOLS_DIR / "frozen-cross-platform-kit"

D = Decimal


# ---------------------------------------------------------------------------
# Synthetic table builders
# ---------------------------------------------------------------------------

def _src(page: int, box: BBox) -> SourceRef:
    return SourceRef(
        file_sha256="a" * 64,
        page_index=page,
        page_number=page + 1,
        box=box,
        provenance="extracted",
        confidence=1.0,
        engine="native_pdf",
    )


def _table(
    rows: list[list[str]],
    *,
    header_rows: list[int],
    page: int = 0,
    tid: str = "t",
    y_start: float = 0.10,
    infer_roles_with: list[int] | None = None,
) -> ExtractedTable:
    cells: list[ExtractedCell] = []
    for r, row in enumerate(rows):
        for c, txt in enumerate(row):
            box = BBox(0.10 + 0.45 * c, y_start + 0.03 * r, 0.40 + 0.45 * c, y_start + 0.03 * r + 0.02)
            cells.append(
                ExtractedCell(
                    row=r,
                    col=c,
                    row_span=1,
                    col_span=1,
                    text=txt,
                    box=box,
                    data_type=infer_cell_data_type(txt),
                    source_ref=_src(page, box),
                )
            )
    roles_hdr = header_rows if infer_roles_with is None else infer_roles_with
    _detect_indents_and_roles(cells, len(rows), len(rows[0]), explicit_header_rows=roles_hdr)
    y_end = y_start + 0.03 * len(rows)
    return ExtractedTable(
        table_id=tid,
        page_index=page,
        source_pages=[page],
        box=BBox(0.10, y_start, 0.85, y_end),
        row_count=len(rows),
        col_count=len(rows[0]),
        col_boundaries=[0.10, 0.475, 0.85],
        row_boundaries=[y_start + 0.03 * i for i in range(len(rows) + 1)],
        cells=cells,
        strategy="synthetic",
        confidence=1.0,
        header_rows=list(header_rows),
        file_sha256="a" * 64,
    )


FEE_ROWS = [
    ["Advisory Services", "$15,663.23"],
    ["Compliance Review", "$19,380.68"],
    ["Total Fees", "$35,043.91"],
]


# ---------------------------------------------------------------------------
# 1. Header inference and reconciliation
# ---------------------------------------------------------------------------

def test_headerless_balanced_schedule_keeps_first_row_and_has_no_false_variance() -> None:
    tbl = _table(FEE_ROWS, header_rows=[])
    assert resolve_header_rows(tbl) == []
    res = validate_financial_tables([tbl])
    assert res.discrepancies == [], [d.summary for d in res.discrepancies]
    labels = [r["label"] for r in res.parsed_tables[0]["rows"]]
    assert labels == ["Advisory Services", "Compliance Review", "Total Fees"]
    first_amt = res.parsed_tables[0]["rows"][0]["amounts"]["1"]
    assert first_amt["amount"] == "15663.23"


def test_extractor_header_inference_keeps_amount_rows_including_unformatted_decimals() -> None:
    for first_amount in ("$15,663.23", "15663.23", "(812.50)", "-2500.10"):
        rows = [["Advisory Services", first_amount], ["Compliance Review", "$19,380.68"], ["Total Fees", "$35,043.91"]]
        cells = [
            ExtractedCell(row=r, col=c, row_span=1, col_span=1, text=t, box=BBox(0.1 + 0.4 * c, 0.1 + 0.03 * r, 0.4 + 0.4 * c, 0.12 + 0.03 * r), data_type=infer_cell_data_type(t))
            for r, row in enumerate(rows)
            for c, t in enumerate(row)
        ]
        assert _detect_indents_and_roles(cells, 3, 2) == [], first_amount
        assert not any(c.is_header for c in cells if c.row == 0), first_amount


def test_real_headers_and_period_headers_are_preserved() -> None:
    headed = [["Account", "Amount"]] + FEE_ROWS
    cells = [
        ExtractedCell(row=r, col=c, row_span=1, col_span=1, text=t, box=BBox(0.1, 0.1, 0.2, 0.12), data_type=infer_cell_data_type(t))
        for r, row in enumerate(headed)
        for c, t in enumerate(row)
    ]
    assert _detect_indents_and_roles(cells, 4, 2) == [0]

    # Legacy table with no header metadata: textual row 0 is still a header (never parsed as data)
    legacy = _table(headed, header_rows=[], infer_roles_with=[0])
    assert resolve_header_rows(legacy) == [0]
    assert validate_financial_tables([legacy]).discrepancies == []

    # Period headings are column headers, not amounts
    periods = _table(
        [["Account", "2024", "2025"], ["Audit", "$100.00", "$150.00"], ["Tax", "$200.00", "$250.00"], ["Total", "$300.00", "$400.00"]],
        header_rows=[],
        infer_roles_with=[0],
    )
    assert resolve_header_rows(periods) == [0]
    res = validate_financial_tables([periods])
    assert not [d for d in res.discrepancies if d.check_type in ("column_footing", "rounding_discrepancies")]
    assert res.parsed_tables[0]["headers"] == ["Account", "2024", "2025"]

    # A human header decision is honored even when the chosen row carries amounts
    human = _table(FEE_ROWS, header_rows=[0])
    assert resolve_header_rows(human) == [0]


@pytest.mark.parametrize("headed", [False, True])
@pytest.mark.parametrize("delta", [D("0.01"), D("-0.01")])
def test_one_cent_variance_is_reported_exactly_with_correct_source_locations(headed: bool, delta: Decimal) -> None:
    total = D("35043.91") + delta
    body = [FEE_ROWS[0], FEE_ROWS[1], ["Total Fees", f"${total:,.2f}"]]
    rows = ([["Account", "Amount"]] + body) if headed else body
    tbl = _table(rows, header_rows=[0] if headed else [])
    res = validate_financial_tables([tbl])
    assert len(res.discrepancies) == 1, [d.summary for d in res.discrepancies]
    d = res.discrepancies[0]
    assert d.check_type == "rounding_discrepancies"
    assert d.review_status == "open"
    assert d.difference == delta
    assert d.expected_amount == D("35043.91")
    assert d.observed_amount == total
    off = 1 if headed else 0
    expected_refs = [tbl.cell_at(off + i, 1).source_ref for i in range(3)]
    assert [(sr.page_index, sr.box.to_list()) for sr in d.source_refs] == [(sr.page_index, sr.box.to_list()) for sr in expected_refs]


def test_omitted_detail_row_is_a_critical_exception_not_swallowed() -> None:
    tbl = _table([FEE_ROWS[1], FEE_ROWS[2]], header_rows=[])
    res = validate_financial_tables([tbl])
    assert len(res.discrepancies) == 1
    d = res.discrepancies[0]
    assert d.check_type == "column_footing" and d.severity == "critical" and d.review_status == "open"
    assert d.expected_amount == D("19380.68")
    assert d.observed_amount == D("35043.91")
    assert d.difference == D("15663.23")


def test_signed_and_repeated_rows_are_all_counted() -> None:
    rows = [
        ["Consulting", "$5,000.00"],
        ["Consulting", "$5,000.00"],
        ["Client Refund", "(1,250.00)"],
        ["Total", "$8,750.00"],
    ]
    assert validate_financial_tables([_table(rows, header_rows=[])]).discrepancies == []
    wrong = rows[:3] + [["Total", "$10,000.00"]]
    res = validate_financial_tables([_table(wrong, header_rows=[])])
    assert len(res.discrepancies) == 1
    assert res.discrepancies[0].difference == D("1250.00")
    assert res.discrepancies[0].expected_amount == D("8750.00")


def test_multipage_headerless_stitch_and_join_never_drop_repeated_data_rows() -> None:
    p1 = _table([["Consulting", "$5,000.00"], ["Advisory", "$2,500.00"]], header_rows=[], page=0, tid="p0", y_start=0.70)
    p2 = _table([["Consulting", "$5,000.00"], ["Total", "$12,500.00"]], header_rows=[], page=1, tid="p1", y_start=0.10)

    rep = stitch_multipage_statement_tables([copy.deepcopy(p1), copy.deepcopy(p2)])
    joined = rep.joined_table
    assert joined.header_rows == []
    assert joined.row_count == 4
    assert rep.stripped_repeated_header_rows == 0
    assert validate_financial_tables([joined]).discrepancies == []
    # Physical provenance of the page-2 repeated row is preserved
    assert joined.cell_at(2, 1).source_ref.page_index == 1

    joined2 = join_multipage_tables([copy.deepcopy(p1), copy.deepcopy(p2)])
    assert len(joined2) == 1
    assert joined2[0].row_count == 4
    assert joined2[0].repeated_header_removed is False
    assert validate_financial_tables(joined2).discrepancies == []


def test_multipage_headed_join_still_removes_repeated_header() -> None:
    p1 = _table([["Account", "Amount"], ["Consulting", "$5,000.00"], ["Advisory", "$2,500.00"]], header_rows=[0], page=0, tid="p0", y_start=0.70)
    p2 = _table([["Account", "Amount"], ["Audit", "$1,000.00"], ["Total", "$8,500.00"]], header_rows=[0], page=1, tid="p1", y_start=0.10)
    joined = join_multipage_tables([p1, p2])
    assert len(joined) == 1
    assert joined[0].repeated_header_removed is True
    assert joined[0].row_count == 5
    assert validate_financial_tables(joined).discrepancies == []


# ---------------------------------------------------------------------------
# 1b. End-to-end native PDF -> product Excel export -> independent reopen
# ---------------------------------------------------------------------------

def _make_schedule_pdf(path: Path, rows: list[tuple[str, str]], *, header: tuple[str, str] | None) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(72, 740, "Synthetic Fee Schedule")
    y = 712
    if header is not None:
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, y, header[0])
        c.drawRightString(500, y, header[1])
        y -= 18
    c.setFont("Helvetica", 10)
    for lbl, amt in rows:
        c.drawString(72, y, lbl)
        c.drawRightString(500, y, amt)
        y -= 18
    c.showPage()
    c.save()


def _export_and_reopen(pdf: Path, out: Path) -> tuple[object, openpyxl.Workbook]:
    rep = export_pdf_to_excel(pdf, out, options=ExcelExportOptions(profile="evidence_linked", overwrite=True))
    return rep, openpyxl.load_workbook(str(out), data_only=False)


@pytest.mark.parametrize("headed", [False, True])
def test_e2e_balanced_schedule_exports_every_row_with_zero_findings(headed: bool) -> None:
    rows = [(r[0], r[1]) for r in FEE_ROWS]
    expected = [ExpectedScheduleRow(lbl, (val,)) for (lbl, _), val in zip(rows, (D("15663.23"), D("19380.68"), D("35043.91")))]
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "sched.pdf"
        _make_schedule_pdf(pdf, rows, header=("Account", "Amount") if headed else None)
        rep, wb = _export_and_reopen(pdf, Path(td) / "sched.xlsx")
        try:
            tbl_sheets = [s for s in wb.sheetnames if s.startswith("Table")]
            assert len(tbl_sheets) == 1, wb.sheetnames
            ws = wb[tbl_sheets[0]]
            if headed:
                ver = verify_reopened_schedule(ws, expected, first_row=2, header_row=1, expected_header=("Account", "Amount"))
            else:
                ver = verify_reopened_schedule(ws, expected, first_row=1)
            assert ver.passed, ver.to_dict()
            assert read_reconciliation_findings(wb) == []
            assert rep.discrepancy_count == 0

            # Source locations: each amount cell traces to page 1 at its printed position, in row order
            prov = wb["Source_Provenance"]
            locs = {prov.cell(r, 3).value: (prov.cell(r, 5).value, json.loads(prov.cell(r, 6).value)) for r in range(2, prov.max_row + 1)}
            first = 2 if headed else 1
            boxes = []
            for i in range(3):
                page, box = locs[f"B{first + i}"]
                assert page == 1
                assert abs(box[2] - 500 / 612) < 0.01
                boxes.append(box)
            assert boxes[0][1] < boxes[1][1] < boxes[2][1]
        finally:
            wb.close()


@pytest.mark.parametrize("delta", [D("0.01"), D("-0.01")])
def test_e2e_one_cent_variance_is_exported_exactly_and_reported(delta: Decimal) -> None:
    total = D("35043.91") + delta
    rows = [(FEE_ROWS[0][0], FEE_ROWS[0][1]), (FEE_ROWS[1][0], FEE_ROWS[1][1]), ("Total Fees", f"${total:,.2f}")]
    expected = [ExpectedScheduleRow(rows[0][0], (D("15663.23"),)), ExpectedScheduleRow(rows[1][0], (D("19380.68"),)), ExpectedScheduleRow("Total Fees", (total,))]
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "cent.pdf"
        _make_schedule_pdf(pdf, rows, header=None)
        _, wb = _export_and_reopen(pdf, Path(td) / "cent.xlsx")
        try:
            ws = wb[[s for s in wb.sheetnames if s.startswith("Table")][0]]
            assert verify_reopened_schedule(ws, expected, first_row=1).passed
            findings = read_reconciliation_findings(wb)
            assert findings is not None and len(findings) == 1
            assert findings[0]["difference"] == delta
            assert findings[0]["expected"] == D("35043.91")
            assert findings[0]["observed"] == total
            assert findings[0]["status"] == "open"
        finally:
            wb.close()


def test_e2e_omitted_row_is_reported_as_critical_variance() -> None:
    rows = [(FEE_ROWS[1][0], FEE_ROWS[1][1]), (FEE_ROWS[2][0], FEE_ROWS[2][1])]
    with tempfile.TemporaryDirectory() as td:
        pdf = Path(td) / "omit.pdf"
        _make_schedule_pdf(pdf, rows, header=None)
        _, wb = _export_and_reopen(pdf, Path(td) / "omit.xlsx")
        try:
            findings = read_reconciliation_findings(wb)
            assert findings is not None and len(findings) == 1
            assert findings[0]["checkType"] == "column_footing"
            assert findings[0]["severity"] == "critical"
            assert findings[0]["difference"] == D("15663.23")
        finally:
            wb.close()


def test_m91_scanned_doc_1_uses_product_export_without_false_variance() -> None:
    """The reported failure: actual export of `_run_scanned_e2e_doc(1)` PDF (needs a local OCR backend)."""
    if not any(b.get("available") for b in oe.available_ocr_backends()):
        pytest.skip("No local OCR backend on this host")
    sys.path.insert(0, str(TOOLS_DIR))
    import eval_e2e_pdf_to_excel_1000 as m91

    with tempfile.TemporaryDirectory() as td:
        res = m91._run_scanned_e2e_doc(1, Path(td))
    assert res["reconciliationFindings"] == 0, res
    assert res["mismatches"] == [], res
    assert res["verifiedCells"] == res["expectedCells"] == 6
    assert res["docPassed"] is True, res


# ---------------------------------------------------------------------------
# 2. Exact money verification and M99 negative controls
# ---------------------------------------------------------------------------

def _kit():
    sys.path.insert(0, str(KIT_DIR))
    import run_cross_platform_kit as kit

    return kit


def test_exact_cell_decimal_preserves_subcent_and_rejects_text() -> None:
    assert exact_cell_decimal(15663.23) == D("15663.23")
    assert exact_cell_decimal(0.0025) == D("0.0025")
    assert exact_cell_decimal(1250.1) == D("1250.10")
    assert exact_cell_decimal(15663.24) != D("15663.23")
    assert exact_cell_decimal("15663.23") is None
    assert exact_cell_decimal(True) is None
    assert exact_cell_decimal(None) is None


def _manual_ws(rows: list[list[object]]):
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    return ws


def test_verifier_negative_controls_on_synthetic_worksheets() -> None:
    expected = [
        ExpectedScheduleRow("Rate Adjustment", (D("0.0025"),)),
        ExpectedScheduleRow("Advisory Services", (D("15663.23"),)),
        ExpectedScheduleRow("Total", (D("15663.2325"),)),
    ]
    good = [["Account", "Amount"], ["Rate Adjustment", 0.0025], ["Advisory Services", 15663.23], ["Total", 15663.2325]]
    assert verify_reopened_schedule(_manual_ws(good), expected, first_row=2, header_row=1).passed

    variants = {
        "plus_one_cent": [good[0], good[1], ["Advisory Services", 15663.24], good[3]],
        "minus_one_cent": [good[0], good[1], ["Advisory Services", 15663.22], good[3]],
        "subcent_rounded": [good[0], ["Rate Adjustment", 0.003], good[2], good[3]],
        "swapped": [good[0], good[2], good[1], good[3]],
        "duplicate": [good[0], good[1], good[2], good[2], good[3]],
        "missing": [good[0], good[1], good[3]],
        "extra_trailing": good + [["Unexpected", 1.0]],
        "text_amount": [good[0], good[1], ["Advisory Services", "15663.23"], good[3]],
        "label_changed": [good[0], good[1], ["Advisory Service", 15663.23], good[3]],
        "extra_column": [good[0], good[1], ["Advisory Services", 15663.23, 5.0], good[3]],
        "numeric_header": [["Account", 15663.23], good[1], good[2], good[3]],
    }
    for name, rows in variants.items():
        ver = verify_reopened_schedule(_manual_ws(rows), expected, first_row=2, header_row=1)
        assert not ver.passed, name


def _make_m99_style_pdf(path: Path, title: str, rows: list[tuple[str, Decimal]]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter, invariant=1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(54, 752, title)
    c.setFont("Courier-Bold", 8.5)
    c.drawString(54, 725, "Account")
    c.drawRightString(460, 725, "FY2025")
    c.line(52, 720, 465, 720)
    y = 702
    c.setFont("Courier", 8.5)
    for idx, (lbl, val) in enumerate(rows):
        is_last = idx == len(rows) - 1
        if is_last:
            c.line(52, y + 12, 465, y + 12)
            c.setFont("Courier-Bold", 8.5)
        c.drawString(54, y, lbl)
        c.drawRightString(460, y, f"({abs(val):,.2f})" if val < 0 else f"${val:,.2f}")
        if is_last:
            c.line(52, y - 4, 465, y - 4)
        y -= 18
    c.showPage()
    c.save()


def _bump_cell(src: Path, dst: Path, coord: str, delta: Decimal) -> None:
    wb = openpyxl.load_workbook(str(src))
    ws = wb[[s for s in wb.sheetnames if s.lower().startswith("table")][0]]
    ws[coord].value = float(exact_cell_decimal(ws[coord].value) + delta)
    wb.save(str(dst))
    wb.close()


def test_m99_kit_rejects_b2_plus_one_cent_on_eight_workbooks() -> None:
    kit = _kit()
    rng = random.Random(424242)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for idx in range(8):
            oob = idx >= 4
            items: list[tuple[str, Decimal]] = []
            tot = D("0.00")
            for r in range(5):
                v = D(f"{rng.randint(1500, 35000)}.{rng.randint(0, 99):02d}")
                items.append((f"Synthetic Account {idx + 1}-{r + 1:02d}", v))
                tot += v
            variance = D(f"{rng.randint(25, 500)}.00") if oob else D("0.00")
            items.append(("Total Synthetic Balances", tot + variance))
            pdf = root / f"s{idx}.pdf"
            _make_m99_style_pdf(pdf, f"SYNTHETIC SCHEDULE #{idx + 1:02d}", items)
            entry = {
                "docId": f"s{idx}",
                "expectedRows": [[k, f"{v:.2f}"] for k, v in items],
                "expectDiscrepancy": oob,
            }
            if oob:
                entry["deliberateVariance"] = f"{variance:.2f}"
            fin = validate_financial_tables(extract_tables(str(pdf)).tables, full_text="")
            xlsx = root / f"s{idx}.xlsx"
            export_pdf_to_excel(str(pdf), xlsx, options=ExcelExportOptions(overwrite=True, profile="clean_analysis", include_reconciliation_sheet=True))

            ok = kit.verify_native_schedule_workbook(xlsx, entry, list(fin.discrepancies))
            assert ok["passed"] is True, (idx, ok)

            bumped = root / f"s{idx}_b2.xlsx"
            _bump_cell(xlsx, bumped, "B2", D("0.01"))
            bad = kit.verify_native_schedule_workbook(bumped, entry, list(fin.discrepancies))
            assert bad["passed"] is False, (idx, bad)
            assert any(m["kind"] == "value_mismatch" and m["row"] == 2 for m in bad["mismatches"]), bad

            if oob:
                # Wrong declared variance by one cent must fail the reconciliation check too
                wrong = dict(entry, deliberateVariance=f"{variance + D('0.01'):.2f}")
                assert kit.verify_native_schedule_workbook(xlsx, wrong, list(fin.discrepancies))["discrepancyCheckOk"] is False
            else:
                # A balanced schedule may not carry findings
                fake = MagicMock(check_type="column_footing", difference=D("0.01"), observed_amount=None, expected_amount=None)
                assert kit.verify_native_schedule_workbook(xlsx, entry, [fake])["passed"] is False


def test_m99_kit_rejects_swap_duplicate_missing_and_extra_rows() -> None:
    kit = _kit()
    items = [("Synthetic Account A", D("1200.10")), ("Synthetic Account B", D("3400.25")), ("Synthetic Account C", D("75.5025")), ("Total Synthetic", D("4675.8525"))]
    entry = {"docId": "m", "expectedRows": [[k, str(v)] for k, v in items], "expectDiscrepancy": False}

    def _wb(rows: list[list[object]], path: Path) -> Path:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Table_1_P1"
        for r in rows:
            ws.append(r)
        rec = wb.create_sheet("Reconciliation")
        rec.append(["Document", "Check Type", "Severity", "Status", "Table ID", "Expected", "Observed", "Difference", "Summary", "Methodology"])
        wb.save(str(path))
        wb.close()
        return path

    hdr = ["Account", "FY2025"]
    good = [hdr] + [[k, float(v)] for k, v in items]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # Legitimate sub-cent precision passes exactly
        assert kit.verify_native_schedule_workbook(_wb(good, root / "good.xlsx"), entry, [])["passed"] is True
        bad_variants = {
            "swap": [hdr, good[2], good[1], good[3], good[4]],
            "duplicate": [hdr, good[1], good[1], good[2], good[3], good[4]],
            "missing": [hdr, good[1], good[3], good[4]],
            "extra": good + [["Synthetic Account D", 1.0]],
            "subcent_rounded": [hdr, good[1], good[2], ["Synthetic Account C", 75.5], good[4]],
        }
        for name, rows in bad_variants.items():
            res = kit.verify_native_schedule_workbook(_wb(rows, root / f"{name}.xlsx"), entry, [])
            assert res["passed"] is False, name


def test_kit_scanned_amount_matching_is_an_exact_multiset() -> None:
    kit = _kit()

    class _A:
        def __init__(self, raw: str) -> None:
            self.raw = raw
            self.confidence = 96.0

    exp = ["$1,000.00", "$1,000.00", "$2,000.00"]
    m = kit.match_scanned_amounts(exp, [_A("$1,000.00"), _A("$2,000.00")])
    assert m["exactHits"] == 2 and m["missed"] == ["$1,000.00"]
    m2 = kit.match_scanned_amounts(["$1,000.00"], [_A("$1,000.00"), _A("$1,000.00")])
    assert m2["exactHits"] == 1 and m2["unexpected"] == ["$1,000.00"]
    m3 = kit.match_scanned_amounts(["$1,000.00"], [_A("$1,000.01")])
    assert m3["exactHits"] == 0 and m3["unexpected"] == ["$1,000.01"]
    assert kit.consensus_state({"reviewStatus": "AMBIGUOUS"}) == "AMBIGUOUS"


# ---------------------------------------------------------------------------
# 3. OCR reading order, malformed money and explicit backends
# ---------------------------------------------------------------------------

def _w(text: str, box: tuple[float, float, float, float], conf: float = 96.0) -> dict:
    return {"text": text, "conf": conf, "box": list(box), "block_num": 1, "line_num": 1}


def _memo_words(variant: str) -> tuple[list[dict], list[list[str]]]:
    """Synthetic page words whose top edges straddle 2-decimal buckets inside single lines."""
    if variant == "vision":
        # 'reconciliation.' and 'Prepared' tops round to .13 while the rest round to .14
        line2 = [
            _w("Prepared", (0.10, 0.1349, 0.19, 0.1520)),
            _w("locally", (0.20, 0.1352, 0.27, 0.1520)),
            _w("for", (0.28, 0.1353, 0.31, 0.1500)),
            _w("fiscal", (0.32, 0.1352, 0.38, 0.1500)),
            _w("year", (0.39, 0.1385, 0.44, 0.1520)),
            _w("2025", (0.45, 0.1356, 0.50, 0.1500)),
            _w("reconciliation.", (0.51, 0.1348, 0.66, 0.1500)),
        ]
    else:
        # x-height word 'year' has a lower top edge (rounds to .15) than its line (rounds to .14)
        line2 = [
            _w("Prepared", (0.10, 0.1352, 0.19, 0.1520)),
            _w("locally", (0.20, 0.1352, 0.27, 0.1520)),
            _w("for", (0.28, 0.1353, 0.31, 0.1500)),
            _w("fiscal", (0.32, 0.1352, 0.38, 0.1500)),
            _w("year", (0.39, 0.1462, 0.44, 0.1580)),
            _w("2025", (0.45, 0.1356, 0.50, 0.1500)),
            _w("reconciliation.", (0.51, 0.1352, 0.66, 0.1500)),
        ]
    words = [
        _w("Audit", (0.10, 0.1000, 0.16, 0.1180)),
        _w("Workpaper", (0.17, 0.1004, 0.30, 0.1180)),
        _w("Verification", (0.31, 0.1000, 0.45, 0.1180)),
        _w("Memo", (0.46, 0.1002, 0.53, 0.1180)),
        *line2,
        _w("Confirmed", (0.10, 0.1700, 0.22, 0.1860)),
        _w("balance", (0.23, 0.1702, 0.32, 0.1860)),
        _w("$42,850.00", (0.33, 0.1696, 0.46, 0.1880)),
        _w("with", (0.47, 0.1702, 0.52, 0.1860)),
        _w("zero", (0.53, 0.1712, 0.58, 0.1860)),
        _w("exceptions.", (0.59, 0.1700, 0.72, 0.1860)),
        # Negative amount: parentheses glyphs sit higher than the digits (tops in different buckets)
        _w("Tax", (0.10, 0.2052, 0.15, 0.2180)),
        _w("Provision", (0.16, 0.2052, 0.27, 0.2180)),
        _w("(", (0.700, 0.2049, 0.705, 0.2190)),
        _w("$4,250.00", (0.706, 0.2052, 0.800, 0.2180)),
        _w(")", (0.801, 0.2049, 0.806, 0.2190)),
        # Trailing-minus negative split off the amount
        _w("Refund", (0.10, 0.2352, 0.18, 0.2480)),
        _w("$1,250.00", (0.70, 0.2349, 0.80, 0.2480)),
        _w("-", (0.801, 0.2395, 0.806, 0.2420)),
        # Ambiguous: slash fragment split off the cents (fold/slash damage)
        _w("Balance", (0.10, 0.2652, 0.18, 0.2780)),
        _w("$12,345.7", (0.70, 0.2649, 0.79, 0.2780)),
        _w("/5", (0.792, 0.2620, 0.81, 0.2800)),
        # Ambiguous: amount showing a single cents digit (glyph lost)
        _w("Deposit", (0.10, 0.2952, 0.18, 0.3080)),
        _w("$8,410.5", (0.70, 0.2952, 0.79, 0.3080)),
    ]
    expected_lines = [
        ["Audit", "Workpaper", "Verification", "Memo"],
        ["Prepared", "locally", "for", "fiscal", "year", "2025", "reconciliation."],
        ["Confirmed", "balance", "$42,850.00", "with", "zero", "exceptions."],
        ["Tax", "Provision", "($4,250.00)"],
        ["Refund", "$1,250.00-"],
        ["Balance", "$12,345.7 /5"],
        ["Deposit", "$8,410.5"],
    ]
    return words, expected_lines


def _shuffled(words: list[dict], seed: int) -> list[dict]:
    out = [dict(w) for w in words]
    random.Random(seed).shuffle(out)
    return out


def test_old_rounded_bucket_order_reproduces_reported_symptoms() -> None:
    """Guard that the synthetic fixtures really exercise the reported failure modes."""
    for variant, bad_pair in (("vision", ("Prepared", "reconciliation.")), ("tesseract", ("reconciliation.", "year"))):
        words, _ = _memo_words(variant)
        line2 = [w for w in words if 0.13 <= w["box"][1] <= 0.15]
        old = [w["text"] for w in sorted(line2, key=lambda w: (round(float(w["box"][1]), 2), float(w["box"][0])))]
        i = old.index(bad_pair[0])
        assert old[i + 1] == bad_pair[1], (variant, old)


@pytest.mark.parametrize("variant", ["vision", "tesseract"])
def test_fragment_merge_returns_reading_order_across_lines(variant: str) -> None:
    words, expected_lines = _memo_words(variant)
    merged, events = merge_fragmented_financial_tokens(_shuffled(words, 7))
    assert [w["text"] for w in merged] == [t for ln in expected_lines for t in ln]
    reasons = {e["reason"] for e in events}
    assert {"split_currency_or_open_paren", "split_closing_sign_or_drcr", "slash_fragment_adjacent_to_amount"} <= reasons
    groups = reading_order_line_groups([w["box"] for w in merged])
    assert [[merged[i]["text"] for i in g] for g in groups] == expected_lines


def _run_region(words_by_backend: dict[str, list[dict]], requested: str, candidates: list[str], tess_exe: MagicMock):
    def _fake_single(backend_name, work_img, prep, opts):
        return [dict(w) for w in words_by_backend[backend_name]], 0, "Latin"

    img = Image.new("RGB", (1275, 1650), "white")
    with (
        patch.object(oe, "candidate_ocr_backends", side_effect=lambda req, onnx_model_path=None: list(candidates)),
        patch.object(oe, "_run_single_backend", side_effect=_fake_single) as single,
        patch.object(oe, "_find_tesseract_exe", tess_exe),
    ):
        pg = oe.ocr_image_region(img, file_sha256="f" * 64, page_index=0, options=oe.OcrOptions(backend=requested))
    return pg, single


@pytest.mark.parametrize("backend", ["macos-vision", "tesseract"])
def test_explicit_backend_words_follow_reading_order_with_stable_ids_and_boxes(backend: str) -> None:
    variant = "vision" if backend == "macos-vision" else "tesseract"
    words, expected_lines = _memo_words(variant)
    tess = MagicMock(return_value=None)
    pg, single = _run_region({backend: _shuffled(words, 11)}, backend, [backend], tess)

    # Clean explicit backend behavior: only the requested backend ran, no silent fallback/ROI engine
    assert pg.requested_backend == backend
    assert pg.attempted_backends == [backend]
    assert pg.selected_backend == backend
    assert pg.retry_reason is None
    assert [c.args[0] for c in single.call_args_list] == [backend]
    if backend == "macos-vision":
        tess.assert_not_called()

    flat = [t for ln in expected_lines for t in ln]
    assert [w.text for w in pg.words] == flat
    assert pg.text == "\n".join(" ".join(ln) for ln in expected_lines)
    assert [w.word_id for w in pg.words] == [f"p0_ocrw{i}" for i in range(len(flat))]

    # Boxes preserved exactly for unmerged words (identity mapping on a clean page)
    src_box = {w["text"]: w["box"] for w in words}
    for w in pg.words:
        if w.text in src_box:
            assert all(abs(a - b) <= 1e-5 for a, b in zip(w.box.to_list(), src_box[w.text])), w.text

    # Stable evidence: every consensus field id points at the word it describes
    for rec in pg.financial_consensus:
        k = int(rec["fieldId"].split("_fin")[1])
        assert pg.words[k].text in {o["rawText"] for o in rec["observations"]} | {rec["selectedText"]}

    by_text = {w.text: w for w in pg.words}
    amts = {a.raw: a for a in extract_recognized_amounts_from_ocr_page(pg)}
    # Clean money stays clean
    assert by_text["$42,850.00"].suspicious is False
    assert amts["$42,850.00"].abstained is False
    # Negative amounts keep their sign once fragments are rejoined in reading order
    assert normalize_financial_token(by_text["($4,250.00)"].text)["decimal"] == D("-4250.00")
    assert normalize_financial_token(by_text["$1,250.00-"].text)["decimal"] == D("-1250.00")
    # Ambiguous money is visibly uncertain, never a clean 12,345.7 or 8,410.5
    assert by_text["$12,345.7 /5"].suspicious is True
    assert by_text["$8,410.5"].suspicious is True
    assert any("single cents digit" in r for r in by_text["$8,410.5"].suspicious_reasons)
    for raw, a in amts.items():
        if raw in ("$12,345.7 /5", "$8,410.5"):
            assert a.abstained is True, raw
    states = {rec["selectedText"]: rec["reviewStatus"] for rec in pg.financial_consensus}
    assert states["$8,410.5"] not in ("VERIFIED", "HIGH_CONFIDENCE")
    assert all(rec["reviewStatus"] not in ("VERIFIED", "HIGH_CONFIDENCE") for rec in pg.financial_consensus if "/" in str(rec["selectedText"]))


def test_auto_mode_flags_slash_fragmented_money_from_every_backend() -> None:
    vision_words, _ = _memo_words("vision")
    tess_words = [dict(w) for w in vision_words if w["text"] not in ("$12,345.7", "/5")]
    tess_words.append(_w("$12,345./5", (0.70, 0.2649, 0.81, 0.2800), conf=91.0))
    tess = MagicMock(return_value=None)  # no ROI engine: uncertainty must stay visible, never guessed
    pg, _ = _run_region(
        {"macos-vision": _shuffled(vision_words, 3), "tesseract": _shuffled(tess_words, 5)},
        "auto",
        ["macos-vision", "tesseract"],
        tess,
    )
    assert pg.attempted_backends == ["macos-vision", "tesseract"]
    assert pg.retry_reason is not None
    bal = [w for w in pg.words if 0.26 <= w.box.y0 <= 0.27 and w.box.x0 >= 0.69]
    assert len(bal) == 1 and "/" in bal[0].text and bal[0].suspicious is True
    for a in extract_recognized_amounts_from_ocr_page(pg):
        dec = normalize_financial_token(a.raw)["decimal"]
        if dec in (D("12345.7"), D("12345.75")) or "/" in a.raw:
            assert a.abstained is True, a.raw
    # Reading order still holds after arbitration
    texts = [w.text for w in pg.words]
    assert texts.index("Prepared") + 1 == texts.index("locally")
    assert texts.index("2025") + 1 == texts.index("reconciliation.")
