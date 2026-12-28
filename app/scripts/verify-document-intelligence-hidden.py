"""Hidden desktop acceptance for the integrated Document Intelligence workspace.

Run under spike/check_background_verification.py, like the other hidden checks.
The window is never shown or focused (hidden_electron). Only a disposable
synthetic PDF is used; it must stay byte-for-byte unchanged.

The run drives the production renderer end to end:
1. Opens Document Intelligence from the production PDF tools command
   (`.doc-intel-trigger`) and finds the workspace by its dialog and tab roles.
2. The workspace starts on the PDF already open, with no table and no made-up
   figures. "Choose a different PDF..." still works through the isolated hidden
   dev dialog fixture (WPT_DEV_DOCINTEL_FILE).
3. Runs a real engine Tables extraction and checks the extracted figures.
4. Sends the extracted amount column to a native binder calculator tape. The
   fixture's printed total is $250.00 more than its lines, so the native
   footing check must record one open finding.
5. Exports to a separate XLSX through Choose Destination (WPT_DEV_DOCINTEL_SAVE),
   Preview, then Confirm & Write, and reads the workbook back for exact values.
   A second preview against the now existing file must be blocked unless
   Overwrite is checked.
6. Corrects a figure, exports the corrected table and reads the correction back.
7. Runs a batch, which writes only to one new folder in the chosen place
   (WPT_DEV_DOCINTEL_FOLDER).
8. Confirms the open $250 finding survived the export, then opens the native
   tape in the binder and checks every line keeps its printed-figure source.
"""

import os
import re
import zipfile
from decimal import Context, Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree

from playwright.sync_api import expect
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_command
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
SHOTS = REPO / 'spike/out/document-intelligence'

ENGINE_TIMEOUT_MS = 120_000

# Synthetic fixture. The lines add to 21,000.00; the printed total says
# 21,250.00, so footing the column must leave one open $250.00 finding.
FIXTURE_ROWS = (
    ('Cash and Equivalents', '$12,500.00'),
    ('Accounts Receivable', '$7,500.00'),
    ('Prepaid Expenses', '$1,000.00'),
)
FIXTURE_TOTAL = ('Total Current Assets', '$21,250.00')
LINE_CENTS = (1_250_000, 750_000, 100_000)
LINES_SUM = '21,000.00'
STATED_CENTS = 2_125_000
VARIANCE_TEXT = 'Variance −250.00'  # Keypad prints a true minus sign.

XLSX_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
WORKSPACE_TAB_COUNT = 10  # WORKSPACE_TABS in src/shared/document-intelligence/types.ts


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def canonical(path) -> str:
    return os.path.realpath(str(path))


def make_fixture_pdf(path: Path) -> None:
    c = Canvas(str(path), pagesize=letter)
    c.setFont('Helvetica-Bold', 13)
    c.drawString(72, 740, 'Synthetic Fixture Co. Trial Balance Summary 2024')
    c.setFont('Helvetica-Bold', 10)
    c.drawString(72, 705, 'Account')
    c.drawRightString(420, 705, '2024')
    c.setFont('Helvetica', 10)
    y = 685
    for label, amount in FIXTURE_ROWS:
        c.drawString(72, y, label)
        c.drawRightString(420, y, amount)
        y -= 20
    c.setFont('Helvetica-Bold', 10)
    c.drawString(72, y, FIXTURE_TOTAL[0])
    c.drawRightString(420, y, FIXTURE_TOTAL[1])
    c.showPage()
    c.save()


def money_cents(text: str):
    """Exact cents for '$12,500.00', '12,500.00' or '(250.00)'; None otherwise."""
    raw = (text or '').strip().replace('−', '-')
    negative = raw.startswith('(') and raw.endswith(')')
    raw = raw.strip('()').replace('$', '').replace(',', '').strip()
    if raw.startswith('-'):
        negative, raw = True, raw[1:]
    if not re.fullmatch(r'\d+(\.\d{1,2})?', raw):
        return None
    cents = int((Decimal(raw) * 100).to_integral_exact())
    return -cents if negative else cents


