"""Hidden desktop/touch acceptance for filling one native PDF form field in a copy.

Run under spike/check_background_verification.py. Disposable PDFs/profiles only;
the test opens no visible window or native dialog.
"""

from hashlib import sha256
from pathlib import Path
import re
import json
import shutil
import subprocess

from lib.binder_toolbar import click_pdf_tool
from lib.hidden_cdp import hidden_electron, hidden_test_directory


# Each form tool starts on the document already open, so the button may offer another PDF.
CHOOSE_PDF = re.compile('^Choose (a PDF form|a saved PDF|another PDF)…$')
APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/form-copy'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def fixture(root, *, radio=False):
    created = subprocess.run([str(PYTHON), '-c', '''
import sys
from reportlab.pdfgen.canvas import Canvas
c = Canvas(sys.argv[1], pagesize=(612, 792))
c.setFont('Helvetica', 14)
c.drawString(72, 720, 'Native form review')
c.drawString(72, 665, 'Invoice number')
c.acroForm.textfield(name='invoice_number', tooltip='Invoice number', x=220, y=647,
                     width=220, height=30, value='DRAFT', borderWidth=1, forceBorder=True)
c.drawString(72, 584, 'Approved')
c.acroForm.checkbox(name='approved', tooltip='Approved', x=220, y=575,
                    size=26, checked=False, borderWidth=1, forceBorder=True)
c.acroForm.choice(name='period', tooltip='Reporting period', x=220, y=485,
                  width=220, height=30, options=[('January', 'JAN'), ('February', 'FEB')],
                  value='JAN', fieldFlags='combo')
if sys.argv[3] == 'radio':
    for value, x in [('ACH', 100), ('Check', 350)]:
        c.drawString(x + 25, 407, value)
        c.acroForm.radio(name='payment', value=value, selected=value=='ACH',
                         x=x, y=400, size=20, buttonStyle='circle')
c.showPage()
c.setFont('Helvetica', 14)
c.drawString(72, 720, 'Second form page')
c.acroForm.textfield(name='reference', tooltip='Reference', x=220, y=647,
                     width=220, height=30, value='SECOND', borderWidth=1, forceBorder=True)
c.drawString(72, 584, 'Control field')
c.acroForm.textfield(name='control', tooltip='Control field', x=220, y=566,
                     width=220, height=30, value='HOLD', borderWidth=1, forceBorder=True)
c.save()
plain = Canvas(sys.argv[2], pagesize=(612, 792))
plain.drawString(72, 720, 'Open binder remains untouched')
plain.save()
''', str(root / 'native-form.pdf'), str(root / 'open-binder.pdf'), 'radio' if radio else 'base'],
        cwd=ENGINE, capture_output=True, text=True, timeout=30)
    assert created.returncode == 0, created.stderr or created.stdout
    return root / 'open-binder.pdf', root / 'native-form.pdf'


def engine_fields(source, page=0):
    reply = subprocess.run([str(PYTHON), '-m', 'workpaper_engine.cli'],
        input=json.dumps({'cmd': 'form_fields', 'path': str(source), 'page_index': page}),
        capture_output=True, text=True, cwd=ENGINE, timeout=30)
    assert reply.returncode == 0, reply.stderr or reply.stdout
    parsed = json.loads(reply.stdout)
    assert parsed['ok'], parsed
    return parsed['result']


def open_workspace(page, touch=False):
    if touch:
        page.get_by_role('button', name='Tools', exact=True).click()
        page.locator('.touch-form-copy-menu').click()
    else:
        click_pdf_tool(page, '.form-copy-trigger')
    panel = page.locator('.form-copy-workspace')
    panel.wait_for()
    assert page.locator('.app').evaluate('node => node.inert')
    panel.get_by_role('button', name=CHOOSE_PDF).click()
    panel.locator('.form-copy-field-list button').first.wait_for(timeout=30000)
    assert panel.locator('.form-copy-page img').count() == 1
    assert 'of 2' in panel.locator('.form-copy-pages').inner_text()
    return panel


def select_field(panel, label):
    field = panel.locator('.form-copy-field-list button').filter(has_text=label)
    assert field.count() == 1, (label, panel.locator('.form-copy-field-list').inner_text())
    field.click()
    assert field.get_attribute('aria-pressed') == 'true'
    return field


