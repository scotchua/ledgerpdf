"""Hidden desktop acceptance for PDF tools as a person uses them, on the open file.

Run under spike/check_background_verification.py, like the other hidden checks.
The window is never shown or focused. Only disposable synthetic PDFs are used.
Every click goes to the point on screen, so a covered button fails the check.

1. Edit PDF: Add Text Box and Cancel can be clicked, a short paragraph gets an
   editor big enough to type in, and queued text shows on the page.
2. Form builder: new fields do not land on each other, one can be dragged clear,
   and the list of fields to total takes commas and spaces as typed.
3. The four whole-document tools name the open file and use it.
4. A blank form from another program can be filled and saved.
5. A new bookmark takes the name typed, Find leaves the word readable, the
   watermark window is laid out, and a shape shows as soon as it is drawn.
"""
from hashlib import sha256
from pathlib import Path

import pikepdf
from playwright.sync_api import expect
from reportlab.pdfgen.canvas import Canvas

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory

APP = Path(__file__).resolve().parents[1]
SHOTS = APP.parent / 'spike/out/hands-on-tools'


def plain_pdf(path):
    c = Canvas(str(path), pagesize=(612, 792))
    c.setTitle('Synthetic title to remove')
    c.setFont('Helvetica', 12)
    c.drawString(72, 720, 'Due')
    c.drawString(72, 640, 'A longer synthetic paragraph on the first page.')
    c.showPage()
    c.setFont('Helvetica', 12)
    c.drawString(72, 720, 'Second page')
    c.showPage()
    c.save()


def blank_form(path):
    c = Canvas(str(path), pagesize=(612, 792))
    c.setFont('Helvetica', 12)
    for number, (name, style) in enumerate((('Preparer', 'inset'), ('Reviewer', 'solid'))):
        y = 680 - number * 60
        c.drawString(72, y + 6, name)
        c.acroForm.textfield(name=name, tooltip=name, x=160, y=y, width=220, height=22, borderStyle=style)
    c.showPage()
    c.save()


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def click(page, target):
    """Click the middle of a control, after proving nothing covers it."""
    target.scroll_into_view_if_needed()
    x, y, on_top = target.evaluate('''e => { const r = e.getBoundingClientRect()
      const x = r.left + r.width / 2, y = r.top + r.height / 2, hit = document.elementFromPoint(x, y)
      return [x, y, Boolean(hit) && (hit === e || e.contains(hit))] }''')
    assert on_top, f'{target} is covered by something else'
    page.mouse.click(x, y)


def wait_open(page):
    page.locator('.thumb-num').first.wait_for(timeout=60000)
    page.wait_for_timeout(1000)


def check_editor(page):
    click_pdf_tool(page, '.native-editor-trigger')
    panel = page.get_by_role('dialog', name='Edit PDF')
    surface = panel.locator('.ne-page-surface')
    surface.wait_for(timeout=60000)
    panel.get_by_role('button', name='Paragraph: Due').wait_for(timeout=30000)
    box = surface.bounding_box()
    add = panel.get_by_role('button', name='Add Text Box', exact=True)

    def start_box():
        click(page, panel.get_by_role('button', name='Text Box', exact=True))
        page.mouse.click(box['x'] + box['width'] * 0.3, box['y'] + box['height'] * 0.35)
        panel.get_by_label('New text box editor').wait_for(timeout=10000)
        page.keyboard.type('Synthetic note')

    start_box()
    page.screenshot(path=str(SHOTS / '01-text-box.png'))
    click(page, panel.locator('.ne-new-textbox-overlay').get_by_role('button', name='Cancel', exact=True))
    expect(add).to_have_count(0)
    expect(panel.locator('.ne-pending-box')).to_have_count(0)
    start_box()
    click(page, add)
    expect(add).to_have_count(0)
    expect(panel.locator('.ne-pending-box')).to_have_text('Synthetic note')

    click(page, panel.get_by_role('button', name='Rect', exact=True))
    page.mouse.move(box['x'] + box['width'] * 0.5, box['y'] + box['height'] * 0.5)
    page.mouse.down()
    page.mouse.move(box['x'] + box['width'] * 0.7, box['y'] + box['height'] * 0.55, steps=5)
    page.mouse.up()
    drawn = panel.locator('.ne-pending-shapes rect').bounding_box()
    assert abs(drawn['x'] - box['x'] - box['width'] * 0.5) < 4 and abs(drawn['width'] - box['width'] * 0.2) < 6, drawn

    click(page, panel.get_by_role('button', name='Edit Text', exact=True))
    click(page, panel.get_by_role('button', name='Paragraph: Due'))
    editor = panel.get_by_label('Inline paragraph editor')
    editor.wait_for(timeout=10000)
    size = editor.bounding_box()
    assert size['width'] >= 250 and size['height'] >= 50, f'The paragraph editor is too small: {size}'
    page.keyboard.press('ControlOrMeta+a')
    page.keyboard.type('Due on receipt')
    page.screenshot(path=str(SHOTS / '02-paragraph-editor.png'))
    page.mouse.click(box['x'] + box['width'] * 0.7, box['y'] + box['height'] * 0.6)
    expect(panel.locator('.ne-obj-para .ne-pending-text').filter(has_text='Due on receipt')).to_be_visible(timeout=10000)
    page.screenshot(path=str(SHOTS / '03-queued-edits.png'))
    click(page, panel.get_by_role('button', name='Close', exact=True))
    discard = panel.get_by_role('button', name='Discard edits', exact=True)
    discard.wait_for(timeout=10000)
    click(page, discard)
    panel.wait_for(state='hidden', timeout=15000)


