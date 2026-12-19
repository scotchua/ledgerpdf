#!/usr/bin/env python3
"""Hidden Electron E2E verification for human section sign-offs and visual staleness.

Run with system python3 (which has Playwright) — uses engine/.venv/bin/python
for synthetic 4-page PDF generation and independent pikepdf/pypdfium2 inspection
and page-2 image pixel mutation.

Zero visible windows, zero focus changes, zero physical print jobs, zero
clipboard access, zero network calls, and zero touches to active user documents.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from playwright.sync_api import expect

SCRIPT_DIR = Path(__file__).resolve().parent
APP_DIR = SCRIPT_DIR.parent
REPO_DIR = APP_DIR.parent
VENV_PYTHON = (
    REPO_DIR / "engine" / ".venv" / "Scripts" / "python.exe"
    if os.name == "nt"
    else REPO_DIR / "engine" / ".venv" / "bin" / "python"
)
FONT_PATH = APP_DIR / "src" / "renderer" / "public" / "pdfjs" / "standard_fonts" / "LiberationSans-Regular.ttf"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

sys.path.insert(0, str(SCRIPT_DIR))
from lib.hidden_cdp import hidden_electron, hidden_test_directory  # noqa: E402


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def run_venv_json(code: str, *args: str) -> dict:
    proc = subprocess.run(
        [str(VENV_PYTHON), "-c", code, *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def make_four_page_fixture(pdf_path: Path) -> dict:
    """Create a synthetic 4-page single-source PDF with a visible raster image on page 2."""
    code = r"""
from io import BytesIO
import json
from pathlib import Path
import sys

from PIL import Image
import pikepdf
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

out = Path(sys.argv[1])
font_file = Path(sys.argv[2])
pdfmetrics.registerFont(TTFont("LibSans", str(font_file)))

tmp = out.with_suffix(".raw.pdf")
c = canvas.Canvas(str(tmp), pagesize=(612, 792), initialFontName="LibSans", initialFontSize=11, invariant=1)
c.setTitle("Synthetic Section Sign-off Workpaper")

# Page 1
c.drawString(72, 720, "Synthetic Section Sign-off Workpaper")
c.drawString(72, 695, "Page 1 — Lead Sheet Summary")
c.drawString(72, 670, "Prepared for automated hidden verification only.")
c.showPage()

# Page 2: text + visible embedded raster image
c.drawString(72, 720, "Page 2 — Embedded Image Evidence")
c.drawString(72, 695, "Reference ID: SYNTH-IMG-002")
c.drawString(72, 670, "Stated balance: $12,345.00")
img = Image.new("RGB", (120, 80), color=(24, 92, 204))
buf = BytesIO()
img.save(buf, format="PNG")
buf.seek(0)
c.drawImage(ImageReader(buf), 72, 360, width=240, height=160)
c.showPage()

# Page 3
c.drawString(72, 720, "Page 3 — Supporting Schedule")
c.drawString(72, 695, "Variance check: $0.00")
c.showPage()

# Page 4
c.drawString(72, 720, "Page 4 — Closing Notes")
c.drawString(72, 695, "End of synthetic 4-page single-source PDF.")
c.showPage()
c.save()

with pikepdf.open(tmp) as pdf:
    p2_res = pdf.pages[1].obj.get("/Resources")
    p2_images = 0
    if p2_res and "/XObject" in p2_res:
        for _, xo in p2_res["/XObject"].items():
            if xo.get("/Subtype") == pikepdf.Name("/Image"):
                p2_images += 1
    pdf.save(out, object_stream_mode=pikepdf.ObjectStreamMode.disable, deterministic_id=True)
    pages = len(pdf.pages)

tmp.unlink(missing_ok=True)
assert pages == 4, f"Expected 4 pages, got {pages}"
assert p2_images >= 1, f"Expected image on page 2, got {p2_images}"
print(json.dumps({"ok": True, "pages": pages, "page2Images": p2_images}))
"""
    return run_venv_json(code, str(pdf_path), str(FONT_PATH))


def mutate_page2_image_pixels(signed_pdf: Path, tampered_pdf: Path) -> dict:
    """Externally alter visible page-2 image pixels in a separate copy, preserving text and geometry."""
    code = r"""
import hashlib
import json
from pathlib import Path
import sys
import zlib

import pikepdf
import pypdfium2 as pdfium

src = Path(sys.argv[1])
dst = Path(sys.argv[2])