def check_desktop(page, binder, source, output):
    binder_hash, source_hash = digest(binder), digest(source)
    panel = open_workspace(page)
    panel.get_by_role('button', name='Next page').click()
    panel.locator('.form-copy-field-list button').filter(has_text='Reference').wait_for(timeout=30000)
    panel.get_by_role('button', name='Previous page').click()
    panel.locator('.form-copy-field-list button').filter(has_text='Invoice number').wait_for(timeout=30000)
    field = panel.locator('.form-copy-field-list button').filter(has_text='Invoice number')
    field.focus()
    page.keyboard.press('Enter')
    assert field.get_attribute('aria-pressed') == 'true', 'keyboard could not choose a field'
    text = panel.get_by_role('textbox', name='New text')
    text.fill('FINAL-2026')
    panel.get_by_role('button', name='Preview filled form').click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert preview.locator('.form-copy-images img').count() == 2
    assert preview.locator('.form-copy-images img').nth(0).get_attribute('src') != \
        preview.locator('.form-copy-images img').nth(1).get_attribute('src')
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'desktop-text-preview.png'))
    preview.get_by_role('button', name='Change value').click()
    assert preview.count() == 0, 'cancel/back left a publishable preview'
    assert not output.exists()
    panel.get_by_role('button', name='Preview filled form').click()
    preview.wait_for(timeout=30000)
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    new = engine_fields(output)
    assert next(f for f in new['fields'] if f['label'] == 'Invoice number')['value'] == 'FINAL-2026'
    assert next(f for f in new['fields'] if f['label'] == 'Approved')['value'] is False
    panel.get_by_role('button', name='Done').click()
    assert not page.locator('.app').evaluate('node => node.inert')


def check_touch(page, binder, source, output):
    page.set_viewport_size({'width': 768, 'height': 1024})
    binder_hash, source_hash = digest(binder), digest(source)
    panel = open_workspace(page, touch=True)
    for button in panel.locator('.form-copy-field-list button').all():
        box = button.bounding_box()
        assert box and box['height'] >= 44, box
    select_field(panel, 'Approved')
    checkbox = panel.get_by_role('checkbox', name='New checkbox value')
    checkbox.check()
    panel.get_by_role('button', name='Preview filled form').click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert 'Checked' in preview.inner_text()
    page.screenshot(path=str(SHOTS / 'touch-checkbox-preview.png'))
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    new = engine_fields(output)
    assert next(f for f in new['fields'] if f['label'] == 'Approved')['value'] is True


def check_packet(page, binder, source, output, touch=False):
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
    binder_hash, source_hash = digest(binder), digest(source)
    panel = open_workspace(page, touch=touch)
    select_field(panel, 'Invoice number')
    panel.get_by_role('textbox', name='New text').fill('PACKET-26')
    panel.get_by_role('button', name='Next page').click()
    assert 'Unqueued change' in panel.locator('.form-copy-pending').inner_text()
    assert 'page 1' in panel.locator('.form-copy-detail h3').first.inner_text()
    panel.get_by_role('button', name='Add to queue').click()
    panel.get_by_role('button', name='Next page').click()
    panel.locator('.form-copy-field-list button').filter(has_text='Reference').wait_for(timeout=30000)
    select_field(panel, 'Reference')
    panel.get_by_role('textbox', name='New text').fill('REF-26')
    panel.get_by_role('button', name='Add to queue').click()
    panel.get_by_role('button', name='Previous page').click()
    panel.locator('.form-copy-field-list button').filter(has_text='Approved').wait_for(timeout=30000)
    select_field(panel, 'Approved')
    panel.get_by_role('checkbox', name='New checkbox value').check()
    panel.get_by_role('button', name='Add to queue').click()
    dropdown = select_field(panel, 'Reporting period')
    assert 'January (JAN)' in dropdown.inner_text()
    select = panel.get_by_role('combobox', name='Dropdown selection')
    assert select.input_value() == 'JAN'
    assert not touch or select.bounding_box()['height'] >= 44
    if touch:
        select.select_option(label='February (FEB)')
    else:
        select.focus()
        select.press('f')
    assert select.input_value() == 'FEB'
    panel.get_by_role('button', name='Add to queue').click()
    assert '4 of 24 fields queued' in panel.locator('.form-copy-queue-head').inner_text()
    assert 'January (JAN) → February (FEB)' in panel.locator('.form-copy-queue-list').inner_text()
    if touch:
        for button in panel.locator('.form-copy-queue-row button').all():
            box = button.bounding_box()
            assert box and box['height'] >= 44, box
    panel.get_by_role('button', name='Preview filled form (4 fields)').click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert preview.locator('.form-copy-preview-list button').count() == 4
    preview.get_by_role('button', name='4. Page 1 · Reporting period', exact=False).click()
    preview.get_by_text('Inspecting page 1 · Reporting period', exact=False).wait_for(timeout=30000)
    assert 'February (FEB)' in preview.locator('.form-copy-values').inner_text()
    preview.get_by_role('button', name='2. Page 2 · Reference', exact=False).click()
    preview.get_by_text('Inspecting page 2 · Reference', exact=False).wait_for(timeout=30000)
    assert preview.locator('.form-copy-images img').count() == 2
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / ('touch-packet-preview.png' if touch else 'desktop-packet-preview.png')))
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    assert output.exists() and digest(source) == source_hash and digest(binder) == binder_hash
    first = engine_fields(output, 0)['fields']
    second_page = engine_fields(output, 1)['fields']
    assert next(f for f in first if f['label'] == 'Invoice number')['value'] == 'PACKET-26'
    assert next(f for f in first if f['label'] == 'Approved')['value'] is True
    period = next(f for f in first if f['label'] == 'Reporting period')
    assert period['kind'] == 'choice' and period['value'] == 'FEB'
    assert period['options'] == [{'value': 'JAN', 'label': 'January'}, {'value': 'FEB', 'label': 'February'}]
    assert next(f for f in second_page if f['label'] == 'Reference')['value'] == 'REF-26'
    assert next(f for f in second_page if f['label'] == 'Control field')['value'] == 'HOLD'
    assert next(f for f in engine_fields(source, 0)['fields'] if f['label'] == 'Invoice number')['value'] == 'DRAFT'


