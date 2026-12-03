"""Monitored hidden desktop/touch acceptance for the internal XLSX exception register."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import time
from zipfile import ZipFile

import openpyxl
from playwright.sync_api import expect
from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
PYTHON = ENGINE / '.venv/bin/python'
SHOTS = REPO / 'spike/out/exception-register'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def fixture():
    built = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP,
                           text=True, capture_output=True, timeout=90)
    assert built.returncode == 0, built.stdout + built.stderr
    made = subprocess.run(['node', 'scripts/verify-evidence-tapes.mjs'], cwd=APP,
                          env={**os.environ, 'WPT_KEEP_EVIDENCE_FIXTURE': '1'},
                          text=True, capture_output=True, timeout=180)
    assert made.returncode == 0, made.stdout + made.stderr
    match = re.search(r'^Synthetic binder directory: (.+)$', made.stdout, re.MULTILINE)
    assert match, made.stdout
    folder = Path(match.group(1)).resolve()
    assert (folder / 'editable.pdf').is_file() and (folder / 'removed-page-finding.pdf').is_file()
    return folder


def session(path):
    run = subprocess.run([str(PYTHON), '-m', 'workpaper_engine.cli'],
        input=json.dumps({'cmd': 'open_binder', 'path': str(path)}), text=True,
        capture_output=True, cwd=ENGINE, timeout=30)
    assert run.returncode == 0, run.stderr or run.stdout
    value = json.loads(run.stdout)
    assert value['ok'] and value['binder']['payload_intact']
    return value['binder']['session']


def inspect_workbook(path, finding, *, removed):
    raw = path.read_bytes()
    assert len(raw) <= 2 * 1024 * 1024 and raw.startswith(b'PK')
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        assert not any('externallink' in name.lower() or 'vba' in name.lower() or
                       'embeddings' in name.lower() for name in names)
        for name in ('xl/worksheets/sheet1.xml', 'xl/worksheets/sheet2.xml'):
            xml = archive.read(name)
            assert b'<f' not in xml and b'<hyperlink' not in xml
        assert b'/private/' not in archive.read('xl/worksheets/sheet1.xml')
    book = openpyxl.load_workbook(path, read_only=False, data_only=False, keep_links=False)
    try:
        assert book.sheetnames == ['Open exceptions', 'Follow-ups']
        exceptions, replies = book.worksheets
        assert exceptions.freeze_panes == replies.freeze_panes == 'A2'
        assert exceptions.auto_filter.ref and replies.auto_filter.ref
        assert exceptions.max_row == 2
        assert exceptions['A2'].value == finding['id']
        assert exceptions['B2'].value == 'Open'
        assert exceptions['C2'].value == ('Removed' if removed else 'Current')
        assert exceptions['D2'].value == 4
        assert exceptions['G2'].value == finding['detail']
        assert exceptions['G2'].data_type == 's'
        assert exceptions['K2'].value == len(finding['followUps'])
        if removed:
            assert exceptions['E2'].value == 'Saved'
            assert exceptions['F2'].value == finding['removedPage']['label']
        else:
            assert exceptions['E2'].value == 'Unavailable' and exceptions['F2'].value is None
        assert replies.max_row == len(finding['followUps']) + 1
        for index, item in enumerate(finding['followUps'], 2):
            assert replies.cell(index, 1).value == finding['id']
            assert replies.cell(index, 2).value == index - 1
            assert replies.cell(index, 3).value == item['at']
            assert replies.cell(index, 4).value == item['by']
            assert replies.cell(index, 5).value == item['actor'].capitalize()
            assert replies.cell(index, 6).value == item['reason']
            assert replies.cell(index, 6).data_type == 's'
        assert '250.00' in exceptions['G2'].value
    finally:
        book.close()


def open_register(page):
    page.locator('.review-count').click()
    drawer = page.get_by_role('dialog', name='Review center')
    drawer.wait_for()
    option = drawer.get_by_role('button', name='Preview internal workbook…')
    option.click()
    dialog = page.get_by_role('dialog', name='Internal exception register')
    dialog.wait_for()
    assert drawer.count() == 0
    return dialog


def check_rows(dialog, *, removed, followups):
    assert dialog.locator('.exception-register-table').count() == 2
    first = dialog.get_by_role('table', name='Open exception worksheet preview')
    second = dialog.get_by_role('table', name='Follow-up worksheet preview')
    assert first.locator('tbody tr').count() == 1
    assert second.locator('tbody tr').count() == followups
    assert 'Open' in first.inner_text() and '250.00' in first.inner_text()
    assert ('Removed' if removed else 'Current') in first.inner_text()
    assert 'Request February deposit support' in second.inner_text()
    assert 'not attached to the recipient PDF' in dialog.inner_text()
    assert dialog.get_by_role('button', name='Save previewed workbook…').is_disabled()
    dialog.get_by_role('button', name='Verify workbook preview').click()
    expect(dialog.get_by_role('button', name='Save previewed workbook…')).to_be_enabled(timeout=20_000)
    assert f'{followups} recorded follow-up' in dialog.get_by_role('status').inner_text()
    return first, second


def check_desktop(page, binder, output, finding):
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.wait_for_function('''name => document.querySelectorAll('.page-slot').length === 4 &&
      (document.querySelector('.statusbar')?.textContent || '').includes(name)''', arg=binder.name)
    dialog = open_register(page)
    first, second = check_rows(dialog, removed=False, followups=len(finding['followUps']))
    assert first.locator('tbody tr').first.locator('td').nth(0).inner_text() == 'Open'
    assert second.locator('tbody tr').count() >= 1
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'desktop-preview.png'))
    # Close during a delayed native chooser. A late grant must be discarded.
    dialog.get_by_role('button', name='Save previewed workbook…').click()
    dialog.get_by_role('status').get_by_text('Preparing the previewed workbook…').wait_for()
    dialog.get_by_role('button', name='Close internal exception register').click()
    page.wait_for_timeout(1_200)
    assert not output.exists(), 'a dismissed chooser still published a workbook'
    assert page.get_by_role('dialog', name='Review center').count() == 1
    page.locator('.review-close').click()
    # Exercise an ABA revision while the native chooser is pending. These are
    # actual React bookmark/undo handlers invoked programmatically behind the
    # modal to simulate a concurrent live edit; the final projection matches,
    # but the review revision must still invalidate the old grant.
    dialog = open_register(page)
    check_rows(dialog, removed=False, followups=len(finding['followUps']))
    dialog.get_by_role('button', name='Save previewed workbook…').click()
    assert page.locator('.bm-add').is_enabled()
    page.evaluate("document.querySelector('.bm-add').click()")
    page.get_by_text('Bookmark added — type a name.', exact=False).wait_for(timeout=2_000)
    page.evaluate("document.querySelector('button[title^=\"Undo\"]').click()")
    page.get_by_text('Undo.', exact=True).wait_for(timeout=2_000)
    page.wait_for_timeout(1_100)
    assert not output.exists(), 'an ABA binder revision published an old preview'
    assert 'binder changed' in dialog.get_by_role('status').inner_text().lower()
    dialog.get_by_role('button', name='Close internal exception register').click()
    page.locator('.review-close').click()
    dialog = open_register(page)
    check_rows(dialog, removed=False, followups=len(finding['followUps']))
    dialog.get_by_role('button', name='Save previewed workbook…').click()
    page.wait_for_timeout(1_500)
    assert output.exists(), {
        'register_status': dialog.get_by_role('status').inner_text(),
        'app_status': page.locator('.statusbar').inner_text(),
    }
    page.get_by_text('Internal exception workbook saved to', exact=False).wait_for(timeout=10_000)
    assert output.exists()
    inspect_workbook(output, finding, removed=False)
    saved_hash = digest(output)
    page.locator('.review-close').click()
    dialog = open_register(page)
    check_rows(dialog, removed=False, followups=len(finding['followUps']))
    dialog.get_by_role('button', name='Save previewed workbook…').click()
    dialog.get_by_role('status').get_by_text(re.compile(r'overwrite an existing workbook|already exists|new filename|file exists', re.I)).wait_for(timeout=30_000)
    assert digest(output) == saved_hash, 'second save replaced an existing workbook'
    dialog.get_by_role('button', name='Close internal exception register').click()


def touch_mode(page):
    page.set_viewport_size({'width': 768, 'height': 1024})
    cdp = page.context.new_cdp_session(page)
    cdp.send('Emulation.setDeviceMetricsOverride', {
        'width': 768, 'height': 1024, 'deviceScaleFactor': 1, 'mobile': False})
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    cdp.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    return cdp


def tap(cdp, target):
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box and box['width'] >= 44 and box['height'] >= 44, box
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
        'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def check_touch(page, binder, output, finding):
    cdp = touch_mode(page)
    try:
        page.wait_for_function('''name => document.querySelectorAll('.page-slot').length === 4 &&
          (document.querySelector('.statusbar')?.textContent || '').includes(name)''', arg=binder.name)
        nav = page.get_by_role('navigation', name='Touch review navigation')
        tap(cdp, nav.get_by_role('button', name=re.compile(r'^Review')))
        drawer = page.get_by_role('dialog', name='Review center')
        drawer.wait_for()
        tap(cdp, drawer.get_by_role('button', name='Preview internal workbook…'))
        dialog = page.get_by_role('dialog', name='Internal exception register')
        dialog.wait_for()
        assert dialog.get_by_role('table', name='Open exception worksheet preview').locator('tbody tr').count() == 1
        assert 'Removed' in dialog.inner_text() and 'former physical page' in dialog.inner_text().lower()
        assert 'Waiting for a corrected receipt' in dialog.inner_text()
        for button in dialog.locator('button:visible').all():
            box = button.bounding_box()
            assert box and box['height'] >= 44, (button.inner_text(), box)
        tap(cdp, dialog.get_by_role('button', name='Verify workbook preview'))
        expect(dialog.get_by_role('button', name='Save previewed workbook…')).to_be_enabled(timeout=20_000)
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / 'touch-preview.png'))
        tap(cdp, dialog.get_by_role('button', name='Save previewed workbook…'))
        page.get_by_text('Internal exception workbook saved to', exact=False).wait_for(timeout=30_000)
        assert output.exists()
        inspect_workbook(output, finding, removed=True)
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.send('Emulation.setEmulatedMedia', {'features': []})
        cdp.detach()


def main():
    generated = fixture()
    try:
        with hidden_test_directory('wpt-exception-register-') as root:
            desktop, touch = root / 'desktop.pdf', root / 'touch.pdf'
            shutil.copyfile(generated / 'editable.pdf', desktop)
            shutil.copyfile(generated / 'removed-page-finding.pdf', touch)
            desktop_saved = session(desktop)
            touch_saved = session(touch)
            desktop_hash, touch_hash = digest(desktop), digest(touch)
            desktop_output, touch_output = root / 'desktop-register.xlsx', root / 'touch-register.xlsx'
            with hidden_electron(APP, desktop, root / 'desktop-profile', extra_env={
                'WPT_DEV_EXCEPTION_REGISTER_SAVE': str(desktop_output),
                'WPT_DEV_EXCEPTION_REGISTER_SAVE_DELAY_MS': '900'}) as page:
                check_desktop(page, desktop, desktop_output, desktop_saved['footingExceptions'][0])
            assert digest(desktop) == desktop_hash and session(desktop) == desktop_saved
            with hidden_electron(APP, touch, root / 'touch-profile', extra_env={
                'WPT_DEV_EXCEPTION_REGISTER_SAVE': str(touch_output)}) as page:
                check_touch(page, touch, touch_output, touch_saved['footingExceptions'][0])
            assert digest(touch) == touch_hash and session(touch) == touch_saved
    finally:
        shutil.rmtree(generated, ignore_errors=True)
    print(f'PASS hidden internal exception register desktop/touch, unchanged binders; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