def inspect_pdf(path: Path) -> dict:
    with pikepdf.open(path) as pdf:
        geometry = []
        for idx, page in enumerate(pdf.pages):
            def box(name: str) -> list[float]:
                try:
                    return [round(float(v), 3) for v in page[name]]
                except (KeyError, AttributeError):
                    return []
            media = box("/MediaBox")
            crop = box("/CropBox") or media
            rotate = int(page.get("/Rotate", 0)) % 360
            geometry.append({"index": idx, "media": media, "crop": crop, "rotate": rotate})

    doc = pdfium.PdfDocument(str(path))
    texts = []
    visual_hashes = []
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                tp = page.get_textpage()
                try:
                    texts.append(tp.get_text_range())
                finally:
                    tp.close()
                bitmap = page.render(
                    scale=1.0,
                    draw_annots=False,
                    may_draw_forms=False,
                    fill_color=(255, 255, 255, 255),
                )
                try:
                    pil_img = bitmap.to_pil()
                    try:
                        rgb = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
                        try:
                            visual_hashes.append(hashlib.sha256(rgb.tobytes()).hexdigest())
                        finally:
                            if rgb is not pil_img:
                                rgb.close()
                    finally:
                        pil_img.close()
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        doc.close()
    return {"pages": len(geometry), "geometry": geometry, "texts": texts, "visualHashes": visual_hashes}


def replace_first_image(resources, seen: set) -> bool:
    if not resources or "/XObject" not in resources:
        return False
    xobjects = resources["/XObject"]
    for key in list(xobjects.keys()):
        xo = xobjects[key]
        objgen = getattr(xo, "objgen", None)
        if objgen in seen:
            continue
        if objgen is not None:
            seen.add(objgen)
        subtype = xo.get("/Subtype")
        if subtype == pikepdf.Name("/Image"):
            width = int(xo["/Width"])
            height = int(xo["/Height"])
            raw = bytes([220, 32, 32]) * (width * height)
            xo.write(zlib.compress(raw), filter=pikepdf.Name("/FlateDecode"))
            xo[pikepdf.Name("/ColorSpace")] = pikepdf.Name("/DeviceRGB")
            xo[pikepdf.Name("/BitsPerComponent")] = 8
            for extra in ("/DecodeParms", "/Decode", "/SMask", "/Mask"):
                if extra in xo:
                    del xo[extra]
            return True
        if subtype == pikepdf.Name("/Form"):
            if replace_first_image(xo.get("/Resources"), seen):
                return True
    return False


before = inspect_pdf(src)
with pikepdf.open(src) as pdf:
    assert len(pdf.pages) == 4, f"Expected 4 pages in signed binder, got {len(pdf.pages)}"
    replaced = replace_first_image(pdf.pages[1].obj.get("/Resources"), set())
    assert replaced, "Could not locate an /Image XObject on page 2 to mutate"
    pdf.save(dst)

after = inspect_pdf(dst)
assert after["pages"] == 4, f"Expected 4 pages after mutation, got {after['pages']}"
assert before["geometry"] == after["geometry"], "Page geometry changed during image pixel mutation"
assert before["texts"] == after["texts"], "Extracted page text changed during image pixel mutation"
assert before["visualHashes"][1] != after["visualHashes"][1], "Page 2 rendered pixels did not change"
assert before["visualHashes"][0] == after["visualHashes"][0], "Page 1 rendered pixels unexpectedly changed"
assert before["visualHashes"][2] == after["visualHashes"][2], "Page 3 rendered pixels unexpectedly changed"
assert before["visualHashes"][3] == after["visualHashes"][3], "Page 4 rendered pixels unexpectedly changed"