def check_changed_source(page, source, output):
    panel = open_workspace(page)
    select_field(panel, 'Invoice number')
    panel.get_by_role('textbox', name='New text').fill('STALE')
    panel.get_by_role('button', name='Preview filled form').click()
    panel.get_by_role('region', name='Filled form preview').wait_for(timeout=30000)
    with source.open('ab') as file:
        file.write(b'\n% source changed after preview\n')
    panel.get_by_role('button', name='Save filled copy…').click()
    panel.locator('.form-copy-error').wait_for(timeout=30000)
    assert 'changed' in panel.locator('.form-copy-error').inner_text().lower()
    assert not output.exists()
    # The typed change was never saved, so closing asks first.
    page.keyboard.press('Escape')
    ask = panel.get_by_role('alertdialog', name='Unsaved work')
    ask.wait_for(timeout=10000)
    assert '1 change is not saved in a copy yet.' in ask.inner_text()
    ask.get_by_role('button', name='Close without saving').click()
    panel.wait_for(state='hidden')


def check_protected(page, output):
    click_pdf_tool(page, '.form-copy-trigger')
    panel = page.locator('.form-copy-workspace')
    panel.get_by_role('button', name=CHOOSE_PDF).click()
    panel.locator('.form-copy-error').filter(has_text='encrypted').wait_for(timeout=30000)
    assert not panel.locator('.form-copy-field-list button').count()
    assert not output.exists()
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_radio(page, source, binder, output, touch):
    before = digest(source), digest(binder)
    if touch:
        page.set_viewport_size({'width': 768, 'height': 1024})
        cdp = page.context.new_cdp_session(page)
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    panel = open_workspace(page, touch=touch)
    group = panel.locator('.form-copy-field-list button').filter(has_text='Radio group')
    assert group.count() == 1
    widgets = panel.locator('.form-copy-field-box[data-option]')
    assert widgets.count() == 2
    if touch:
        group.click()
        label = panel.locator('.form-copy-radio label').filter(has_text='Check')
        label.scroll_into_view_if_needed()
        box = label.bounding_box()
        assert box and box['height'] >= 44
        point = {'x': box['x'] + box['width']/2, 'y': box['y'] + box['height']/2, 'id': 1}
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    else:
        widgets.last.scroll_into_view_if_needed()
        left = widgets.nth(0).bounding_box()
        right = widgets.nth(1).bounding_box()
        y = right['y'] + right['height']/2
        page.mouse.click((left['x'] + left['width'] + right['x'])/2, y)
        assert group.get_attribute('aria-pressed') == 'false', 'gap between widgets selected the group'
        page.mouse.click(right['x'] + right['width']/2, y)
    checked = panel.get_by_role('radio', name='Check', exact=False)
    assert checked.is_checked() and not panel.get_by_role('radio', name='ACH', exact=False).is_checked()
    checked.focus()
    page.keyboard.press('ArrowLeft')
    assert panel.get_by_role('radio', name='ACH', exact=False).is_checked()
    page.keyboard.press('ArrowRight')
    assert checked.is_checked()
    panel.get_by_role('button', name='Preview filled form', exact=True).click()
    preview = panel.get_by_role('region', name='Filled form preview')
    preview.wait_for(timeout=30000)
    assert 'ACH' in preview.locator('.form-copy-values').inner_text()
    assert 'Check' in preview.locator('.form-copy-values').inner_text()
    images = preview.locator('.form-copy-images img')
    assert images.count() == 2 and images.first.get_attribute('src') != images.last.get_attribute('src')
    preview.get_by_role('button', name='Save filled copy…').click()
    panel.get_by_text('Filled form copy saved').wait_for(timeout=30000)
    field = next(f for f in engine_fields(output)['fields'] if f['kind'] == 'radio')
    assert field['value'] == 'Check' and [o['value'] for o in field['options']] == ['ACH', 'Check']
    assert (digest(source), digest(binder)) == before
    if touch: cdp.detach()


