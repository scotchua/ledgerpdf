"""Hidden Electron E2E test for Split PDF (NAV-05)."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import uuid

from lib.hidden_cdp import hidden_electron

APP = Path(__file__).resolve().parents[1]
ENGINE = APP.parent / "engine"
PY = ENGINE / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def make_fixture(src_pdf: Path, binder_pdf: Path) -> None:
    script = """
import sys
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
import pikepdf
from pikepdf import Array, Dictionary, Name, OutlineItem
from workpaper_engine.binder import export_binder

dst, binder = Path(sys.argv[1]), Path(sys.argv[2])
raw = dst.with_suffix('.raw.pdf')
c = Canvas(str(raw), pagesize=(612, 792), invariant=1)
for i in range(4):
    c.setFont('Helvetica', 13)
    c.drawString(72, 700, f'Desktop Split Page {i + 1}')
    c.showPage()
c.save()
with pikepdf.open(raw) as pdf:
    with pdf.open_outline() as ol:
        ol.root.append(OutlineItem('Section 1', Array([pdf.pages[0].obj, Name('/Fit')])))
        ol.root.append(OutlineItem('Section 2', Array([pdf.pages[2].obj, Name('/Fit')])))
    link = pdf.make_indirect(Dictionary(
        Type=Name('/Annot'),
        Subtype=Name('/Link'),
        Rect=Array([72, 640, 220, 660]),
        Dest=Array([pdf.pages[3].obj, Name('/Fit')]),
    ))
    pdf.pages[0].obj[Name('/Annots')] = Array([link])
    pdf.save(dst)
raw.unlink()

session = {
    'formatVersion': 2,
    'title': 'Split Desktop Host Binder',
    'sources': [{'id': 's1', 'name': dst.name, 'pages': 4}],
    'pages': [{'id': f'pg_{i+1}', 'source': 's1', 'index': i, 'rotate': 0} for i in range(4)],
    'marks': [],
    'tapes': [],
    'bookmarks': [],
}
export_binder({
    'sources': {'s1': str(dst)},
    'pages': session['pages'],
    'annotations': [],
    'bookmarks': [],
    'output': str(binder),
    'session': session,
})
"""
    res = subprocess.run([str(PY), "-c", script, str(src_pdf), str(binder_pdf)], cwd=ENGINE, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr or res.stdout


def main() -> int:
    work = APP / f".split-desktop-verify-{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True)
    try:
        src_pdf = work / "sample.pdf"
        binder_pdf = work / "open-binder.pdf"
        out_dir = work / "out"
        handoff_dir = work / "handoff-out"
        handoff_file = work / "split-handoffs.json"
        fake_home = work / "home"
        userdata = work / "userdata"
        out_dir.mkdir()
        handoff_dir.mkdir()
        userdata.mkdir()
        roots_dir = fake_home / "Library" / "Application Support" / "workpaper-binder" if sys.platform == "darwin" else fake_home / ".config" / "workpaper-binder"
        roots_dir.mkdir(parents=True)
        (roots_dir / "agent-roots.json").write_text(json.dumps({"roots": [str(work.resolve())]}), encoding="utf-8")
        make_fixture(src_pdf, binder_pdf)
        orig_bytes = src_pdf.read_bytes()
        src_sha = sha256(orig_bytes).hexdigest()
        handoff_item = [{
            "id": "sph_desktop_test",
            "status": "pending",
            "params": {
                "path": str(src_pdf.resolve()),
                "output_dir": str(handoff_dir.resolve()),
                "mode": "bookmarks",
                "pages_per_part": None,
                "prefix": "",
                "expected_sha256": src_sha,
            },
            "reason": "Review split proposal before running",
            "proposedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }]
        handoff_file.write_text(json.dumps(handoff_item), encoding="utf-8")

        with hidden_electron(
            APP,
            binder_pdf,
            userdata,
            extra_env={
                "HOME": str(fake_home),
                "XDG_CONFIG_HOME": str(fake_home / ".config"),
                "WPT_SPLIT_PDF_HANDOFF_FILE": str(handoff_file),
                "WPT_TEST_SPLIT_OPEN_PDF": str(src_pdf),
                "WPT_TEST_SPLIT_OUTPUT_DIR": str(out_dir),
            },
        ) as page:
            page.locator(".pdf-tools-trigger").wait_for(timeout=60000)
            page.locator(".pdf-tools-trigger").click()
            page.locator(".split-pdf-trigger").wait_for(timeout=10000)
            page.locator(".split-pdf-trigger").click()

            dialog = page.locator(".split-pdf-dialog")
            dialog.wait_for(timeout=10000)

            # SPL-2: verify the agent proposal card displays source PDF, output folder, file list, and warnings
            card = page.locator(".split-pdf-handoff-card")
            card.wait_for(timeout=20000)
            card.locator(".split-pdf-handoff-files li").first.wait_for(timeout=20000)
            card_text = card.inner_text()
            assert "sample.pdf" in card_text, f"Missing source PDF name in proposal card: {card_text}"
            assert "handoff-out" in card_text, f"Missing output folder name in proposal card: {card_text}"
            assert card.locator(".split-pdf-handoff-files li").count() == 2, f"Expected 2 planned files in card: {card_text}"
            assert "link(s) will be removed" in card_text.lower(), f"Missing preview warning in proposal card: {card_text}"

            page.locator(".split-pdf-choose-src").click()
            page.locator(".split-pdf-controls .split-pdf-meta").wait_for(timeout=15000)
            assert "4 page(s)" in page.locator(".split-pdf-controls .split-pdf-meta").inner_text()

            page.locator(".split-pdf-choose-dir").click()
            page.wait_for_function(
                "() => document.querySelector('.split-pdf-choose-dir')?.textContent?.includes('Folder:')",
                timeout=10000,
            )

            page.locator(".split-pdf-preview-btn").click()
            page.locator(".split-pdf-table tbody tr").first.wait_for(timeout=20000)
            row_count = page.locator(".split-pdf-table tbody tr").count()
            assert row_count == 2, f"Expected 2 preview rows, got {row_count}"

            nav_summary = page.locator(".split-pdf-nav-summary").inner_text()
            assert "1 removed" in nav_summary, f"Expected '1 removed' in nav summary, got: {nav_summary}"

            page.locator(".split-pdf-apply-btn").click()
            page.locator(".split-pdf-result").wait_for(timeout=25000)
            result_text = page.locator(".split-pdf-result").inner_text()
            assert "Saved 2 verified file(s)" in result_text, result_text

            pdfs = sorted(out_dir.glob("*.pdf"))
            assert len(pdfs) == 2, f"Expected 2 output PDFs, got {pdfs}"
            assert src_pdf.read_bytes() == orig_bytes, "Source PDF was modified"

            page.locator(".split-pdf-close").click()
            dialog.wait_for(state="detached", timeout=10000)

        print("PASS verify-split-pdf-desktop: all checks passed")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
