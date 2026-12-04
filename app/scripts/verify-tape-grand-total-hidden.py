"""Background-only desktop and touch acceptance for the read-only tape rollup."""

from pathlib import Path
import json
import re
import shutil
import subprocess

from lib.hidden_cdp import hidden_electron, hidden_test_directory


APP = Path(__file__).resolve().parents[1]
REPO = APP.parent
ENGINE = REPO / 'engine'
SHOTS = REPO / 'spike/out/tape-grand-total'


def fixture(root):
    built = subprocess.run(['npm', 'run', 'build:mcp'], cwd=APP,
                           text=True, capture_output=True, timeout=90)
    assert built.returncode == 0, built.stderr or built.stdout
    made = subprocess.run(['node', 'scripts/verify-tape-clipboard.mjs'], cwd=APP,
                          text=True, capture_output=True, timeout=120)
    assert made.returncode == 0, made.stderr or made.stdout
    match = re.search(r'PASS tape clipboard MCP: (.+)', made.stdout)
    assert match, made.stdout
    generated = Path(match.group(1).strip())
    binder = root / 'grand-total-test.pdf'
    shutil.copyfile(generated / 'editable.pdf', binder)
    shutil.copyfile(generated / 'summary.pdf', root / 'synthetic-input.pdf')
    return binder


def session(binder):
    command = subprocess.run([str(ENGINE / '.venv/bin/python'), '-m', 'workpaper_engine.cli'],
        input=json.dumps({'cmd': 'open_binder', 'path': str(binder)}), text=True,
        capture_output=True, cwd=ENGINE, timeout=30)
    assert command.returncode == 0, command.stderr or command.stdout
    reply = json.loads(command.stdout)
    assert reply['ok'], reply
    return reply['binder']['session']


def tap(cdp, target):
    target.scroll_into_view_if_needed()
    box = target.bounding_box()
    assert box and box['width'] >= 44 and box['height'] >= 44, box
    x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart',
        'touchPoints': [{'x': x, 'y': y, 'id': 1}]})
    cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})


def option(dialog, title):
    return dialog.locator('.grand-total-option').filter(has_text=title)


def total(dialog):
    return dialog.get_by_label('Grand total amount').inner_text()


def selected_count(dialog):
    return dialog.locator('.grand-total-option input:checked').count()


def assert_read_only(before, after):
    assert after['tapes'] == before['tapes'], 'rollup changed saved tapes'
    assert after['footingExceptions'] == before['footingExceptions'], 'rollup changed open variance'


def check_desktop(page):
    page.set_viewport_size({'width': 1440, 'height': 900})
    page.get_by_role('group', name='Calculator tape, total 11.00').click()
    keypad = page.locator('.keypad')
    keypad.wait_for()
    keypad.get_by_role('button', name='7', exact=True).click()
    assert keypad.locator('.kp-display > span').last.inner_text() == '7'
    action = keypad.get_by_role('button', name='Grand total…')
    assert action.bounding_box()['height'] >= 44
    action.focus()
    page.keyboard.press('Enter')
    dialog = page.get_by_role('dialog', name='Calculator grand total')
    dialog.wait_for()
    assert selected_count(dialog) == 0
    assert 'Choose at least one' in dialog.locator('.grand-total-result').inner_text()
    assert 'Unplaced calculator input “7” is excluded' in dialog.inner_text()
    assert dialog.locator('.grand-total-option').count() == 3
    assert option(dialog, 'Private footing label').count() == 1
    assert option(dialog, 'Private tape caption').count() == 1
    assert 'Current difference $250.00' in option(dialog, 'Private footing label').inner_text()
    assert '1 open finding' in option(dialog, 'Private footing label').inner_text()
    option(dialog, 'Private footing label').click()
    assert total(dialog) == '$1000.00'
    option(dialog, 'Private tape caption').click()
    assert total(dialog) == '$1011.00'
    option(dialog, 'Calculator tape').click()
    assert total(dialog) == '$1014.68'
    assert selected_count(dialog) == 3
    assert dialog.locator('.grand-total-result li').count() == 3
    result_text = dialog.locator('.grand-total-result').inner_text()
    assert 'Current difference $250.00' in result_text
    assert 'Open finding fx_' in result_text and 'DOES NOT FOOT' in result_text
    assert result_text.count('Open finding fx_') == 1
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SHOTS / 'desktop.png'))
    page.keyboard.press('Escape')
    assert dialog.count() == 0
    assert action.evaluate('node => document.activeElement === node'), 'focus did not return to keypad'
    assert keypad.locator('.kp-display > span').last.inner_text() == '7', 'rollup committed draft input'
    action.click()
    assert selected_count(page.get_by_role('dialog', name='Calculator grand total')) == 0
    page.get_by_role('button', name='Close Grand total').click()


