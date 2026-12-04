"""Hidden desktop/touch acceptance for a finding whose physical page is removed.

Run under spike/check_background_verification.py. All inputs are synthetic;
WPT_DETACHED_FIXTURE may point to the generated reviewed editable.pdf.
"""
from hashlib import sha256
from pathlib import Path
import json
import os
import re
import shutil
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
PYTHON = REPO / 'engine/.venv/bin/python'
EXCEPTION_ID = 'fx_14'
PAGE_ID = 'pg_2'


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def reviewed_fixture():
    override = os.environ.get('WPT_DETACHED_FIXTURE')
    if override:
        path = Path(override).expanduser().resolve()
        assert path.is_file(), path
        return path, None
    build = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP,
                           text=True, capture_output=True, timeout=90)
    assert build.returncode == 0, build.stdout + build.stderr
    generated = subprocess.run(['node', 'scripts/verify-evidence-tapes.mjs'], cwd=APP,
        env={**os.environ, 'WPT_KEEP_EVIDENCE_FIXTURE': '1'}, text=True,
        capture_output=True, timeout=180)
    assert generated.returncode == 0, generated.stdout + generated.stderr
    match = re.search(r'^Synthetic binder directory: (.+)$', generated.stdout, re.MULTILINE)
    assert match, generated.stdout
    directory = Path(match.group(1)).resolve()
    path = directory / 'editable.pdf'
    assert path.is_file()
    return path, directory


def saved_session(path):
    command = {'cmd': 'open_binder', 'path': str(path)}
    result = subprocess.run([str(PYTHON), '-m', 'workpaper_engine.cli'],
                            input=json.dumps(command), text=True, capture_output=True,
                            cwd=REPO / 'engine', timeout=30, check=True)
    payload = json.loads(result.stdout)
    assert payload['ok'] and payload['binder']['found'] and payload['binder']['payload_intact'], payload
    return payload['binder']['session']


def ready(page, filename, count):
    page.wait_for_function('''args => {
      const status = document.querySelector('.statusbar')?.textContent || '';
      return status.includes(args[0]) && status.includes('saved') &&
        document.querySelectorAll('.page-slot').length === args[1];
    }''', arg=[filename, count], timeout=30000)


def finding(page, *, detached):
    page.locator('.review-count').click()
    drawer = page.locator('.review-drawer')
    drawer.wait_for()
    article = drawer.locator('.footing-exception')
    assert article.count() == 1, article.all_inner_texts()
    assert EXCEPTION_ID in article.inner_text() and '250.00' in article.inner_text()
    assert 'Request February deposit support' in article.inner_text()
    if detached:
        assert 'Source page removed (formerly p.4)' in article.inner_text()
        assert 'Former label 4' in article.inner_text()
        assert article.locator('.review-page-link').count() == 0, 'historical location became a live jump'
    else:
        assert article.locator('.review-page-link').count() == 1
        assert 'Source page removed' not in article.inner_text()
    return drawer, article


def delete_target(page):
    thumb = page.locator(f'.thumb[data-page-id="{PAGE_ID}"]')
    thumb.wait_for()
    thumb.click()
    assert 'is-selected' in (thumb.get_attribute('class') or '')
    page.locator('button[title^="Delete (undoable)"]').click()
    page.wait_for_function('''() => document.querySelectorAll('.page-slot').length === 3 &&
      !document.querySelector('.page-slot[data-page-id="pg_2"]')''', timeout=10000)
    assert 'footing exception will remain open' in page.locator('.statusbar').inner_text()


def save(page):
    page.keyboard.press('ControlOrMeta+s')
    page.wait_for_function('''() => {
      const status = document.querySelector('.statusbar')?.textContent || '';
      return status.includes('saved') && !status.includes('unsaved changes');
    }''', timeout=30000)


def check_desktop(page, binder):
    ready(page, binder.name, 4)
    drawer, article = finding(page, detached=False)
    article.locator('.review-page-link').click()
    assert page.locator('.pagenum').input_value() == '4'
    if drawer.count():
        drawer.locator('.review-close').click()
    delete_target(page)
    drawer, _ = finding(page, detached=True)
    drawer.locator('.review-close').click()

    # Undo restores both the page and its actionable current location.
    page.keyboard.press('ControlOrMeta+z')
    page.wait_for_function('''() => document.querySelectorAll('.page-slot').length === 4 &&
      !!document.querySelector('.page-slot[data-page-id="pg_2"]')''', timeout=10000)
    drawer, _ = finding(page, detached=False)
    drawer.locator('.review-close').click()
    delete_target(page)

    drawer, article = finding(page, detached=True)
    article.get_by_role('textbox', name=f'Follow-up reason for {EXCEPTION_ID}').fill(
        'Retested after page removal; still open')
    article.get_by_role('textbox', name=f'Reviewer initials for {EXCEPTION_ID}').fill('XY')
    article.get_by_role('button', name='Save follow-up').click()
    assert 'Retested after page removal; still open' in article.inner_text()
    assert article.locator('.review-page-link').count() == 0
    drawer.locator('.review-close').click()
    save(page)