def check_everyday(page):
    click(page, page.locator('.bm-add'))
    page.locator('.bm-input').wait_for(timeout=10000)
    page.keyboard.type('Lead sheet')
    page.keyboard.press('Enter')
    expect(page.locator('.bm-row').filter(has_text='Lead sheet')).to_have_count(1)
    assert 'New bookmark' not in page.locator('.bm-row').filter(has_text='Lead sheet').inner_text()

    click_pdf_tool(page, '.stamp-copy-trigger')
    dialog = page.get_by_role('dialog', name='Header, footer and watermark')
    tops = [f.bounding_box()['y'] for f in dialog.locator('input').all()]
    lefts = {round(f.bounding_box()['x']) for f in dialog.locator('input').all()}
    assert len(lefts) == 1 and all(b - a > 40 for a, b in zip(tops, tops[1:])), (lefts, tops)
    page.screenshot(path=str(SHOTS / '08-watermark.png'))
    page.keyboard.press('Escape')
    dialog.wait_for(state='hidden', timeout=10000)

    click(page, page.get_by_role('button', name='Find', exact=True))
    page.get_by_placeholder('Amount, word, or phrase').fill('synthetic')
    page.keyboard.press('Enter')
    step = page.get_by_role('button', name='Next match')
    expect(step).to_be_enabled(timeout=30000)
    click(page, step)
    page.locator('.binder-find-highlight').first.wait_for(timeout=15000)
    page.wait_for_timeout(600)
    page.screenshot(path=str(SHOTS / '09-find.png'))
    click(page, page.get_by_role('button', name='Close Find'))


def check_builder(page):
    click_pdf_tool(page, '.form-author-trigger')
    panel = page.locator('#form-author-workspace')
    panel.get_by_test_id('form-author-image').wait_for(timeout=60000)
    add = panel.locator('#form-author-add-text')
    for name in ('income_a', 'income_b', 'total_all'):
        click(page, add)
        panel.locator('#form-author-field-name').fill(name)
    boxes = [b.bounding_box() for b in panel.locator('#form-author-page .form-author-box').all()]
    assert len(boxes) == 3, boxes
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            apart = (a['x'] + a['width'] <= b['x'] + 1 or b['x'] + b['width'] <= a['x'] + 1 or
                     a['y'] + a['height'] <= b['y'] + 1 or b['y'] + b['height'] <= a['y'] + 1)
            assert apart, f'New fields landed on each other: {a} {b}'

    last = panel.locator('#form-author-page .form-author-box').nth(2)
    last.scroll_into_view_if_needed()
    at = last.bounding_box()
    page.mouse.move(at['x'] + at['width'] / 2, at['y'] + at['height'] / 2)
    page.mouse.down()
    page.mouse.move(at['x'] + at['width'] / 2 + 20, at['y'] + at['height'] / 2 + 40, steps=6)
    page.mouse.up()
    moved = last.bounding_box()
    assert abs(moved['y'] - at['y'] - 40) < 4 and abs(moved['x'] - at['x'] - 20) < 4, (at, moved)

    panel.locator('#form-author-format-kind').select_option('currency')
    panel.locator('#form-author-calc-op').select_option('sum')
    fields = panel.locator('#form-author-calc-fields')
    fields.click()
    page.keyboard.press('ControlOrMeta+a')
    page.keyboard.type('income_a, income_b')
    expect(fields).to_have_value('income_a, income_b')
    page.screenshot(path=str(SHOTS / '04-form-builder.png'))
    # Three fields are not saved, so closing asks first and Escape keeps them.
    click(page, panel.locator('#form-author-close'))
    ask = panel.get_by_role('alertdialog', name='Unsaved work')
    expect(ask).to_contain_text('3 fields are not saved in a PDF yet.')
    expect(ask.get_by_role('button', name='Keep working')).to_be_focused()
    page.screenshot(path=str(SHOTS / '04b-unsaved-fields.png'))
    page.keyboard.press('Escape')
    ask.wait_for(state='hidden', timeout=10000)
    assert panel.locator('#form-author-page .form-author-box').count() == 3
    click(page, panel.locator('#form-author-close'))
    click(page, ask.get_by_role('button', name='Close without saving'))
    panel.wait_for(state='hidden', timeout=15000)