def main():
    with hidden_test_directory('wpt-form-copy-') as root:
        binder, source = fixture(root)
        with hidden_electron(APP, None, root / 'profile-text', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(source), 'WPT_DEV_FORM_COPY_SAVE': str(root / 'text-filled.pdf')
        }) as page:
            check_desktop(page, binder, source, root / 'text-filled.pdf')
        with hidden_electron(APP, None, root / 'profile-touch', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(source), 'WPT_DEV_FORM_COPY_SAVE': str(root / 'checkbox-filled.pdf')
        }) as page:
            check_touch(page, binder, source, root / 'checkbox-filled.pdf')
        with hidden_electron(APP, None, root / 'profile-packet-desktop', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(source), 'WPT_DEV_FORM_COPY_SAVE': str(root / 'packet-filled.pdf')
        }) as page:
            check_packet(page, binder, source, root / 'packet-filled.pdf')
        with hidden_electron(APP, None, root / 'profile-packet-touch', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(source), 'WPT_DEV_FORM_COPY_SAVE': str(root / 'packet-touch-filled.pdf')
        }) as page:
            check_packet(page, binder, source, root / 'packet-touch-filled.pdf', touch=True)
        stale = root / 'stale-source.pdf'
        shutil.copyfile(source, stale)
        with hidden_electron(APP, None, root / 'profile-stale', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(stale), 'WPT_DEV_FORM_COPY_SAVE': str(root / 'stale-refused.pdf')
        }) as page:
            check_changed_source(page, stale, root / 'stale-refused.pdf')
        encrypted = root / 'protected-form.pdf'
        protected = subprocess.run([str(PYTHON), '-c', '''
import pikepdf,sys
with pikepdf.open(sys.argv[1]) as source:
    source.save(sys.argv[2], encryption=pikepdf.Encryption(user='secret', owner='owner', R=4))
''', str(source), str(encrypted)], cwd=ENGINE, capture_output=True, text=True, timeout=30)
        assert protected.returncode == 0, protected.stderr or protected.stdout
        with hidden_electron(APP, None, root / 'profile-protected', {
            'WPT_DEV_OPEN': str(binder),
            'WPT_DEV_FORM_COPY_SOURCE': str(encrypted),
            'WPT_DEV_FORM_COPY_SAVE': str(root / 'protected-refused.pdf')
        }) as page:
            check_protected(page, root / 'protected-refused.pdf')
        radio_dir = root / 'radio'
        radio_dir.mkdir()
        binder, source = fixture(radio_dir, radio=True)
        for touch in (False, True):
            output = radio_dir / ('touch.pdf' if touch else 'desktop.pdf')
            with hidden_electron(APP, None, radio_dir / (output.stem + '-profile'), {
                'WPT_DEV_OPEN': str(binder), 'WPT_DEV_FORM_COPY_SOURCE': str(source),
                'WPT_DEV_FORM_COPY_SAVE': str(output)
            }) as page:
                check_radio(page, source, binder, output, touch)
    print(f'PASS form packet desktop/touch/two-page queue, radio single selection, stale/protected; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