def check_touch(page):
    page.set_viewport_size({'width': 768, 'height': 1024})
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send('Emulation.setDeviceMetricsOverride', {'width': 768, 'height': 1024,
            'deviceScaleFactor': 1, 'mobile': False})
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        cdp.send('Emulation.setEmulatedMedia', {'features': [
            {'name': 'pointer', 'value': 'coarse'}, {'name': 'hover', 'value': 'none'}]})
        assert page.evaluate("matchMedia('(pointer: coarse)').matches")
        page.get_by_role('group', name='Calculator tape, total 1,000.00').click()
        keypad = page.locator('.keypad')
        keypad.wait_for()
        tap(cdp, keypad.get_by_role('button', name='Grand total…'))
        dialog = page.get_by_role('dialog', name='Calculator grand total')
        dialog.wait_for()
        assert selected_count(dialog) == 0
        for control in dialog.locator('button:visible').all():
            assert control.bounding_box()['height'] >= 44, control.inner_text()
        for row in dialog.locator('.grand-total-option').all():
            assert row.bounding_box()['height'] >= 44
        tap(cdp, option(dialog, 'Private footing label'))
        assert total(dialog) == '$1000.00'
        tap(cdp, option(dialog, 'Private tape caption'))
        assert total(dialog) == '$1011.00'
        tap(cdp, option(dialog, 'Calculator tape'))
        assert total(dialog) == '$1014.68'
        assert 'Open finding fx_' in dialog.locator('.grand-total-result').inner_text()
        assert 'DOES NOT FOOT' in dialog.locator('.grand-total-result').inner_text()
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / 'touch-portrait.png'))
        tap(cdp, dialog.get_by_role('button', name='Clear selection'))
        assert selected_count(dialog) == 0
        assert dialog.get_by_label('Grand total amount').count() == 0
        tap(cdp, dialog.get_by_role('button', name='Select all saved tapes'))
        assert total(dialog) == '$1014.68'
        tap(cdp, dialog.get_by_role('button', name='Close Grand total'))
        assert dialog.count() == 0
        keypad.locator('.kp-close').click()
        page.get_by_role('navigation', name='Touch review navigation').get_by_role('button', name='Tools').click()
        touch_action = page.locator('.touch-grand-total-menu')
        assert touch_action.is_visible()
        tap(cdp, touch_action)
        dialog = page.get_by_role('dialog', name='Calculator grand total')
        dialog.wait_for()
        assert selected_count(dialog) == 0, 'Tools entry must also start with an explicit selection'
        tap(cdp, dialog.get_by_role('button', name='Close Grand total'))
    finally:
        cdp.send('Emulation.setTouchEmulationEnabled', {'enabled': False})
        cdp.send('Emulation.setEmulatedMedia', {'features': []})
        cdp.detach()


def main():
    with hidden_test_directory('wpt-grand-total-') as root:
        binder = fixture(root)
        before = session(binder)
        with hidden_electron(APP, binder, root / 'profile-desktop') as page:
            check_desktop(page)
        assert_read_only(before, session(binder))
        with hidden_electron(APP, binder, root / 'profile-touch') as page:
            check_touch(page)
        assert_read_only(before, session(binder))
        assert any(item.get('tapeId') for item in before['footingExceptions'])
    print(f'PASS tape grand total desktop/touch read-only saved $250 finding; screenshots {SHOTS}')


if __name__ == '__main__':
    main()