def read_xlsx_cells(path: Path):
    """Every stored cell as (sheet, ref, kind, text), read with the standard library."""
    def tag(name: str) -> str:
        return f'{{{XLSX_NS}}}{name}'

    with zipfile.ZipFile(path) as book:
        names = book.namelist()
        shared = []
        if 'xl/sharedStrings.xml' in names:
            root = ElementTree.fromstring(book.read('xl/sharedStrings.xml'))
            for item in root.findall(tag('si')):
                shared.append(''.join(node.text or '' for node in item.iter(tag('t'))))
        sheets = sorted(n for n in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n))
        assert sheets, f'{path.name} has no worksheets'
        cells = []
        for sheet in sheets:
            root = ElementTree.fromstring(book.read(sheet))
            for cell in root.iter(tag('c')):
                kind = cell.get('t', 'n')
                ref = cell.get('r')
                value = cell.find(tag('v'))
                if kind == 'inlineStr':
                    cells.append((sheet, ref, 'str', ''.join(n.text or '' for n in cell.iter(tag('t')))))
                elif value is None or value.text is None:
                    continue
                elif kind == 's':
                    cells.append((sheet, ref, 'str', shared[int(value.text)]))
                elif kind == 'n':
                    cells.append((sheet, ref, 'num', value.text))
                else:
                    cells.append((sheet, ref, kind, value.text))
        return cells


def numeric_cents(text: str):
    try:
        value = Context(prec=15).create_decimal(text)  # the digits Excel itself keeps
    except InvalidOperation:
        return None
    scaled = value * 100
    return int(scaled) if scaled == scaled.to_integral_value() else None


def select_tab(dialog, label: str, workspace_id: str):
    tab = dialog.get_by_role('tablist', name='Document Intelligence Workspaces') \
        .get_by_role('tab', name=re.compile(rf'^{re.escape(label)}\b'))
    expect(tab).to_have_count(1)
    tab.click()
    expect(tab).to_have_attribute('aria-selected', 'true')
    panel = dialog.locator(f'[role="tabpanel"][data-workspace="{workspace_id}"]')
    panel.wait_for()
    return panel


def wait_for_tool(status, tool: str) -> str:
    """Wait for runTool to settle and fail with the workspace's own message otherwise."""
    expect(status).to_have_attribute(
        'data-tool-state', re.compile(rf'^{re.escape(tool)}:(done|failed)$'), timeout=ENGINE_TIMEOUT_MS)
    text = status.inner_text()
    assert status.get_attribute('data-tool-state') == f'{tool}:done', f'{tool} did not complete: {text}'
    assert 'document_' not in text, f'The screen shows a tool name: {text}'
    return text


def expect_outcome(dialog, success, what: str) -> None:
    try:
        expect(success).to_be_visible(timeout=ENGINE_TIMEOUT_MS)
    except AssertionError as error:
        status = dialog.locator('header').get_by_role('status').inner_text()
        alert = dialog.get_by_role('alert')
        detail = alert.first.inner_text() if alert.count() else ''
        raise AssertionError(f'{what} failed. Status: {status!r}. Alert: {detail!r}') from error


def open_workspace(page):
    click_command(page, '.doc-intel-trigger')
    dialog = page.get_by_role('dialog', name='LedgerPDF Document Intelligence')
    dialog.wait_for(timeout=30_000)
    tablist = dialog.get_by_role('tablist', name='Document Intelligence Workspaces')
    expect(tablist.get_by_role('tab')).to_have_count(WORKSPACE_TAB_COUNT)
    return dialog