print(json.dumps({
    "ok": True,
    "geometryPreserved": True,
    "textPreserved": True,
    "page2VisualBefore": before["visualHashes"][1],
    "page2VisualAfter": after["visualHashes"][1],
}))
"""
    return run_venv_json(code, str(signed_pdf), str(tampered_pdf))


def open_coverage_signoffs(page):
    page.locator(".review-binder-button").first.click()
    review_dlg = page.get_by_role("dialog", name="Review center")
    expect(review_dlg).to_be_visible(timeout=20000)
    review_dlg.get_by_role("button", name="Coverage", exact=True).click()
    signoffs = review_dlg.locator(".section-signoffs")
    expect(signoffs).to_be_visible(timeout=20000)
    return review_dlg, signoffs


def open_sendout_signoffs(page):
    page.keyboard.press("ControlOrMeta+e")
    preflight = page.get_by_role("dialog", name="Send-out readiness")
    expect(preflight).to_be_visible(timeout=20000)
    group = preflight.locator('.preflight-group[aria-label="Section sign-offs"]')
    expect(group).to_be_visible(timeout=10000)
    return preflight, group


def assert_current_signoffs_in_coverage(signoffs, prep_date: str, rev_date: str) -> None:
    expect(signoffs).to_contain_text(f"Preparer AB · {prep_date} · Reviewer CD · {rev_date}", timeout=10000)
    expect(signoffs.locator("details.review-resolved")).to_have_count(0)


def assert_current_signoffs_in_sendout(group, prep_date: str, rev_date: str) -> None:
    expect(group).to_contain_text(f"Preparer AB · {prep_date}", timeout=10000)
    expect(group).to_contain_text(f"Reviewer CD · {rev_date}", timeout=10000)
    expect(group.locator(".preflight-row.attention")).to_have_count(0)
    text = group.inner_text()
    assert "Not counted as signed" not in text, f"Unexpected stale text in send-out preflight: {text!r}"
    assert "changed after sign-off" not in text, f"Unexpected stale text in send-out preflight: {text!r}"


def assert_stale_signoffs_in_coverage(signoffs, prep_date: str, rev_date: str) -> None:
    expect(signoffs).to_contain_text("Preparer Not signed · Reviewer Not signed · 4 pages", timeout=10000)
    history = signoffs.locator("details.review-resolved")
    expect(history).to_have_count(1)
    expect(history.locator("summary")).to_contain_text("2 earlier sign-offs not counted as current")
    history.locator("summary").click()
    notes = history.locator(".review-note")
    expect(notes).to_have_count(2)
    history_text = history.inner_text()
    assert f"Preparer AB · {prep_date}" in history_text, f"Missing stale preparer record: {history_text!r}"
    assert f"Reviewer CD · {rev_date}" in history_text, f"Missing stale reviewer record: {history_text!r}"
    assert history_text.count("Page evidence changed after sign-off") == 2, (
        f"Expected both roles marked evidence-changed: {history_text!r}"
    )


def assert_stale_signoffs_in_sendout(group, prep_date: str, rev_date: str) -> None:
    expect(group).to_contain_text("Preparer not signed · Reviewer not signed", timeout=10000)
    stale_rows = group.locator(".preflight-row.attention")
    expect(stale_rows).to_have_count(2)
    group_text = group.inner_text()
    assert f"Preparer AB · {prep_date}: Page evidence changed after sign-off. Not counted as signed." in group_text, (
        f"Missing stale preparer send-out row: {group_text!r}"
    )
    assert f"Reviewer CD · {rev_date}: Page evidence changed after sign-off. Not counted as signed." in group_text, (
        f"Missing stale reviewer send-out row: {group_text!r}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-json", type=Path, default=None)
    args = parser.parse_args()

    results: dict = {"ok": False, "steps": {}}

    with hidden_test_directory("lpdf-signoff-hidden-") as work:
        src_pdf = work / "synthetic_signoff_source.pdf"
        signed_binder = work / "signed_binder.pdf"
        tampered_binder = work / "signed_binder_page2_image_changed.pdf"

        userdata_sign = work / "run-sign" / "userdata"
        userdata_reopen = work / "run-reopen" / "userdata"
        userdata_tampered = work / "run-tampered" / "userdata"
        for d in (userdata_sign, userdata_reopen, userdata_tampered):
            d.mkdir(parents=True, exist_ok=True)

        results["fixture"] = make_four_page_fixture(src_pdf)
        src_hash_before = file_sha256(src_pdf)

        # 1. Fresh hidden Electron: open synthetic source, record Preparer AB + Reviewer CD, verify preflight, save binder
        extra_env = {
            "WPT_DEV_OPEN": str(src_pdf),
            "WPT_DEV_BINDER_SAVE_SEQUENCE": json.dumps([str(signed_binder)]),
        }
        with hidden_electron(APP_DIR, None, userdata_sign, extra_env=extra_env) as page:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 4", timeout=45000)

            review_dlg, signoffs = open_coverage_signoffs(page)
            expect(signoffs).to_contain_text("Preparer Not signed · Reviewer Not signed · 4 pages", timeout=10000)

            # Preparer sign-off: AB
            signoffs.locator("button", has_text="Preparer sign-off…").first.click()
            prep_initials = signoffs.locator('input[aria-label^="Initials"]')
            prep_initials.fill("AB")
            prep_date = signoffs.locator('input[aria-label^="Date"]').input_value()
            assert DATE_RE.fullmatch(prep_date), f"Unexpected preparer date: {prep_date!r}"
            signoffs.get_by_role("button", name="Confirm Preparer sign-off").click()
            expect(signoffs).to_contain_text(f"Preparer AB · {prep_date}", timeout=10000)

            # Reviewer sign-off: CD
            signoffs.locator("button", has_text="Reviewer sign-off…").first.click()
            rev_initials = signoffs.locator('input[aria-label^="Initials"]')
            rev_initials.fill("CD")
            rev_date = signoffs.locator('input[aria-label^="Date"]').input_value()
            assert DATE_RE.fullmatch(rev_date), f"Unexpected reviewer date: {rev_date!r}"
            signoffs.get_by_role("button", name="Confirm Reviewer sign-off").click()
            assert_current_signoffs_in_coverage(signoffs, prep_date, rev_date)

            # Close Review center and verify Send-out preflight
            page.keyboard.press("Escape")
            expect(review_dlg).to_be_hidden(timeout=10000)

            preflight, group = open_sendout_signoffs(page)
            assert_current_signoffs_in_sendout(group, prep_date, rev_date)

            # Close Send-out preflight and save editable binder
            page.keyboard.press("Escape")
            expect(preflight).to_be_hidden(timeout=10000)

            page.keyboard.press("ControlOrMeta+s")
            expect(page.locator("footer.statusbar")).to_contain_text(
                f"Saved {signed_binder.name} — 4 pages",
                timeout=30000,
            )
            assert signed_binder.exists() and signed_binder.stat().st_size > 0, "Signed binder was not written"

        signed_hash_before = file_sha256(signed_binder)
        results["steps"]["signAndSave"] = {
            "preparer": {"initials": "AB", "date": prep_date},
            "reviewer": {"initials": "CD", "date": rev_date},
            "signedBinderBytes": signed_binder.stat().st_size,
        }

        # 2. Second fresh hidden Electron: reopen saved binder via hidden_electron binder argument
        with hidden_electron(APP_DIR, signed_binder, userdata_reopen) as page:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 4", timeout=45000)

            review_dlg, signoffs = open_coverage_signoffs(page)
            assert_current_signoffs_in_coverage(signoffs, prep_date, rev_date)
            page.keyboard.press("Escape")
            expect(review_dlg).to_be_hidden(timeout=10000)

            preflight, group = open_sendout_signoffs(page)
            assert_current_signoffs_in_sendout(group, prep_date, rev_date)
            page.keyboard.press("Escape")
            expect(preflight).to_be_hidden(timeout=10000)

        results["steps"]["reopenCurrent"] = {"coverageCurrent": True, "sendOutCurrent": True}

        # 3. Externally alter visible page-2 image pixels in a separate copy, preserving text & geometry
        results["steps"]["externalPage2ImageMutation"] = mutate_page2_image_pixels(signed_binder, tampered_binder)

        # 4. Third fresh hidden Electron: open tampered copy and assert both roles are stale & not counted
        with hidden_electron(APP_DIR, tampered_binder, userdata_tampered) as page:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 4", timeout=45000)

            review_dlg, signoffs = open_coverage_signoffs(page)
            assert_stale_signoffs_in_coverage(signoffs, prep_date, rev_date)
            page.keyboard.press("Escape")
            expect(review_dlg).to_be_hidden(timeout=10000)

            preflight, group = open_sendout_signoffs(page)
            assert_stale_signoffs_in_sendout(group, prep_date, rev_date)
            page.keyboard.press("Escape")
            expect(preflight).to_be_hidden(timeout=10000)

        results["steps"]["reopenTamperedStale"] = {
            "coverageBothStale": True,
            "sendOutBothStaleAndNotCounted": True,
        }

        # 5. Verify source PDF and original signed binder hashes remain completely intact
        src_hash_after = file_sha256(src_pdf)
        signed_hash_after = file_sha256(signed_binder)
        tampered_hash = file_sha256(tampered_binder)
        assert src_hash_after == src_hash_before, "Original source PDF hash changed!"
        assert signed_hash_after == signed_hash_before, "Original signed binder hash changed!"
        assert tampered_hash != signed_hash_before, "Tampered copy hash unexpectedly matched signed binder!"

        results["hashes"] = {
            "sourceSha256": src_hash_after,
            "sourceIntact": True,
            "signedBinderSha256": signed_hash_after,
            "signedBinderIntact": True,
            "tamperedCopySha256": tampered_hash,
        }

    results["ok"] = True
    out_text = json.dumps(results, indent=2)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(out_text + "\n", encoding="utf-8")
    print(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