def check_copy_tool(page, source, output):
    before = digest(source)
    for trigger, title in (('.pdf-compress-trigger', 'Save a smaller copy'),
                           ('.pdf-pages-trigger', 'Export pages as images'),
                           ('.pdf-ocr-batch-trigger', 'Make every scanned page searchable')):
        click_pdf_tool(page, trigger)
        dialog = page.get_by_role('dialog', name=title)
        expect(dialog).to_contain_text(source.name)
        expect(dialog).to_contain_text('all 2 pages')
        page.keyboard.press('Escape')
        dialog.wait_for(state='hidden', timeout=10000)
    click_pdf_tool(page, '.pdf-sanitize-trigger')
    dialog = page.get_by_role('dialog', name='Save a safe copy')
    expect(dialog).to_contain_text(source.name)
    page.screenshot(path=str(SHOTS / '05-safe-copy.png'))
    click(page, dialog.get_by_role('button', name='Save safe copy…', exact=True))
    for _ in range(120):
        if output.exists():
            break
        page.wait_for_timeout(250)
    page.wait_for_timeout(800)
    page.screenshot(path=str(SHOTS / '06-safe-copy-saved.png'))
    with pikepdf.open(output) as pdf:
        assert len(pdf.pages) == 2
        assert 'Synthetic title' not in str(pdf.docinfo.get('/Title', ''))
    assert digest(source) == before


def check_fill(page, source, output):
    before = digest(source)
    click_pdf_tool(page, '.form-copy-trigger')
    panel = page.locator('.form-copy-workspace')
    listed = panel.locator('.form-copy-field-list button')
    listed.first.wait_for(timeout=60000)
    assert listed.count() == 2, panel.inner_text()
    click(page, listed.filter(has_text='Preparer'))
    panel.get_by_role('textbox', name='New text').fill('Synthetic Preparer')
    click(page, listed.filter(has_text='Reviewer'))
    panel.get_by_role('textbox', name='New text').fill('Synthetic Reviewer')
    click(page, panel.get_by_role('button', name='Preview filled form', exact=True))
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=60000)
    page.screenshot(path=str(SHOTS / '07-filled-form.png'))
    click(page, preview.get_by_role('button', name='Save filled copy…'))
    panel.get_by_text('Filled form copy saved').wait_for(timeout=60000)
    with pikepdf.open(output) as pdf:
        values = {str(f.T): str(f.V) for f in pdf.Root.AcroForm.Fields}
    assert values == {'Preparer': 'Synthetic Preparer', 'Reviewer': 'Synthetic Reviewer'}, values
    assert digest(source) == before


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    with hidden_test_directory('ledgerpdf-hands-on-tools-') as root:
        plain, form = root / 'Synthetic letter.pdf', root / 'Synthetic blank form.pdf'
        safe, filled = root / 'safe.pdf', root / 'filled.pdf'
        plain_pdf(plain)
        blank_form(form)
        with hidden_electron(APP, None, root / 'profile-plain', {
            'WPT_DEV_OPEN': str(plain), 'WPT_DEV_PDF_TOOLS_SAVE': str(safe)
        }) as page:
            wait_open(page)
            check_copy_tool(page, plain, safe)
            print('PASS the four whole-document tools use the open file', flush=True)
            check_everyday(page)
            print('PASS bookmark name, watermark window and Find', flush=True)
            check_editor(page)
            print('PASS Edit PDF text box and paragraph editor work by mouse', flush=True)
            check_builder(page)
            print('PASS form builder places, drags and totals fields', flush=True)
        with hidden_electron(APP, None, root / 'profile-form', {
            'WPT_DEV_OPEN': str(form), 'WPT_DEV_FORM_COPY_SAVE': str(filled)
        }) as page:
            wait_open(page)
            check_fill(page, form, filled)
            print('PASS a blank form from another program is filled and saved', flush=True)


if __name__ == '__main__':
    main()