def touch_mode(page):
    cdp = page.context.new_cdp_session(page)
    page.set_viewport_size({'width': 768, 'height': 1024})
    cdp.send('Emulation.setDeviceMetricsOverride', {
        'width': 768, 'height': 1024, 'deviceScaleFactor': 1, 'mobile': False})
    cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
    cdp.send('Emulation.setEmulatedMedia', {'features': [
        {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    return cdp


def tap(page, target):
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box and box['height'] >= 44, box
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
            'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
    finally:
        cdp.detach()


def check_touch(page, binder):
    ready(page, binder.name, 4)
    cdp = touch_mode(page)
    try:
        nav = page.locator('.touch-review-nav')
        nav.wait_for()
        tap(page, nav.locator('button').nth(2))  # Pages rail
        thumb = page.locator(f'.thumb[data-page-id="{PAGE_ID}"]')
        thumb.wait_for()
        tap(page, thumb)
        assert 'is-selected' in (thumb.get_attribute('class') or '')
        tap(page, nav.locator('button').nth(0))  # All tools
        delete = page.locator('button[title^="Delete (undoable)"]')
        assert delete.is_visible()
        tap(page, delete)
        page.wait_for_function("() => document.querySelectorAll('.page-slot').length === 3", timeout=10000)
        tap(page, nav.locator('button[aria-haspopup="dialog"]'))
        article = page.locator('.review-drawer .footing-exception')
        article.wait_for()
        assert 'Source page removed (formerly p.4)' in article.inner_text()
        assert article.locator('.review-page-link').count() == 0
        assert article.bounding_box()['x'] >= 0
        article.get_by_role('textbox', name=f'Follow-up reason for {EXCEPTION_ID}').fill(
            'Touch review after removal')
        article.get_by_role('textbox', name=f'Reviewer initials for {EXCEPTION_ID}').fill('TZ')
        tap(page, article.get_by_role('button', name='Save follow-up'))
        assert 'Touch review after removal' in article.inner_text()
        tap(page, page.locator('.review-close'))
        save(page)
    finally:
        cdp.detach()


def assert_saved(path, original_hash, reason):
    assert digest(path) != original_hash, 'explicit save did not write the revised binder'
    session = saved_session(path)
    assert session['formatVersion'] == 11 and len(session['pages']) == 3, session
    assert PAGE_ID not in [item['id'] for item in session['pages']]
    finding, = session['footingExceptions']
    assert finding['page'] == PAGE_ID and finding['removedPage'] == {'pageNumber': 4, 'label': '4'}
    assert [item['reason'] for item in finding['followUps']] == [
        'Request February deposit support', reason]


def check_reopen(page, binder, reason):
    ready(page, binder.name, 3)
    drawer, article = finding(page, detached=True)
    assert reason in article.inner_text()
    assert article.inner_text().count('Follow-up:') == 2
    drawer.locator('.review-close').click()


if __name__ == '__main__':
    fixture, generated = reviewed_fixture()
    original_fixture_hash = digest(fixture)
    try:
        with hidden_test_directory('ledgerpdf-detached-footing-') as root:
            desktop, touch = root / 'desktop.pdf', root / 'touch.pdf'
            shutil.copyfile(fixture, desktop)
            shutil.copyfile(fixture, touch)
            before = digest(desktop)
            with hidden_electron(APP, desktop, root / 'desktop-profile') as page:
                check_desktop(page, desktop)
            assert_saved(desktop, before, 'Retested after page removal; still open')
            with hidden_electron(APP, desktop, root / 'desktop-reopen-profile') as page:
                check_reopen(page, desktop, 'Retested after page removal; still open')
            with hidden_electron(APP, touch, root / 'touch-profile') as page:
                check_touch(page, touch)
            assert_saved(touch, before, 'Touch review after removal')
            with hidden_electron(APP, touch, root / 'touch-reopen-profile') as page:
                check_reopen(page, touch, 'Touch review after removal')
    finally:
        assert digest(fixture) == original_fixture_hash, 'the original synthetic fixture changed'
        if generated:
            shutil.rmtree(generated, ignore_errors=True)
    print('PASS hidden detached footing: desktop/touch delete, historical non-jump, follow-up, save/reopen and undo')