def check_grant_and_tables(dialog, status, pdf_path: Path):
    panel = select_tab(dialog, 'Table Extraction', 'tables')
    extract = panel.get_by_role('button', name='Extract Tables', exact=True)

    # The PDF open in the binder is already loaded. No table is shown yet.
    expect(status).to_have_text(f'Loaded {pdf_path.name} (page 1)', timeout=30_000)
    expect(panel.get_by_test_id('table-empty-state')).to_be_visible()
    expect(panel.locator('[data-testid="interactive-table-corrector"]')).to_have_count(0)

    # Genuine selection through the production chooser. In a hidden dev run
    # main answers it from WPT_DEV_DOCINTEL_FILE instead of a native dialog,
    # then grants exactly that canonical file.
    dialog.get_by_role('button', name='Choose a different PDF…', exact=True).click()
    expect(status).to_have_text(f'Selected {pdf_path.name}', timeout=30_000)

    expect(extract).to_be_enabled()
    extract.click()
    wait_for_tool(status, 'document_tables_extract')

    corrector = panel.locator('[data-testid="interactive-table-corrector"]')
    corrector.wait_for()
    cells = corrector.locator('input[aria-label^="Row "]').evaluate_all(
        'nodes => nodes.map(node => ({ label: node.getAttribute("aria-label"), value: node.value }))')
    assert cells, 'Tables extraction loaded no cells into the table corrector'
    values = [cell['value'] for cell in cells]
    for label, _ in (*FIXTURE_ROWS, FIXTURE_TOTAL):
        assert any(label in value for value in values), f'Extracted table is missing row {label!r}: {values}'
    found_cents = {money_cents(value) for value in values}
    for cents in (*LINE_CENTS, STATED_CENTS):
        assert cents in found_cents, f'Extracted table is missing exact amount {cents / 100:,.2f}: {values}'

    # The amount column is wherever the printed figures landed; all must share one.
    amount_columns = set()
    for cell in cells:
        match = re.fullmatch(r'Row (\d+) Column (\d+)', cell['label'] or '')
        if match and money_cents(cell['value']) in (*LINE_CENTS, STATED_CENTS):
            amount_columns.add(int(match.group(2)) - 1)
    assert len(amount_columns) == 1, f'Expected one amount column, found {sorted(amount_columns)}'
    dialog.screenshot(path=str(SHOTS / '01-tables-extracted.png'))
    return amount_columns.pop()


def open_finding_tape(dialog):
    return dialog.locator('li').filter(has_text='3 entries').filter(has_text='(1 open exception)')


def check_native_transfer(dialog, status, amount_column: int) -> str:
    panel = select_tab(dialog, 'Evidence & Tapes', 'workpapers')
    columns = panel.get_by_label('Selected table columns')
    columns.fill(str(amount_column))
    expect(columns).to_have_value(str(amount_column))
    before = status.inner_text()
    panel.get_by_role('button', name='Create Native Footing Tape', exact=True).click()

    # Lines go onto a native session tape; the "Total" row becomes the stated
    # total and is footed by session.ts compareTapeToStated, not by this test.
    # The App callback reports synchronously through the workspace status.
    expect(status).not_to_have_text(before, timeout=30_000)
    text = status.inner_text()
    match = re.fullmatch(r'Created native binder tape (\S+) \(3 entries\)\.', text)
    assert match, f'Native tape transfer did not foot cleanly: {text}'
    expect(panel.get_by_text(text, exact=True)).to_be_visible()

    tape = open_finding_tape(panel)
    expect(tape).to_have_count(1)
    dialog.screenshot(path=str(SHOTS / '02-native-tape-open-finding.png'))
    return match.group(1)


def check_xlsx_export(dialog, status, pdf_path: Path, export_path: Path):
    panel = select_tab(dialog, 'Conversion Hub', 'conversion')
    expect(panel.get_by_label('Export format')).to_have_value('xlsx')
    overwrite = panel.get_by_label('Overwrite existing file')
    expect(overwrite).not_to_be_checked()

    choose = panel.get_by_role('button', name='Choose Destination…', exact=True)
    choose.click()
    expect(panel.locator('code').first).to_have_text(canonical(export_path), timeout=30_000)

    preview = panel.get_by_role('button', name='Preview Export (Parameter-Bound Token)', exact=True)
    preview.click()
    wait_for_tool(status, 'document_export_excel')
    plan = panel.get_by_test_id('export-plan')
    expect(plan).to_contain_text('Ready to save XLSX to')
    assert canonical(plan.locator('code').inner_text()) == canonical(export_path)
    assert 'replacing' not in plan.inner_text()
    assert panel.locator('pre').count() == 0, 'The screen shows raw data'
    assert not export_path.exists(), 'Preview wrote the export before confirmation'

    confirm = panel.get_by_role('button', name='Confirm & Write', exact=True)
    confirm.click()
    expect_outcome(dialog, panel.get_by_text('Saved successfully to'), 'Confirmed XLSX export')
    expect(confirm).to_have_count(0)  # the single-use token is spent
    assert canonical(panel.get_by_text('Saved successfully to').locator('code').inner_text()) == canonical(export_path)
    dialog.screenshot(path=str(SHOTS / '03-xlsx-written.png'))

    # A separate workbook, never the source, with the exact printed figures as numbers.
    assert export_path.is_file() and export_path.suffix == '.xlsx'
    assert canonical(export_path) != canonical(pdf_path)
    assert export_path.parent.resolve() != pdf_path.parent.resolve()
    assert zipfile.is_zipfile(export_path), 'Export is not an OOXML workbook'
    stored = read_xlsx_cells(export_path)
    texts = [text for _, _, kind, text in stored if kind == 'str']
    numbers = {numeric_cents(text) for _, _, kind, text in stored if kind == 'num'}
    for label, _ in (*FIXTURE_ROWS, FIXTURE_TOTAL):
        assert any(label in text for text in texts), f'Workbook is missing label {label!r}'
    for cents in (*LINE_CENTS, STATED_CENTS):
        assert cents in numbers, f'Workbook is missing exact numeric amount {cents / 100:,.2f}'
    export_digest = digest(export_path)

    # Collision guard: choosing the same, now existing, destination must block
    # a preview until Overwrite is explicitly checked. Nothing is rewritten.
    choose.click()
    expect(panel.get_by_text(re.compile('collision blocked unless Overwrite is checked'))).to_be_visible(timeout=30_000)
    preview.click()
    expect(panel.get_by_role('alert')).to_contain_text('Destination file already exists')
    expect(confirm).to_have_count(0)
    assert digest(export_path) == export_digest, 'Blocked preview changed the exported workbook'


