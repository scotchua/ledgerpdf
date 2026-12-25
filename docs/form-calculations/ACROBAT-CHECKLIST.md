# Adobe Acrobat Manual Verification Checklist: Form Calculations (FORM-05 / FC-4)

These four synthetic PDFs live under `docs/form-calculations/corpus/`. None contain real taxpayer data or custom JavaScript, only allowlisted Adobe Acrobat built-in `AFSimple_Calculate`, `AFNumber_*`, and `AFPercent_*` scripts.

**Last run: 2026-12-24, Acrobat 26.003.22210 (macOS), all steps below pass.** On a Mac with Acrobat, `python tools/delivery_validation/verify_acrobat_forms.py` repeats them on temporary copies.

To check by hand, open each PDF in **Adobe Acrobat Pro / Reader** (not a browser preview), edit the single input field listed below, press `Tab` to trigger recalculation, and record the exact result.

## Summary Matrix

| File | Acrobat Recalculates? | Single Edit | Expected Recalculated Display | Actual Acrobat Result |
|---|---|---|---|---|
| `01_schedule_c_chained_sums.pdf` | Yes (`SUM`) | Change `wages` from `$50,000.00` to `51000.00` | `gross_income`: `$52,250.75`, `total_expenses`: `($1,795.50)`, `combined_total`: `$50,455.25` | PASS |
| `02_invoice_exact_product_and_total.pdf` | Yes (`PRD`, `SUM`) | Change `qty_1` from `12` to `15` | `line1_total`: `$2,249.25`, `line2_total`: `($125.50)`, `invoice_total`: `$2,123.75` | PASS |
| `03_percent_rounding_and_cap.pdf` | Yes (`MIN`, `SUM`) | Change `tentative_ded` from `$18,450.56` to `12000.00` | `allowed_ded`: `$12,000.00`, `ded_total`: `$12,100.55` | PASS |
| `04_ledgerpdf_only_tax_worksheet.pdf` | No (`LedgerPDF only`) | Change `gross_income` from `$100,000.00` to `120000.00` | Calculated fields **do not change** in Acrobat (no `/AA /C` emitted; LedgerPDF recomputes to `net_income`: `$95,000.00`, `tax_due`: `$19,950.00`, `eff_rate`: `16.63%`, `eff_credit`: `$500.00`) | PASS |

## Detailed Steps per File

1. **`01_schedule_c_chained_sums.pdf`**
   - Initial check: verify `wages` = `$50,000.00`, `interest` = `$1,250.75`, `gross_income` = `$51,250.75`, `total_expenses` = `($1,795.50)`, `opt_credit` = blank, `combined_total` = `$49,455.25`.
   - Edit `wages` to `51000.00`, press `Tab`.
   - Confirm `gross_income` updates to `$52,250.75` and `combined_total` updates to `$50,455.25`.
   - Confirm no JavaScript security warning appears.

2. **`02_invoice_exact_product_and_total.pdf`**
   - Initial check: `qty_1` = `12`, `price_1` = `$149.95`, `line1_total` = `$1,799.40`, `qty_2` = `-2`, `price_2` = `$62.75`, `line2_total` = `($125.50)`, `invoice_total` = `$1,673.90`.
   - Edit `qty_1` to `15`, press `Tab`.
   - Confirm `line1_total` updates to `$2,249.25` and `invoice_total` updates to `$2,123.75`.
   - Clear `price_1`, press `Tab`. Confirm `line1_total` shows `$0.00`, not the quantity.

3. **`03_percent_rounding_and_cap.pdf`**
   - Initial check: `tax_rate` = `21.00%`, `yoy_change` = `-5.25%`, `zero_pct` = `0.00%`, `tentative_ded` = `$18,450.56` (rounded half-up from `18450.555`), `statutory_cap` = `$15,000.00`, `allowed_ded` = `$15,000.00`, `base_amt` = `$100.55` (rounded down from `100.554`), `carryover` = blank, `ded_total` = `$15,100.55`.
   - Edit `tentative_ded` to `12000.00`, press `Tab`.
   - Confirm `allowed_ded` updates to `$12,000.00` and `ded_total` updates to `$12,100.55`.
   - Clear `statutory_cap`, press `Tab`. Confirm `allowed_ded` shows `$0.00`.
   - Type `100.554` in `base_amt`, press `Tab`, and write down `ded_total`. LedgerPDF rounds what is typed to the decimals the box shows. Acrobat may add the unrounded number. With one unrounded box the totals shown agree. With several, they can differ by a cent.

4. **`04_ledgerpdf_only_tax_worksheet.pdf`**
   - Initial check: `net_income` = `$75,000.00`, `tax_due` = `$15,750.00`, `eff_rate` = `15.75%`, `eff_credit` = `$500.00`.
   - Edit `gross_income` to `120000.00`, press `Tab`.
   - Confirm Acrobat leaves `net_income`, `tax_due`, `eff_rate`, and `eff_credit` unchanged (no `/AA /C` scripts were written because `difference`, fractional `product`, `percent`, and `if_blank` are labeled `LedgerPDF only`).
   - Re-open the saved PDF in LedgerPDF and confirm LedgerPDF recomputes exact cent results listed in the table above.
