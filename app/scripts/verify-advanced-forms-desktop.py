"""Hidden real Electron end-to-end verification for FORM-04 & FORM-05.

Drives real Electron (WPT_DEV_SHOW_WINDOW='0', isolated profile/userdata) through:
1. Create a fillable PDF (FormAuthorWorkspace): open source, add text/date/dropdown/signature/checkbox,
   configure currency format & sum formula, test zoom + undo/redo + duplicate + tab order,
   run Draft Fill-Mode Test in memory, preview, cancel save, then save separate PDF copy, check return focus.
2. Fill a form in a copy (FormCopyWorkspace): open newly created PDF, inspect dependency links,
   fill inputs, run recalculation preview, queue changes, verify dependent recalculated total, save filled PDF.
3. Reopen saved filled PDF, override total, save override copy, and verify all outputs with multi-reader oracle.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import subprocess
import sys

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'


def make_fixtures(root: Path) -> tuple[Path, Path]:
    binder = root / 'open-binder.pdf'
    static_src = root / 'worksheet-static.pdf'
    res = subprocess.run([str(PYTHON), '-c', '''
import sys
from reportlab.pdfgen.canvas import Canvas
for idx, out in enumerate(sys.argv[1:]):
    c = Canvas(out, pagesize=(612, 792), invariant=1)
    c.setFont('Helvetica', 13)
    c.drawString(72, 740, 'Open binder untouched' if idx == 0 else 'Static Tax Schedule Page 1')
    c.showPage()
    if idx == 1:
        c.drawString(72, 740, 'Static Tax Schedule Page 2')
        c.showPage()
    c.save()
''', str(binder), str(static_src)], cwd=ENGINE, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr or res.stdout
    return binder, static_src


def _open_author_workspace(page):
    click_pdf_tool(page, '.form-author-trigger')
    panel = page.locator('#form-author-workspace')
    panel.wait_for(timeout=30000)
    panel.get_by_role('button', name='Choose a saved PDF…').click()
    panel.get_by_test_id('form-author-image').wait_for(timeout=30000)
    return panel


def run_author_flow(page, src: Path, out_authored: Path):
    src_before = sha256(src.read_bytes()).hexdigest()
    panel = _open_author_workspace(page)

    # 1. Add Income A (text, currency)
    panel.locator('#form-author-add-text').click()
    panel.locator('#form-author-field-name').fill('income_a')
    panel.locator('#form-author-format-kind').select_option('currency')

    # 2. Test Duplicate + Undo / Redo + Zoom
    panel.locator('#form-author-duplicate').click()
    assert panel.locator('#form-author-field-list button[data-draft-edit]').count() == 2
    panel.locator('#form-author-undo').click()
    assert panel.locator('#form-author-field-list button[data-draft-edit]').count() == 1
    panel.locator('#form-author-redo').click()
    assert panel.locator('#form-author-field-list button[data-draft-edit]').count() == 2
    panel.locator('#form-author-field-name').fill('income_b')
    panel.get_by_role('button', name='Zoom in').click()
    assert '125%' in panel.locator('.form-author-toolbar').inner_text()

    # Move income_b down cleanly so it does not overlap
    panel.locator('[aria-label^="Top edge, points from top"]').fill('115')

    # 3. Add total_rev calculated sum(income_a, income_b)
    panel.locator('#form-author-add-text').click()
    panel.locator('#form-author-field-name').fill('total_rev')
    panel.locator('#form-author-format-kind').select_option('currency')
    panel.locator('#form-author-calc-op').select_option('sum')
    panel.locator('#form-author-calc-fields').fill('income_a, income_b')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('170')

    # 3b. Add pct_even (percent, half_even, 2 decimals) beside total_rev to test AF-ipc-2 desktop E2E parity
    panel.locator('#form-author-add-text').click()
    panel.locator('#form-author-field-name').fill('pct_even')
    panel.locator('#form-author-format-kind').select_option('percent')
    panel.get_by_label('Rounding mode').select_option('half_even')
    panel.locator('[aria-label^="Left edge, points from left"]').fill('300')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('170')

    # 4. Add date, checkbox, dropdown, radio (with keyboard move), and blank signature
    panel.locator('#form-author-add-date').click()
    panel.locator('#form-author-field-name').fill('close_date')
    panel.locator('#form-author-date-format').select_option('MM/DD/YYYY')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('225')

    panel.locator('#form-author-add-checkbox').click()
    panel.locator('#form-author-field-name').fill('reviewed')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('280')

    panel.locator('#form-author-add-dropdown').click()
    panel.locator('#form-author-field-name').fill('entity_type')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('330')

    panel.locator('#form-author-add-radio').click()
    panel.locator('#form-author-field-name').fill('basis')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('390')
    panel.locator('[data-kind="radio"]').nth(1).focus()
    panel.locator('[aria-label^="Top edge, points from top"]').fill('390')
    # Test keyboard arrow key move on individual radio option box (AF-createUI2-4)
    radio_opt = panel.locator('[data-kind="radio"]').first
    before_aria = radio_opt.get_attribute('aria-label')
    radio_opt.focus()
    radio_opt.press('ArrowDown')
    assert radio_opt.get_attribute('aria-label') != before_aria

    panel.locator('#form-author-add-signature').click()
    panel.locator('#form-author-field-name').fill('prep_sig')
    panel.locator('[aria-label^="Top edge, points from top"]').fill('460')

    # 5. Toggle Tab Order view & verify badges (6 single boxes + dropdown + checkbox + 2 radio options = 10 badges)
    panel.locator('#form-author-tab-toggle').click()
    assert panel.locator('.form-author-tab-badge').count() == 10

    # 6. Run Draft Fill-Mode Test in memory before saving
    panel.locator('#form-author-test-draft').click()
    draft_panel = panel.get_by_role('region', name='Draft fill mode test')
    draft_panel.wait_for(timeout=15000)
    inputs = draft_panel.locator('input[type="text"]')
    inputs.nth(0).fill('200')
    inputs.nth(1).fill('150')
    inputs.nth(3).fill('1.005000000001%')
    draft_panel.get_by_placeholder('MM/DD/YYYY').fill('2026-04-15')
    draft_panel.locator('#form-author-run-draft').click()
    draft_panel.get_by_test_id('form-author-draft-result').wait_for(timeout=30000)
    draft_txt = draft_panel.get_by_test_id('form-author-draft-result').inner_text()
    assert '$350.00' in draft_txt and '1.01%' in draft_txt
    assert not out_authored.exists(), 'Draft fill test must not write to disk'
    draft_panel.get_by_role('button', name='Return to editor').click()

    # 7. Preview -> Change fields -> Preview -> Save
    panel.locator('#form-author-preview').click()
    panel.locator('#form-author-preview-region').wait_for(timeout=30000)
    panel.locator('#form-author-change').click()
    panel.locator('#form-author-preview').click()
    panel.locator('#form-author-preview-region').wait_for(timeout=30000)
    panel.locator('#form-author-save').click()
    panel.get_by_text('Fillable PDF saved').wait_for(timeout=30000)
    assert out_authored.exists() and sha256(src.read_bytes()).hexdigest() == src_before
    panel.locator('#form-author-done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def run_copy_and_override_flow(page, authored_pdf: Path, filled_pdf: Path):
    authored_before = sha256(authored_pdf.read_bytes()).hexdigest()
    click_pdf_tool(page, '.form-copy-trigger')
    panel = page.locator('.form-copy-workspace')
    panel.wait_for(timeout=30000)
    panel.get_by_role('button', name='Choose a PDF form…').click()
    panel.locator('.form-copy-field-list button').first.wait_for(timeout=30000)

    def select_by_name(name: str):
        btn = panel.locator('.form-copy-field-list button').filter(has_text=name)
        assert btn.count() == 1, f'Expected 1 field matching {name}'
        btn.click()

    # Inspect source dependency link on calculated field & verify signature disclaimer
    select_by_name('total_rev')
    assert 'income_a' in panel.locator('.form-copy-deps').inner_text()
    select_by_name('prep_sig')
    assert 'Unsigned blank signature placeholder' in panel.locator('.form-copy-editor').inner_text()

    # Fill all editable field kinds + queue
    for fname, val in [('income_a', '200'), ('income_b', '150'), ('pct_even', '1.005000000001%')]:
        select_by_name(fname)
        panel.get_by_role('textbox', name='New text').fill(val)
        panel.get_by_role('button', name='Add to queue').click()
    select_by_name('close_date')
    panel.get_by_role('textbox', name='New date').fill('2026-04-15')
    panel.get_by_role('button', name='Add to queue').click()
    select_by_name('reviewed')
    panel.get_by_role('checkbox', name='New checkbox value').check()
    panel.get_by_role('button', name='Add to queue').click()
    select_by_name('entity_type')
    panel.get_by_label('Dropdown selection').select_option('opt2')
    panel.get_by_role('button', name='Add to queue').click()
    select_by_name('basis')
    panel.get_by_role('radio', name='No').check()
    panel.get_by_role('button', name='Add to queue').click()

    # Queue manual override on total_rev & check recalculation preview
    select_by_name('total_rev')
    panel.get_by_role('textbox', name='Override calculated value').fill('999')
    panel.get_by_role('button', name='Queue override').click()
    panel.get_by_role('button', name='Preview recalculation').click()
    recalc_box = panel.get_by_role('region', name='Recalculation preview')
    recalc_box.wait_for(timeout=30000)
    assert '$999.00' in recalc_box.inner_text() and '$350.00' in recalc_box.inner_text()

    # Full visual preview & save filled+overridden copy
    panel.get_by_role('button', name='Preview filled form (7 fields)').click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert '$999.00' in preview.inner_text() and '1.01%' in preview.inner_text()
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    assert filled_pdf.exists() and sha256(authored_pdf.read_bytes()).hexdigest() == authored_before
    panel.get_by_role('button', name='Done').click()


def run_reset_override_flow(page, filled_pdf: Path, reset_pdf: Path):
    filled_before = sha256(filled_pdf.read_bytes()).hexdigest()
    click_pdf_tool(page, '.form-copy-trigger')
    panel = page.locator('.form-copy-workspace')
    panel.wait_for(timeout=30000)
    panel.get_by_role('button', name='Choose a PDF form…').click()
    panel.locator('.form-copy-field-list button').first.wait_for(timeout=30000)
    panel.locator('.form-copy-field-list button').filter(has_text='total_rev').click()
    assert '$999.00' in panel.locator('.form-copy-calc-box').inner_text()
    panel.get_by_role('button', name='Reset to calculated').click()
    panel.get_by_role('button', name='Preview filled form').click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert '$350.00' in preview.inner_text()
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    assert reset_pdf.exists() and sha256(filled_pdf.read_bytes()).hexdigest() == filled_before
    panel.get_by_role('button', name='Done').click()


def main() -> int:
    with hidden_test_directory('wpt-adv-forms-desktop-') as root:
        binder, static_src = make_fixtures(root)
        authored_pdf = root / 'authored.pdf'
        filled_pdf = root / 'filled.pdf'
        reset_pdf = root / 'reset.pdf'
        with hidden_electron(APP, None, root / 'profile-author', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_AUTHOR_SOURCE': str(static_src),
            'WPT_DEV_FORM_AUTHOR_SAVE': str(authored_pdf),
        }) as page:
            run_author_flow(page, static_src, authored_pdf)

        with hidden_electron(APP, None, root / 'profile-copy', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(authored_pdf),
            'WPT_DEV_FORM_COPY_SAVE': str(filled_pdf),
        }) as page:
            run_copy_and_override_flow(page, authored_pdf, filled_pdf)

        with hidden_electron(APP, None, root / 'profile-reset', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(filled_pdf),
            'WPT_DEV_FORM_COPY_SAVE': str(reset_pdf),
        }) as page:
            run_reset_override_flow(page, filled_pdf, reset_pdf)

        # Independently verify desktop-produced PDFs with multi-reader oracle
        check = subprocess.run([str(PYTHON), '-c', '''
import pathlib, sys
sys.path.insert(0, sys.argv[1])
from tools.forms_validation.oracle import verify_pdf_contract
ov_res = verify_pdf_contract(pathlib.Path(sys.argv[2]), source_path=pathlib.Path(sys.argv[3]), expected={
    'values': {'income_a': '$200.00', 'income_b': '$150.00', 'pct_even': '1.01%', 'total_rev': '$999.00', 'close_date': '04/15/2026',
               'reviewed': True, 'entity_type': 'opt2', 'basis': 'no'},
    'unsigned_signatures': ['prep_sig'],
})
rst_res = verify_pdf_contract(pathlib.Path(sys.argv[4]), source_path=pathlib.Path(sys.argv[2]), expected={
    'values': {'income_a': '$200.00', 'income_b': '$150.00', 'pct_even': '1.01%', 'total_rev': '$350.00', 'close_date': '04/15/2026',
               'reviewed': True, 'entity_type': 'opt2', 'basis': 'no'},
    'unsigned_signatures': ['prep_sig'],
})
for name in ('pypdf', 'pypdfium2', 'poppler', 'pdfkit'):
    assert ov_res['readers'][name]['status'] == 'PASS', ov_res['readers'][name]
    assert rst_res['readers'][name]['status'] == 'PASS', rst_res['readers'][name]
print('ORACLE_READERS_OK:', {k: v['status'] for k, v in rst_res['readers'].items()})
''', str(REPO), str(filled_pdf), str(authored_pdf), str(reset_pdf)], cwd=ENGINE, capture_output=True, text=True, timeout=60)
        assert check.returncode == 0, check.stderr or check.stdout
        print(check.stdout.strip())
    print('PASS verify-advanced-forms-desktop: hidden real Electron Create (all 6 kinds, keyboard radio, undo/redo, dup, zoom, draft fill) + Fill (override, recalc, reset, save/reopen) + multi-reader oracle OK')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