def check_corrected_export(dialog, status, export_path: Path, amount_column: int):
    """A figure typed over on screen is the figure in the workbook."""
    panel = select_tab(dialog, 'Table Extraction', 'tables')
    corrector = panel.locator('[data-testid="interactive-table-corrector"]')
    cells = corrector.locator(f'input[aria-label$=" Column {amount_column + 1}"]')
    values = cells.evaluate_all('nodes => nodes.map(node => node.value)')
    row = next(i for i, value in enumerate(values) if money_cents(value) == LINE_CENTS[0])
    cells.nth(row).fill('(98,765.43)')
    # A kept version survives another edit and a trip to another tab.
    corrector.get_by_role('button', name='Keep This Version').click()
    cells.nth(row).fill('1.00')
    select_tab(dialog, 'Conversion Hub', 'conversion')
    select_tab(dialog, 'Table Extraction', 'tables')
    expect(cells.nth(row)).to_have_value('1.00')
    corrector.get_by_role('button', name='Go Back to Kept Version').click()
    expect(cells.nth(row)).to_have_value('(98,765.43)')
    corrector.get_by_role('button', name='Export Corrected Table').click()

    panel = dialog.locator('[role="tabpanel"][data-workspace="conversion"]')
    panel.wait_for()
    expect(panel.get_by_role('radio', name=re.compile('^Only the table'))).to_be_checked()
    panel.get_by_role('button', name='Choose Destination…', exact=True).click()
    expect(panel.locator('code').first).to_have_text(canonical(export_path), timeout=30_000)
    panel.get_by_label('Overwrite existing file').check()
    panel.get_by_role('button', name='Preview Export (Parameter-Bound Token)', exact=True).click()
    wait_for_tool(status, 'document_export_excel')
    panel.get_by_role('button', name='Confirm & Write', exact=True).click()
    expect_outcome(dialog, panel.get_by_text('Saved successfully to'), 'Corrected table export')
    dialog.screenshot(path=str(SHOTS / '05-corrected-table-written.png'))

    stored = read_xlsx_cells(export_path)
    numbers = {numeric_cents(text) for _, _, kind, text in stored if kind == 'num'}
    assert -9_876_543 in numbers, f'The correction is not in the workbook: {sorted(n for n in numbers if n)}'
    assert LINE_CENTS[0] not in numbers, 'The workbook still holds the figure that was corrected'
    assert any(text == 'Corrected by a person' for _, _, _, text in stored)


