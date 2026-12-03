"""Hidden desktop/touch acceptance for filling one native PDF form field in a copy.

Run under spike/check_background_verification.py. Disposable PDFs/profiles only;
the test opens no visible window or native dialog.
"""

from hashlib import sha256
from pathlib import Path
import json
import shutil
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/form-copy'


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def fixture(root):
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
c.showPage()
c.setFont('Helvetica', 14)
c.drawString(72, 720, 'Second form page')
c.acroForm.textfield(name='reference', tooltip='Reference', x=220, y=647,
                     width=220, height=30, value='SECOND', borderWidth=1, forceBorder=True)
c.save()
plain = Canvas(sys.argv[2], pagesize=(612, 792))
plain.drawString(72, 720, 'Open binder remains untouched')
plain.save()
''', str(root / 'native-form.pdf'), str(root / 'open-binder.pdf')], cwd=ENGINE, capture_output=True, text=True, timeout=30)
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
        page.locator('.form-copy-trigger').click()
    panel = page.locator('.form-copy-workspace')
    panel.wait_for()
    assert page.locator('.app').evaluate('node => node.inert')
    panel.get_by_role('button', name='Choose a PDF form…').click()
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
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


def check_protected(page, output):
    page.locator('.form-copy-trigger').click()
    panel = page.locator('.form-copy-workspace')
    panel.get_by_role('button', name='Choose a PDF form…').click()
    panel.locator('.form-copy-error').filter(has_text='encrypted').wait_for(timeout=30000)
    assert not panel.locator('.form-copy-field-list button').count()
    assert not output.exists()
    page.keyboard.press('Escape')
    panel.wait_for(state='hidden')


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
    print(f'PASS form copy desktop/touch/text/checkbox/stale/protected; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
