"""Guarded desktop check for the fractional-cent case in the fixed form corpus.

Use spike/check_background_verification.py and an interpreter with pikepdf and
Playwright. Only the synthetic PDF chooser and save destination are used.
"""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from shutil import copyfile

import pikepdf
from playwright.sync_api import expect

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
SOURCE = APP.parent / "docs/form-calculations/corpus/03_percent_rounding_and_cap.pdf"


def readback(path):
    result = {}
    with pikepdf.open(path) as pdf:
        for field in pdf.Root.AcroForm.Fields:
            name = str(field.T)
            assert name not in result, name
            painted = "".join(str(args[0]) for args, op in pikepdf.parse_content_stream(field.AP.N)
                              if str(op) == "Tj")
            result[name] = (str(field.get("/V", "")), painted)
    return result


def exercise(page, output):
    click_pdf_tool(page, ".form-copy-trigger")
    panel = page.locator(".form-copy-workspace")
    panel.get_by_role("button", name=re.compile(r"^Choose (a PDF form|a saved PDF|another PDF)…$")).click()
    fields = panel.locator(".form-copy-field-list button")
    fields.first.wait_for(timeout=30000)
    for name, value in [("base_amt", "200.554"), ("carryover", "0.004")]:
        fields.filter(has_text=name).click()
        panel.get_by_role("textbox", name="New text").fill(value)
        panel.get_by_role("button", name="Add to queue").click()

    toggle = panel.get_by_role("checkbox", name=re.compile("Keep extra decimal places", re.I))
    expect(toggle).not_to_be_checked()
    calc = panel.get_by_role("region", name="Recalculation preview")
    preview = panel.get_by_role("region", name="Filled form preview")
    save = panel.get_by_role("button", name="Save filled copy…")
    for exact in [False, True, False, True]:
        if toggle.is_checked() != exact:
            toggle.press("Space")
            expect(calc).to_be_hidden()
            expect(preview).to_be_hidden()
            expect(save).to_have_count(0)
        expected = "$15,200.56" if exact else "$15,200.55"
        panel.get_by_role("button", name="Preview recalculation", exact=True).click()
        expect(calc).to_contain_text(expected, timeout=30000)
        panel.get_by_role("button", name="Preview filled form (2 fields)").click()
        expect(preview).to_contain_text(expected, timeout=30000)
        entries = preview.get_by_role("group", name="Calculation inputs")
        if exact:
            expect(entries).to_contain_text("200.554")
            expect(entries).to_contain_text("0.004")
        else:
            expect(entries).to_have_count(0)
        assert not output.exists()
        print("Preview", exact, expected, flush=True)
    save.click()
    panel.get_by_text("Filled form copy saved").wait_for(timeout=30000)
    assert output.is_file()


def save_signed_case(root, source, destination, *, clear):
    root.mkdir()
    unchanged = sha256(source.read_bytes()).digest()
    with hidden_electron(APP, None, root / "profile", {
        "WPT_DEV_OPEN": str(APP.parent / "tools/document-intelligence/frozen-cross-platform-kit/pdfs/m99_native_bal_01.pdf"),
        "WPT_DEV_FORM_COPY_SOURCE": str(source),
        "WPT_DEV_FORM_COPY_SAVE": str(destination),
    }) as page:
        click_pdf_tool(page, ".form-copy-trigger")
        panel = page.locator(".form-copy-workspace")
        panel.get_by_role("button", name=re.compile(r"^Choose (a PDF form|a saved PDF|another PDF)…$")).click()
        edits = {"carryover": ""} if clear else {"base_amt": "-0.004", "carryover": "-0.004"}
        for name, value in edits.items():
            button = panel.locator(".form-copy-field-list button").filter(has_text=name)
            if clear:
                expect(button).to_contain_text("-$0.00")
                expect(button).to_have_accessible_name(re.compile(r"-\$0\.00"))
            button.click()
            if clear:
                expect(panel.get_by_role("textbox", name="New text")).to_have_value("-$0.00")
            panel.get_by_role("textbox", name="New text").fill(value)
            panel.get_by_role("button", name="Add to queue").click()
        panel.get_by_role("checkbox", name=re.compile("Keep extra decimal places", re.I)).press("Space")
        panel.get_by_role("button", name=re.compile("^Preview filled form")).click()
        preview = panel.get_by_role("region", name="Filled form preview")
        try:
            expect(preview).to_contain_text("$15,000.00" if clear else "$14,999.99", timeout=15000)
        except AssertionError:
            print("Visible error", panel.get_by_role("alert").all_text_contents(), flush=True)
            raise
        if clear:
            expect(preview.locator(".form-copy-values")).to_contain_text("Before -$0.00")
        if not clear:
            expect(preview).to_contain_text("-$0.00")
        preview.get_by_role("button", name="Save filled copy…").click()
        panel.get_by_text("Filled form copy saved").wait_for(timeout=30000)
    assert sha256(source.read_bytes()).digest() == unchanged
    boxes = readback(destination)
    assert boxes["base_amt"] == ("-0.004", "-$0.00")
    assert boxes["carryover"] == (("", "") if clear else ("-0.004", "-$0.00"))
    assert boxes["ded_total"] == (("14999.996", "$15,000.00") if clear else ("14999.992", "$14,999.99"))
    print("PASS signed input and cleared field" if clear else "PASS signed inputs", flush=True)


def main():
    digest = sha256(SOURCE.read_bytes()).digest()
    with hidden_test_directory("ledgerpdf-typed-precision-") as root:
        source = root / "Calculated worksheet.pdf"
        output = root / "Filled worksheet.pdf"
        copyfile(SOURCE, source)
        with hidden_electron(APP, None, root / "profile", {
            "WPT_DEV_OPEN": str(APP.parent / "tools/document-intelligence/frozen-cross-platform-kit/pdfs/m99_native_bal_01.pdf"),
            "WPT_DEV_FORM_COPY_SOURCE": str(source),
            "WPT_DEV_FORM_COPY_SAVE": str(output),
        }) as page:
            exercise(page, output)
        assert sha256(SOURCE.read_bytes()).digest() == digest == sha256(source.read_bytes()).digest()
        before, after = readback(source), readback(output)
        assert before.keys() == after.keys()
        expected = {"base_amt": ("200.554", "$200.55"), "carryover": ("0.004", "$0.00"),
                    "ded_total": ("15200.558", "$15,200.56")}
        for k, (raw, painted) in after.items():
            if k in expected:
                assert (Decimal(raw), painted) == (Decimal(expected[k][0]), expected[k][1]), (k, raw, painted)
            else:
                assert before[k] == after[k], (k, before[k], after[k])
        print("PASS raw values, appearances, unaffected fields, source preservation", flush=True)
        signed = root / "Signed values.pdf"
        save_signed_case(root / "signed", source, signed, clear=False)
        save_signed_case(root / "clear", signed, root / "Cleared.pdf", clear=True)


if __name__ == "__main__":
    main()
