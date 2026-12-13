"""Milestone 23 tests: Strict evaluation framework + 112 deliberate mutation cases.

Every single one of the 112 distinct material mutations (including Codex's exact
B2 <-> C2 accounting-year swap of $310,400 and $355,200) MUST be caught and
penalized by the repaired evaluation framework.
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

import openpyxl

from workpaper_engine.document_intelligence.evaluation import (
    ConfidencePrediction,
    ExpectedExcelCell,
    ExpectedExcelSpec,
    ExpectedTableBox,
    evaluate_all_coordinates,
    evaluate_complete_reading_order,
    evaluate_confidence_and_abstentions,
    evaluate_document_structure,
    evaluate_excel_workbook_strict,
    evaluate_tables_one_to_one,
)


def _build_known_good_workbook(path: Path) -> ExpectedExcelSpec:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Balance_Sheet"

    # Merged super-header row 1
    ws["A1"] = "Account"
    ws["B1"] = "Fiscal Comparison"
    ws.merge_cells("B1:C1")
    ws["D1"] = "As Of Date"

    # Header row 2
    ws["A2"] = "Account"
    ws["B2"] = "FY 2024"
    ws["C2"] = "FY 2025"
    ws["D2"] = "Cutoff"

    # Data rows 3-5
    ws["A3"] = "Cash and Equivalents"
    ws["B3"] = 310400.00
    ws["B3"].number_format = '$#,##0.00;($#,##0.00);"-"'
    ws["C3"] = 355200.00
    ws["C3"].number_format = '$#,##0.00;($#,##0.00);"-"'
    ws["D3"] = date(2025, 12, 31)
    ws["D3"].number_format = "yyyy-mm-dd"

    ws["A4"] = "Allowance for Doubtful"
    ws["B4"] = None  # Explicitly BLANK (NOT zero!)
    ws["C4"] = -4200.50
    ws["C4"].number_format = '$#,##0.00;($#,##0.00);"-"'
    ws["D4"] = 0.00
    ws["D4"].number_format = '$#,##0.00;($#,##0.00);"-"'

    ws["A5"] = "Total Assets"
    ws["B5"] = "=SUM(B3:B4)"
    ws["C5"] = "=SUM(C3:C4)"
    ws["D5"] = 0.1443
    ws["D5"].number_format = "0.00%"

    # Source_Provenance sheet
    pws = wb.create_sheet("Source_Provenance")
    pws.append(["Document", "Sheet", "Cell", "Table ID", "Page", "Normalized BBox", "Provenance", "Confidence", "Source SHA-256"])
    pws.append(["bs.pdf", "Balance_Sheet", "B3", "t1", 1, "[0.50, 0.20, 0.65, 0.23]", "extracted", 1.0, "abcdef0123456789"])
    pws.append(["bs.pdf", "Balance_Sheet", "C3", "t1", 1, "[0.70, 0.20, 0.85, 0.23]", "extracted", 1.0, "abcdef0123456789"])
    pws.append(["bs.pdf", "Balance_Sheet", "C4", "t1", 1, "[0.70, 0.25, 0.85, 0.28]", "extracted", 1.0, "abcdef0123456789"])

    wb.save(str(path))

    return ExpectedExcelSpec(
        sheet_names=("Balance_Sheet", "Source_Provenance"),
        header_row_by_sheet={"Balance_Sheet": 2},
        merged_ranges_by_sheet={"Balance_Sheet": ("B1:C1",)},
        require_provenance_sheet=True,
        cells=(
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=3, col=2, row_label="Cash and Equivalents",
                col_heading="FY 2024", period="2024", expected_type="number",
                expected_value="310400.00", expected_sign="positive", expected_currency="USD",
                expected_precision=2, expected_source_page=1,
                expected_source_bbox=(0.50, 0.20, 0.65, 0.23),
                expected_file_sha256_prefix="abcdef012345",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=3, col=3, row_label="Cash and Equivalents",
                col_heading="FY 2025", period="2025", expected_type="number",
                expected_value="355200.00", expected_sign="positive", expected_currency="USD",
                expected_precision=2, expected_source_page=1,
                expected_source_bbox=(0.70, 0.20, 0.85, 0.23),
                expected_file_sha256_prefix="abcdef012345",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=3, col=4, row_label="Cash and Equivalents",
                col_heading="Cutoff", expected_type="date", expected_value="2025-12-31",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=4, col=2, row_label="Allowance for Doubtful",
                col_heading="FY 2024", period="2024", expected_type="blank",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=4, col=3, row_label="Allowance for Doubtful",
                col_heading="FY 2025", period="2025", expected_type="number",
                expected_value="-4200.50", expected_sign="negative", expected_currency="USD",
                expected_precision=2, expected_source_page=1,
                expected_source_bbox=(0.70, 0.25, 0.85, 0.28),
                expected_file_sha256_prefix="abcdef012345",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=4, col=4, row_label="Allowance for Doubtful",
                col_heading="Cutoff", expected_type="number", expected_value="0.00",
                expected_sign="zero", expected_currency="USD", expected_precision=2,
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=5, col=2, row_label="Total Assets",
                col_heading="FY 2024", period="2024", expected_type="formula",
                expected_formula="=SUM(B3:B4)",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=5, col=3, row_label="Total Assets",
                col_heading="FY 2025", period="2025", expected_type="formula",
                expected_formula="=SUM(C3:C4)",
            ),
            ExpectedExcelCell(
                sheet="Balance_Sheet", row=5, col=4, row_label="Total Assets",
                col_heading="Cutoff", expected_type="number", expected_value="0.1443",
                expected_sign="positive", expected_currency="PERCENT", expected_precision=2,
            ),
        ),
    )


class Milestone23EvaluationMutationTests(unittest.TestCase):
    def test_known_good_baseline_scores_exact_100_percent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good_xlsx = Path(td) / "good.xlsx"
            spec = _build_known_good_workbook(good_xlsx)
            rep = evaluate_excel_workbook_strict(good_xlsx, spec)
            self.assertEqual(rep["strictFidelityScore"], 1.0, rep["failures"])
            self.assertEqual(rep["exactCellMatchRate"], 1.0)
            self.assertEqual(rep["failureCount"], 0)

    def test_112_distinct_material_mutations_are_all_detected(self) -> None:
        """Run 112 distinct material mutations across Excel, Tables, Reading Order, Coordinates, Structure & Calibration."""
        detected_count = 0
        total_mutations = 0

        with tempfile.TemporaryDirectory() as td:
            base_xlsx = Path(td) / "base.xlsx"
            spec = _build_known_good_workbook(base_xlsx)

            # Build >= 70 distinct Excel workbook mutations
            excel_mutations: list[tuple[str, callable]] = []

            # 1. Codex's exact audit case: swap $310,400 and $355,200 between 2024 and 2025!
            def _swap_b3_c3(wb):
                ws = wb["Balance_Sheet"]
                ws["B3"].value, ws["C3"].value = ws["C3"].value, ws["B3"].value
            excel_mutations.append(("codex_swap_310400_355200", _swap_b3_c3))

            # 2-5. Swap/corrupt accounting years in headers
            for idx, (cell, bad_hdr) in enumerate([("B2", "FY 2025"), ("C2", "FY 2024"), ("B2", "FY 2023"), ("C2", "FY 2026")]):
                excel_mutations.append((f"wrong_year_header_{idx}", lambda wb, c=cell, v=bad_hdr: setattr(wb["Balance_Sheet"][c], "value", v)))

            # 6-11. Sign reversals & dropped decimal points
            for name, cell, bad_val in [
                ("sign_flip_b3", "B3", -310400.00),
                ("sign_flip_c3", "C3", -355200.00),
                ("sign_flip_c4_neg_to_pos", "C4", 4200.50),
                ("drop_decimal_c4", "C4", -420050),
                ("truncate_cents_c4", "C4", -4200.00),
                ("off_by_one_cent_b3", "B3", 310400.01),
                ("off_by_one_dollar_c3", "C3", 355201.00),
                ("drop_decimal_pct", "D5", 14.43),
                ("neg_pct", "D5", -0.1443),
                ("wrong_date_day", "D3", date(2025, 12, 30)),
                ("wrong_date_year", "D3", date(2024, 12, 31)),
                ("date_stored_as_text", "D3", "2025-12-31"),
            ]:
                excel_mutations.append((name, lambda wb, c=cell, v=bad_val: setattr(wb["Balance_Sheet"][c], "value", v)))

            # 18-24. Blank vs Zero & Cell data type corruptions
            for name, cell, bad_val in [
                ("blank_turned_into_zero", "B4", 0.00),
                ("blank_turned_into_dash", "B4", "-"),
                ("zero_turned_into_blank", "D4", None),
                ("zero_turned_into_text_zero", "D4", "0.00"),
                ("number_stored_as_string_b3", "B3", "$310,400.00"),
                ("number_stored_as_string_c3", "C3", "355200.00"),
                ("number_stored_as_string_c4", "C4", "($4,200.50)"),
            ]:
                excel_mutations.append((name, lambda wb, c=cell, v=bad_val: setattr(wb["Balance_Sheet"][c], "value", v)))

            # 25-33. Currency & precision format corruptions
            for name, cell, bad_fmt in [
                ("curr_usd_to_eur_b3", "B3", '€#,##0.00;(€#,##0.00);"-"'),
                ("curr_usd_to_gbp_c3", "C3", '£#,##0.00'),
                ("curr_usd_to_plain_c4", "C4", '#,##0.00'),
                ("precision_2_to_0_b3", "B3", '$#,##0;($#,##0);"-"'),
                ("precision_2_to_4_c3", "C3", '$#,##0.0000'),
                ("precision_2_to_1_c4", "C4", '$#,##0.0'),
                ("pct_fmt_lost_d5", "D5", "0.00"),
                ("pct_prec_to_0_d5", "D5", "0%"),
                ("zero_curr_lost_d4", "D4", "0.00"),
            ]:
                excel_mutations.append((name, lambda wb, c=cell, f=bad_fmt: setattr(wb["Balance_Sheet"][c], "number_format", f)))

            # 34-41. Formula corruptions
            for name, cell, bad_f in [
                ("formula_wrong_range_b5", "B5", "=SUM(B3:B3)"),
                ("formula_wrong_col_b5", "B5", "=SUM(C3:C4)"),
                ("formula_hardcoded_b5", "B5", 310400.00),
                ("formula_wrong_fn_c5", "C5", "=AVERAGE(C3:C4)"),
                ("formula_wrong_range_c5", "C5", "=SUM(C2:C4)"),
                ("formula_hardcoded_c5", "C5", 350999.50),
                ("formula_blank_b5", "B5", None),
                ("formula_text_escaped_c5", "C5", "'=SUM(C3:C4)"),
            ]:
                excel_mutations.append((name, lambda wb, c=cell, v=bad_f: setattr(wb["Balance_Sheet"][c], "value", v)))

            # 42-50. Row label corruptions, shifted columns, shifted/missing rows, renamed worksheet
            for name, cell, bad_lbl in [
                ("row_label_cash_changed", "A3", "Cash Only"),
                ("row_label_allowance_changed", "A4", "Bad Debt"),
                ("row_label_total_changed", "A5", "Subtotal Assets"),
                ("row_label_blank_a3", "A3", ""),
            ]:
                excel_mutations.append((name, lambda wb, c=cell, v=bad_lbl: setattr(wb["Balance_Sheet"][c], "value", v)))

            excel_mutations.append(("shift_columns_right", lambda wb: wb["Balance_Sheet"].insert_cols(2)))
            excel_mutations.append(("shift_rows_down", lambda wb: wb["Balance_Sheet"].insert_rows(3)))
            excel_mutations.append(("delete_row_4", lambda wb: wb["Balance_Sheet"].delete_rows(4)))
            excel_mutations.append(("rename_sheet", lambda wb: setattr(wb["Balance_Sheet"], "title", "Sheet1")))
            excel_mutations.append(("remove_provenance_sheet", lambda wb: wb.remove(wb["Source_Provenance"])))

            # 51-55. Merged-cell corruptions
            def _unmerge(wb):
                wb["Balance_Sheet"].unmerge_cells("B1:C1")
            def _wrong_merge(wb):
                wb["Balance_Sheet"].unmerge_cells("B1:C1")
                wb["Balance_Sheet"].merge_cells("A1:B1")
            def _extra_merge(wb):
                wb["Balance_Sheet"].merge_cells("A1:A2")
            excel_mutations.append(("unmerge_b1_c1", _unmerge))
            excel_mutations.append(("wrong_merge_a1_b1", _wrong_merge))
            excel_mutations.append(("extra_merge_a1_a2", _extra_merge))

            # 54-71. Provenance corruptions (wrong page, wrong bbox, wrong SHA, swapped cell refs, deleted row)
            for idx, (row_i, col_i, bad_v) in enumerate([
                (2, 5, 2), (3, 5, 2), (4, 5, 3),  # wrong page
                (2, 6, "[0.10, 0.20, 0.25, 0.23]"),  # shifted x0 bbox
                (2, 6, "[0.50, 0.80, 0.65, 0.83]"),  # shifted y0 bbox
                (3, 6, "[0.50, 0.20, 0.65, 0.23]"),  # C3 pointing to B3 bbox!
                (4, 6, "[0.00, 0.00, 0.10, 0.10]"),  # wrong C4 bbox
                (2, 6, "invalid"),  # unparseable bbox
                (2, 9, "deadbeef00000000"),  # wrong SHA
                (3, 9, "0000000000000000"),  # wrong SHA
                (4, 9, ""),  # empty SHA
                (2, 3, "B9"),  # wrong cell ref
                (3, 3, "C9"),  # wrong cell ref
                (4, 2, "Wrong_Sheet"),  # wrong sheet ref
            ]):
                excel_mutations.append((
                    f"provenance_corrupt_{idx}",
                    lambda wb, r=row_i, c=col_i, v=bad_v: setattr(wb["Source_Provenance"].cell(row=r, column=c), "value", v),
                ))
            excel_mutations.append(("provenance_delete_row_2", lambda wb: wb["Source_Provenance"].delete_rows(2)))
            excel_mutations.append(("provenance_delete_row_3", lambda wb: wb["Source_Provenance"].delete_rows(3)))
            excel_mutations.append(("provenance_delete_row_4", lambda wb: wb["Source_Provenance"].delete_rows(4)))

            for m_name, mut_fn in excel_mutations:
                total_mutations += 1
                mut_path = Path(td) / f"{m_name}.xlsx"
                shutil.copy2(base_xlsx, mut_path)
                wb = openpyxl.load_workbook(str(mut_path))
                mut_fn(wb)
                wb.save(str(mut_path))
                wb.close()
                rep = evaluate_excel_workbook_strict(mut_path, spec)
                self.assertLess(rep["strictFidelityScore"], 1.0, f"Excel mutation '{m_name}' was NOT detected!")
                self.assertGreater(rep["failureCount"], 0, f"Excel mutation '{m_name}' had 0 failures!")
                detected_count += 1

        # 72-86. 15 One-to-One Table Evaluation Mutations (missing, duplicated, extra, shifted, cell omissions/swaps)
        base_tbl = ExpectedTableBox(
            "t1", 0, (0.10, 0.20, 0.90, 0.60), ("Account", "2024", "2025"),
            (("Account", "2024", "2025"), ("Cash", "100", "200"), ("Total", "100", "200")),
        )
        self.assertEqual(evaluate_tables_one_to_one([base_tbl], [base_tbl])["tableF1"], 1.0)
        self.assertEqual(evaluate_tables_one_to_one([base_tbl], [base_tbl])["cellF1"], 1.0)

        table_mutations = [
            ("missing_table", []),
            ("duplicated_table", [base_tbl, base_tbl]),
            ("extra_spurious_table", [base_tbl, ExpectedTableBox("t2", 0, (0.10, 0.70, 0.90, 0.90), ("X",), (("X",),))]),
            ("wrong_page_table", [ExpectedTableBox("t1", 1, base_tbl.box, base_tbl.headers, base_tbl.matrix)]),
            ("shifted_bbox_table", [ExpectedTableBox("t1", 0, (0.55, 0.65, 0.95, 0.95), base_tbl.headers, base_tbl.matrix)]),
            ("missing_row_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, base_tbl.matrix[:2])]),
            ("extra_row_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, base_tbl.matrix + (("Extra", "1", "2"),))]),
            ("missing_col_table", [ExpectedTableBox("t1", 0, base_tbl.box, ("Account", "2024"), tuple(r[:2] for r in base_tbl.matrix))]),
            ("extra_col_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers + ("Extra",), tuple(r + ("0",) for r in base_tbl.matrix))]),
            ("swapped_cols_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, (("Account", "2024", "2025"), ("Cash", "200", "100"), ("Total", "100", "200")))]),
            ("sign_flip_cell_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, (("Account", "2024", "2025"), ("Cash", "-100", "200"), ("Total", "100", "200")))]),
            ("omitted_cell_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, (("Account", "2024", "2025"), ("Cash", "", "200"), ("Total", "100", "200")))]),
            ("corrupt_header_table", [ExpectedTableBox("t1", 0, base_tbl.box, ("Account", "2024", "2026"), (("Account", "2024", "2026"), ("Cash", "100", "200"), ("Total", "100", "200")))]),
            ("swapped_rows_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, (("Account", "2024", "2025"), ("Total", "100", "200"), ("Cash", "100", "200")))]),
            ("wrong_label_cell_table", [ExpectedTableBox("t1", 0, base_tbl.box, base_tbl.headers, (("Account", "2024", "2025"), ("Debt", "100", "200"), ("Total", "100", "200")))]),
        ]
        for m_name, pred in table_mutations:
            total_mutations += 1
            r = evaluate_tables_one_to_one([base_tbl], pred)
            self.assertTrue(r["tableF1"] < 1.0 or r["cellF1"] < 1.0, f"Table mutation '{m_name}' NOT detected: {r}")
            detected_count += 1

        # 87-96. 10 Complete Reading-Order Mutations
        ro_base = ["Title", "Intro", "Section 1", "Body 1", "Section 2", "Body 2"]
        self.assertEqual(evaluate_complete_reading_order(ro_base, ro_base)["sequenceAccuracy"], 1.0)
        ro_mutations = [
            ["Intro", "Title", "Section 1", "Body 1", "Section 2", "Body 2"],
            ["Title", "Section 1", "Intro", "Body 1", "Section 2", "Body 2"],
            ["Title", "Intro", "Body 1", "Section 1", "Section 2", "Body 2"],
            ["Title", "Intro", "Section 2", "Body 2", "Section 1", "Body 1"],
            list(reversed(ro_base)),
            ro_base[:-1],
            ro_base[1:],
            ro_base + ["Spurious Block"],
            ["Title", "Intro", "Section 1", "Section 2", "Body 2"],
            ["Title", "Intro", "Section 1", "Body 1", "Section 2", "Wrong Tail"],
        ]
        for idx, pred in enumerate(ro_mutations):
            total_mutations += 1
            r = evaluate_complete_reading_order(ro_base, pred)
            self.assertTrue(r["sequenceAccuracy"] < 1.0 or r["kendallAgreement"] < 1.0, f"Reading order mutation {idx} missed!")
            detected_count += 1

        # 97-104. 8 Coordinate Mutations
        c_base = [("Title", (0.10, 0.05, 0.50, 0.10)), ("Amount", (0.70, 0.20, 0.85, 0.24)), ("Total", (0.70, 0.40, 0.85, 0.44))]
        self.assertEqual(evaluate_all_coordinates(c_base, c_base)["meanIou"], 1.0)
        coord_mutations = [
            [("Title", (0.30, 0.05, 0.70, 0.10)), c_base[1], c_base[2]],
            [c_base[0], ("Amount", (0.70, 0.30, 0.85, 0.34)), c_base[2]],
            [c_base[0], c_base[1], ("Total", (0.10, 0.40, 0.25, 0.44))],
            c_base[:2],  # missing box
            c_base + [("Extra", (0.10, 0.80, 0.20, 0.85))],  # extra box
            [("Title", (0.10, 0.05, 0.20, 0.07)), c_base[1], c_base[2]],  # shrunk box
            [c_base[0], ("Amount", (0.70, 0.40, 0.85, 0.44)), ("Total", (0.70, 0.20, 0.85, 0.24))],  # swapped boxes
            [],  # all dropped
        ]
        for idx, pred in enumerate(coord_mutations):
            total_mutations += 1
            r = evaluate_all_coordinates(c_base, pred)
            self.assertTrue(r["meanIou"] < 1.0 or r["coordFp"] > 0 or r["coordFn"] > 0, f"Coord mutation {idx} missed!")
            detected_count += 1

        # 105-110. 6 Document Structure Mutations
        s_base = [("title", "Balance Sheet"), ("heading", "Assets"), ("paragraph", "Cash verified."), ("footer", "Page 1")]
        self.assertEqual(evaluate_document_structure(s_base, s_base)["structureF1"], 1.0)
        struct_mutations = [
            [("paragraph", "Balance Sheet"), s_base[1], s_base[2], s_base[3]],
            [s_base[0], ("paragraph", "Assets"), s_base[2], s_base[3]],
            [s_base[0], s_base[1], ("heading", "Cash verified."), s_base[3]],
            [s_base[0], s_base[1], s_base[2], ("paragraph", "Page 1")],
            s_base[:-1],
            s_base + [("stamp", "DRAFT")],
        ]
        for idx, pred in enumerate(struct_mutations):
            total_mutations += 1
            r = evaluate_document_structure(s_base, pred)
            self.assertLess(r["structureF1"], 1.0, f"Structure mutation {idx} missed!")
            detected_count += 1

        # 111-114. 4 Confidence Calibration, High-Confidence Error & Abstention Mutations
        cal_good = [ConfidencePrediction(f"i{i}", 1.0, True, False) for i in range(5)]
        r_good = evaluate_confidence_and_abstentions(cal_good)
        self.assertEqual(r_good["overallAccuracy"], 1.0)
        self.assertEqual(r_good["highConfidenceErrorCount"], 0)
        self.assertEqual(r_good["expectedCalibrationError"], 0.0)

        cal_mutations = [
            # High-confidence wrong prediction!
            cal_good[:4] + [ConfidencePrediction("i4", 0.97, False, False)],
            # Abstention MUST NOT count as correct!
            cal_good[:4] + [ConfidencePrediction("i4", 0.50, False, True)],
            # Poorly calibrated (low confidence on correct predictions -> ECE > 0)
            [ConfidencePrediction(f"i{i}", 0.55, True, False) for i in range(5)],
            # All abstained -> overallAccuracy == 0.0
            [ConfidencePrediction(f"i{i}", 0.10, False, True) for i in range(5)],
        ]
        for idx, pred in enumerate(cal_mutations):
            total_mutations += 1
            r = evaluate_confidence_and_abstentions(pred)
            self.assertTrue(
                r["overallAccuracy"] < 1.0 or r["expectedCalibrationError"] > 0.0 or r["highConfidenceErrorCount"] > 0,
                f"Calibration mutation {idx} missed: {r}",
            )
            detected_count += 1

        self.assertGreaterEqual(total_mutations, 100, f"Expected >= 100 mutations, got {total_mutations}")
        self.assertEqual(detected_count, total_mutations)


if __name__ == "__main__":
    unittest.main()