def check_batch(dialog, status, batches: Path):
    panel = select_tab(dialog, 'Batch Dashboard', 'batch')
    panel.get_by_role('button', name='Run Accounting Pipeline Recipe').click()
    wait_for_tool(status, 'document_batch_submit')
    made = [p.name for p in batches.iterdir()]
    assert len(made) == 1 and re.fullmatch(r'LedgerPDF batch \d{4}-\d\d-\d\d \d{6}', made[0]), made
    assert (batches / made[0] / 'accounting_pipeline_summary.json').is_file()
    expect(panel.get_by_text(re.compile('^Batch files are in '))).to_be_visible()
    expect(panel.get_by_test_id('batch-result')).to_contain_text('trial-balance.pdf: done')
    assert panel.locator('pre').count() == 0, 'The screen shows raw data'
    dialog.screenshot(path=str(SHOTS / '06-batch-written.png'))


def check_ocr_quality(page, dialog, status):
    """The quality report shows its figures and keeps the recognized pages on screen."""
    panel = select_tab(dialog, 'OCR Review', 'ocr')
    panel.get_by_role('button', name='Run Local OCR', exact=True).click()
    wait_for_tool(status, 'document_ocr_run')
    expect(panel.get_by_text('Page 1', exact=True)).to_be_visible()
    panel.get_by_role('button', name='OCR Quality Audit', exact=True).click()
    wait_for_tool(status, 'document_ocr_quality_report')
    expect(panel.get_by_test_id('ocr-quality')).to_contain_text(re.compile(r'Page 1: average confidence [\d.]+%'))
    expect(panel.get_by_text('Page 1', exact=True)).to_be_visible()
    # The keys of the removed tabs do nothing.
    for key in ('Alt+8', 'Alt+p', 'Alt+v', 'Alt+a', 'Alt+0'):
        page.keyboard.press(key)
        expect(panel).to_be_visible()
    dialog.screenshot(path=str(SHOTS / '07-ocr-quality.png'))


def check_finding_survives_and_sources(page, dialog, tape_id: str):
    panel = select_tab(dialog, 'Evidence & Tapes', 'workpapers')
    tape = open_finding_tape(panel)
    expect(tape).to_have_count(1)
    tape.get_by_role('button', name='Open in Binder', exact=True).click()
    dialog.wait_for(state='hidden')

    keypad = page.locator('.keypad.is-footed')
    keypad.wait_for(timeout=30_000)
    lines = keypad.locator('.kp-review-source')
    expect(lines).to_have_count(len(LINE_CENTS))
    for index, cents in enumerate(LINE_CENTS):
        line = lines.nth(index)
        assert line.get_attribute('data-origin-tape') == tape_id
        name = line.get_attribute('aria-label') or ''
        amount = re.escape(f'{cents / 100:,.2f}')
        assert re.fullmatch(rf'Line {index + 1}, .+, \+ {amount}, view printed figure', name), \
            f'Native tape line {index + 1} lost its printed-figure source: {name!r}'
    expect(keypad.locator('.kp-review-total strong')).to_have_text(LINES_SUM)
    expect(keypad.locator('.kp-footing-diff')).to_have_text(VARIANCE_TEXT)
    # The open finding is still undispositioned after the export round trip.
    context = keypad.locator('.kp-copy-context')
    expect(context).to_contain_text(f'Stated {STATED_CENTS / 100:,.2f}')
    expect(context).to_contain_text('variance −250.00')
    expect(context).to_contain_text('Open review item')
    expect(keypad.get_by_role('button', name='View stated source', exact=True)).to_be_enabled()
    page.screenshot(path=str(SHOTS / '04-native-tape-in-binder.png'))


def check_scan_corrections(tmp: Path) -> None:
    """Review a scanned word while viewing another page, then reverse the edit."""
    from PIL import Image, ImageDraw, ImageFont
    from reportlab.lib.utils import ImageReader
    source = tmp / 'scan.pdf'
    pdf = Canvas(str(source), pagesize=(504, 540), invariant=1)
    font = ImageFont.truetype(str(REPO / 'tools/document-intelligence/assets/fonts/LiberationSans-Regular.ttf'), 72)
    for y, line in [(180, 'Rent 320.41'), (570, 'Rent 188.28')]:
        image = Image.new('RGB', (1400, 1500), 'white')
        ImageDraw.Draw(image).text((180, y), line, fill='black', font=font)
        pdf.drawImage(ImageReader(image), 0, 0, width=504, height=540)
        pdf.showPage()
    pdf.save()
    before = digest(source)
    manual = tmp / 'manual-scan.pdf'
    manual.write_bytes(source.read_bytes())
    with hidden_electron(APP, None, tmp / 'scan-profile', {
        'WPT_DEV_OPEN': str(source), 'WPT_DEV_DOCINTEL_FILE': str(manual),
    }) as page:
        page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 2", timeout=30_000)
        dialog = open_workspace(page)
        status = dialog.locator('header').get_by_role('status')
        panel = select_tab(dialog, 'OCR Review', 'ocr')
        expect(status).to_have_text('Loaded scan.pdf (page 1)', timeout=30_000)
        run = panel.get_by_role('button', name='Run Local OCR', exact=True)
        run.press('Enter')
        wait_for_tool(status, 'document_ocr_run')
        preview = dialog.get_by_label('Source Document Preview')
        both = panel.get_by_role('button', name='Rent', exact=True)
        expect(both).to_have_count(2)
        both.nth(1).press('Enter')
        field = panel.get_by_label('OCR corrected word')
        expect(field).to_be_focused()
        expect(field).to_have_accessible_description(re.compile('Page 2, recognized as'))
        field.fill('Rental')
        preview.get_by_role('button', name='Prev', exact=True).press('Enter')
        expect(preview.get_by_role('img', name='PDF page 1')).to_be_visible()
        field.press('Enter')
        wait_for_tool(status, 'document_ocr_correct_word')
        expect(preview.get_by_role('img', name='PDF page 2')).to_be_visible()
        expect(both).to_have_count(1)
        expect(panel.get_by_role('button', name='Rental', exact=True)).to_have_attribute('aria-pressed', 'true')
        panel.get_by_role('button', name='Undo correction').press('Enter')
        expect(both).to_have_count(2)
        expect(field).to_have_value('Rent')
        panel.get_by_role('button', name='Redo correction').press('Enter')
        expect(field).to_have_value('Rental')
        expect(both).to_have_count(1)
        # Restore only the page 2 word, leaving the more recent page 1 edit in place.
        both.press('Enter')
        apply = panel.get_by_role('button', name='Apply Correction', exact=True)
        reset = panel.get_by_role('button', name='Reset draft', exact=True)
        field.fill('Two words')
        apply.press('Enter')
        expect(status).to_have_attribute('data-tool-state', 'document_ocr_correct_word:failed', timeout=ENGINE_TIMEOUT_MS)
        expect(field).to_be_focused()
        expect(field).to_have_value('Two words')
        field.fill('Lease')
        apply.press('Enter')
        wait_for_tool(status, 'document_ocr_correct_word')
        expect(field).to_be_focused()
        lease = panel.get_by_role('button', name='Lease', exact=True)
        expect(lease).to_have_attribute('aria-pressed', 'true')
        panel.get_by_role('button', name='Rental', exact=True).press('Enter')
        field.fill('Rent')
        field.press('Enter')
        wait_for_tool(status, 'document_ocr_correct_word')
        expect(both).to_have_attribute('aria-pressed', 'true')
        expect(lease).to_have_count(1)
        expect(preview.get_by_role('img', name='PDF page 2')).to_be_visible()
        panel.get_by_role('button', name='Undo correction').press('Enter')
        expect(field).to_have_value('Rental')
        expect(lease).to_have_count(1)
        panel.get_by_role('button', name='Redo correction').press('Enter')
        expect(field).to_have_value('Rent')
        expect(lease).to_have_count(1)
        panel.get_by_role('button', name='Undo correction').press('Enter')
        expect(field).to_have_value('Rental')
        run.press('Enter')
        keep = dialog.get_by_role('button', name='Keep working')
        expect(keep).to_be_focused()
        keep.press('Escape')
        expect(run).to_be_focused()
        expect(field).to_have_value('Rental')
        run.press('Enter')
        dialog.get_by_role('button', name='Run OCR again').press('Enter')
        expect(both).to_have_count(2, timeout=ENGINE_TIMEOUT_MS)
        expect(field).to_have_count(0)
        expect(panel.get_by_role('button', name='Rental', exact=True)).to_have_count(0)

        # Only the manually chosen disposable copy changes. A rejected proposal
        # must leave keyboard users on Reset draft, not back at the start of the dialog.
        dialog.get_by_role('button', name='Choose a different PDF…', exact=True).press('Enter')
        expect(status).to_have_text(f'Selected {manual.name}', timeout=30_000)
        run.press('Enter')
        wait_for_tool(status, 'document_ocr_run')
        both.first.press('Enter')
        field.fill('Leased')
        changed = source.read_bytes() + b'\n% External change in synthetic copy\n'
        manual.write_bytes(changed)
        apply.focus()
        page.keyboard.down('Enter')
        try:
            expect(status).to_have_attribute('data-tool-state', 'document_ocr_correct_word:failed', timeout=ENGINE_TIMEOUT_MS)
            expect(reset).to_be_focused()
            # Holding Apply across the focus change must not activate Reset.
            page.keyboard.down('Enter')
        finally:
            page.keyboard.up('Enter')
        expect(field).to_have_value('Leased')
        expect(reset).to_be_focused()
        page.keyboard.press('Enter')
        expect(field).to_be_focused()
        expect(field).to_have_value('Rent')

        # Move focus only after the asynchronous operation has started.
        field.fill('Rental')
        zoom = preview.get_by_role('button', name='+', exact=True)
        apply.evaluate('''(button, zoom) => {
            const observer = new MutationObserver(() => {
                if (!button.disabled) return
                observer.disconnect()
                zoom.focus()
            })
            observer.observe(button, { attributes: true, attributeFilter: ['disabled'] })
        }''', zoom.element_handle())
        apply.press('Enter')
        expect(zoom).to_be_focused()
        expect(status).to_have_attribute('data-tool-state', 'document_ocr_correct_word:failed', timeout=ENGINE_TIMEOUT_MS)
        expect(zoom).to_be_focused()
        expect(field).to_have_value('Rental')
        assert manual.read_bytes() == changed
    assert digest(source) == before, 'OCR correction changed the original PDF'
    print('PASS scanned duplicate word, page identity, Undo/Redo, cancellation, rerun, Apply focus, stale Reset, moved focus and original bytes')


def run_acceptance() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('wpt-docintel-hidden-') as tmp:
        check_scan_corrections(tmp)
        inputs = tmp / 'inputs'
        exports = tmp / 'exports'
        batches = tmp / 'batches'
        inputs.mkdir()
        exports.mkdir()
        batches.mkdir()
        pdf_path = inputs / 'trial-balance.pdf'
        make_fixture_pdf(pdf_path)
        export_path = exports / 'trial-balance-tables.xlsx'
        before_sha = digest(pdf_path)

        env = {
            'WPT_DEV_OPEN': str(pdf_path),
            # Isolated hidden dev dialog fixtures, honored only in a hidden dev run.
            'WPT_DEV_DOCINTEL_FILE': str(pdf_path),
            'WPT_DEV_DOCINTEL_SAVE': str(export_path),
            'WPT_DEV_DOCINTEL_FOLDER': str(batches),
            # The disposable binder gains a tape; discard it on teardown
            # without a native prompt.
            'WPT_DEV_CLOSE_DIALOG_HOLD_MS': '0',
            'WPT_DEV_CLOSE_DIALOG_RESPONSE': 'discard',
        }
        with hidden_electron(APP, None, tmp / 'profile', env) as page:
            page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 1", timeout=30_000)
            dialog = open_workspace(page)
            status = dialog.locator('header').get_by_role('status')
            dialog.screenshot(path=str(SHOTS / '00-workspace-open.png'))

            amount_column = check_grant_and_tables(dialog, status, pdf_path)
            tape_id = check_native_transfer(dialog, status, amount_column)
            check_xlsx_export(dialog, status, pdf_path, export_path)
            check_corrected_export(dialog, status, export_path, amount_column)
            check_batch(dialog, status, batches)
            check_ocr_quality(page, dialog, status)
            check_finding_survives_and_sources(page, dialog, tape_id)

        assert digest(pdf_path) == before_sha, 'Original fixture PDF was modified'
        assert sorted(p.name for p in inputs.iterdir()) == [pdf_path.name], \
            f'Files were written beside the source: {sorted(p.name for p in inputs.iterdir())}'
        assert sorted(p.name for p in exports.iterdir()) == [export_path.name], \
            f'Unexpected export files: {sorted(p.name for p in exports.iterdir())}'
    print(f'Document Intelligence hidden acceptance passed; screenshots: {SHOTS}')


if __name__ == '__main__':
    run_acceptance()
